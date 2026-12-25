"""An nginx location serves what its cache and log lines promise: no stale page, no year of cache without a hash, no silent address.

``nginx_location_headers`` asks which headers a block loses. This gate asks what the lines in effect do, with the
inheritance of nginx: the nearest level that declares a directive decides.

* **stale-substitution**: ``sub_filter`` in a location that answers a page while ``gzip_static`` or ``brotli_static`` is on. The
  file that was compressed at build time goes out as it is, and the placeholder stays in it for every browser that accepts gzip.
* **cached-without-hash**: ``immutable``, or a lifetime over a day, where the pattern of the location holds no hash. The next
  release changes the file behind a name that browsers no longer ask for.
* **cached-entry-file**: a lifetime for a file that names the hashed ones (:data:`ENTRY_FILES`). An old one asks for files that
  are gone.
* **address-in-log**: an ``access_log`` whose format holds the address of the visitor. *address_disclosed* is the sentence of the
  privacy text, or the reason, that covers it.

*hashed* lists patterns of locations that hold only hashed files although it cannot be seen in them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ParsedFile, ScanResult, SourceError, SourceProblem
from ._core.source import read_named_text
from ._gate_run import enforce_findings
from .comment_repo_paths import _EMPTY_TREE
from .nginx_location_headers import Directive, NginxParseError, PathLike, _entries, parse_nginx

__all__ = ["ENTRY_FILES", "REFRESH_FLAG", "assert_nginx_served_files", "find_nginx_serving_problems"]

GATE = "nginx_served_files"
REFRESH_FLAG = "--refresh-nginx-served-files-baseline"
RULE_STALE = "stale-substitution"
RULE_NO_HASH = "cached-without-hash"
RULE_ENTRY = "cached-entry-file"
RULE_ADDRESS = "address-in-log"
#: Files with a fixed name that name the hashed ones.
ENTRY_FILES = ("index.html", "flutter_bootstrap.js", "manifest.json", "version.json")
_DAY = 86400
_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": _DAY, "w": 7 * _DAY, "M": 30 * _DAY, "y": 365 * _DAY}
_HASH = re.compile(r"\[(?:0-9a-f|a-f0-9|0-9a-fA-F|a-zA-Z0-9|A-Za-z0-9|\\w)[^\]]*\](?:\+|\{\d)|\\w\{\d")
_ADDRESS = re.compile(r"\$\{?(?:binary_)?(?:remote_addr|remote_user|http_x_forwarded_for|proxy_add_x_forwarded_for|http_x_real_ip|realip_remote_addr)\b")
_LEVELS_WITH_A_ROOT = frozenset({"http", "server", "location", "if"})


@dataclass
class _Rules:
    rel: str
    hashed: Sequence[str]
    entry_files: Sequence[str]
    address_disclosed: str
    formats: dict[str, str] = field(default_factory=lambda: {"combined": "$remote_addr"})
    exact: set[str] = field(default_factory=set)
    findings: list[Finding] = field(default_factory=list)

    def report(self, at: Directive, rule: str, block: Directive, message: str) -> None:
        self.findings.append(Finding(self.rel, at.line, rule, f"`{block.label()}` {message}", key=f"{rule}::{self.rel}::{block.label()}"))


_Effective = dict[str, list[Directive]]


def _every(directives: Iterable[Directive]) -> Iterator[Directive]:
    for d in directives:
        yield d
        yield from _every(d.block or [])


def _is_on(effective: _Effective, name: str) -> bool:
    return any(d.args[:1] in (["on"], ["always"]) for d in effective.get(name, []))


def _lifetime(effective: _Effective) -> tuple[int, bool, Optional[Directive]]:
    """Seconds a browser may keep the answer, whether it has to ask first, and the line that says so."""
    for d in effective.get("add_header", []):
        if d.args and d.args[0].lower() == "cache-control" and len(d.args) > 1:
            value = d.args[1].lower()
            age = re.search(r"\bmax-age=(\d+)", value)
            asks = re.search(r"\bno-(?:cache|store)\b", value) is not None
            return (int(age.group(1)) if age else 0) or (365 * _DAY if "immutable" in value else 0), asks, d
    for d in effective.get("expires", []):
        value = d.args[-1] if d.args else "off"
        amount = re.fullmatch(r"\+?(\d+)([smhdwMy]?)", value)
        seconds = 365 * _DAY if value == "max" else int(amount.group(1)) * _UNITS[amount.group(2)] if amount else 0
        return seconds, False, d
    return 0, False, None


def _answers_a_page(block: Directive, body: Sequence[Directive], rules: _Rules) -> bool:
    pattern = block.args[-1] if block.args else ""
    if pattern.endswith((".html", r"\.html$")):
        return True
    if pattern != "/":
        return False
    fallbacks = [d.args[-1] for d in body if d.name == "try_files" and d.args]
    return not any(f in rules.exact for f in fallbacks)


def _serves(block: Directive, name: str, rules: _Rules) -> bool:
    *modifier, pattern = block.args or [""]
    path = f"/{name}"
    if modifier == ["="] or path in rules.exact:
        return modifier == ["="] and pattern == path
    if modifier in (["~"], ["~*"]):
        try:
            return re.search(pattern, path, re.IGNORECASE if modifier == ["~*"] else 0) is not None
        except re.error:  # best-effort: a PCRE that Python does not read names no file this rule could judge
            return False
    return False


def _check_location(block: Directive, body: Sequence[Directive], effective: _Effective, rules: _Rules) -> None:
    static = [n for n in ("gzip_static", "brotli_static") if _is_on(effective, n)]
    if effective.get("sub_filter") and static and _answers_a_page(block, body, rules):
        rules.report(block, RULE_STALE, block, f"has sub_filter while {' and '.join(static)} sends the file that was compressed at build time")
    seconds, asks, at = _lifetime(effective)
    if at is None or asks or seconds <= 0:
        return
    entries = [name for name in rules.entry_files if _serves(block, name, rules)]
    pattern = block.args[-1] if block.args else ""
    if entries:
        rules.report(at, RULE_ENTRY, block, f"lets browsers keep {', '.join(entries)} for {seconds} s, which names the hashed files of one release")
    elif seconds > _DAY and pattern != "/" and not _HASH.search(pattern) and pattern not in rules.hashed:
        rules.report(at, RULE_NO_HASH, block, f"lets browsers keep a file for {seconds // _DAY} days, and its pattern holds no hash")


def _walk(block: Directive, inherited: _Effective, rules: _Rules) -> None:
    body = block.block or []
    own: _Effective = {}
    for d in body:
        if d.block is None:
            own.setdefault(d.name, []).append(d)
    effective = {**inherited, **own}
    if block.name == "location":
        _check_location(block, body, effective, rules)
    for log in own.get("access_log", []):
        words = [a for a in log.args[1:] if "=" not in a]
        used = words[0] if words else "combined"
        if log.args[:1] != ["off"] and _ADDRESS.search(rules.formats.get(used, "")) and not rules.address_disclosed.strip():
            rules.report(log, RULE_ADDRESS, log, f"writes the address of the visitor (format {used}): leave it out, or name the sentence that discloses it")
    for child in body:
        if child.block is not None and child.name in _LEVELS_WITH_A_ROOT:
            _walk(child, effective, rules)


def _scan(conf_paths: Union[PathLike, Iterable[PathLike]], use_git: Optional[bool], **options: Any) -> tuple[list[Finding], ScanResult]:
    scan = ScanResult(root=None, min_files=0)
    findings: list[Finding] = []
    for path, rel in _entries(conf_paths, use_git):
        try:
            text = read_named_text(path)
            tree = parse_nginx(text)
        except SourceError as exc:
            scan.unparsed.append(SourceProblem(path, rel, (exc.line if exc.line is not None else 1), exc.kind, exc.message))
            continue
        except NginxParseError as exc:
            scan.unparsed.append(SourceProblem(path, rel, exc.line, "unparsable", str(exc)))
            continue
        scan.files.append(ParsedFile(path, rel, _EMPTY_TREE, ""))
        rules = _Rules(rel, **options)
        for d in _every(tree):
            if d.name == "log_format" and d.args:
                rules.formats[d.args[0]] = " ".join(d.args[1:])
            if d.name == "location" and d.args[:1] == ["="]:
                rules.exact.add(d.args[-1])
        _walk(Directive("main", [], 1, block=tree), {}, rules)
        findings.extend(rules.findings)
    return sorted(findings, key=lambda f: (f.path, f.line, f.rule)), scan


def find_nginx_serving_problems(
    conf_paths: Union[PathLike, Iterable[PathLike]],
    *,
    hashed: Sequence[str] = (),
    entry_files: Sequence[str] = ENTRY_FILES,
    address_disclosed: str = "",
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every rule above over the configs *conf_paths* (files, or directories), plus one ``unparsed-file`` finding per unreadable one."""
    findings, scan = _scan(conf_paths, use_git, hashed=hashed, entry_files=entry_files, address_disclosed=address_disclosed)
    return sorted(findings + scan.unparsed_findings(), key=lambda f: (f.path, f.line, f.rule))


def assert_nginx_served_files(
    conf_paths: Union[PathLike, Iterable[PathLike]],
    *,
    hashed: Sequence[str] = (),
    entry_files: Sequence[str] = ENTRY_FILES,
    address_disclosed: str = "",
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, on fewer than *min_files* configs, and on one that cannot be parsed."""
    findings, scan = _scan(conf_paths, use_git, hashed=hashed, entry_files=entry_files, address_disclosed=address_disclosed)
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="switch the inherited line off in this location, or change what the location promises",
    )
