"""One command written in several places has the same parts in all of them: Dockerfile, scripts, package.json and documents.

A page built with other flags than the released one is another page: one app tested its browser run on a JavaScript build
while the image shipped WebAssembly. A start command in a message that lacks a variable sends the reader into an error the
message was meant to prevent.

* **flutter build.** The flags that change the product (:data:`PRODUCT_FLAGS`) are the same at every ``flutter build <target>``
  as in the *reference* file. ``--dart-define``, an output folder and a build number may differ. Without the command in the
  reference file this half has nothing to compare and is left out.
* **families.** ``{pattern: (part, ...)}``: every line that matches the pattern holds every part.

Lines continued with a backslash are one line. A sentence that names the command without a flag is left alone, and so are
test files, which quote commands as data. A line that differs on purpose has ``command differs: <reason>`` in it or in the line above.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ScanResult, iter_files, relative_posix
from ._core.source import text_lines
from ._core.outcome import add_note
from ._gate_run import enforce_findings
from ._gate_report import facts_of_texts, text_scan_result

__all__ = ["PRODUCT_FLAGS", "REFRESH_FLAG", "assert_command_parity", "find_command_differences"]

RULE = "command-differs"
GATE = "command_parity"
REFRESH_FLAG = "--refresh-command-parity-baseline"
_MAY_HOLD_COMMANDS = ("Dockerfile*", "package.json", "Makefile", "justfile", "*.sh", "*.ps1", "*.bat", "*.yml", "*.yaml", "*.py", "*.js", "*.ts", "*.dart", "*.md")
#: Flags of ``flutter build`` that change what is built.
PRODUCT_FLAGS = (
    "--wasm",
    "--no-web-resources-cdn",
    "--web-resources-cdn",
    "--base-href",
    "--csp",
    "--debug",
    "--profile",
    "--release",
    "--split-debug-info",
    "--obfuscate",
    "-O",
)
#: Folders and files that tell what was, not what is.
HISTORY = ("audits/", "CHANGELOG", "NEWS")
_BUILD = re.compile(r"\bflutter(?:\.bat)?\s+build\s+(\w+)((?:[ \t]+[^\s&|;`\"'#)]+)*)")
#: A comment of a program explains a command; a comment of a script and a document tell the reader to type it.
_CODE_COMMENT = ("//", "/*", "* ")
_IS_TEST = re.compile(r"_test\.dart$|(?:^|/)test_[^/]*\.py$|\.(?:spec|test)\.[jt]s$")
_EXCUSE = re.compile(r"command differs:\s*\S+")


def _lines(text: str) -> Iterator[tuple[int, str, bool]]:
    """``(line, text with its continuations, whether it is excused)``."""
    start = 1
    parts: list[str] = []
    before = ""
    for number, line in enumerate(text_lines(text), start=1):
        if not parts:
            start = number
        if line.rstrip().endswith("\\"):
            parts.append(line.rstrip()[:-1])
            continue
        whole = " ".join([*parts, line])
        yield start, whole, bool(_EXCUSE.search(whole) or _EXCUSE.search(before))
        parts, before = [], line


def _flags(words: str) -> frozenset[str]:
    out = set()
    for word in words.split():
        if word.startswith("-O") or word.split("=")[0] in PRODUCT_FLAGS:
            out.add(word)
    return frozenset(out - {"--release"})  # the default of a build


def _builds(text: str) -> Iterator[tuple[int, str, frozenset[str]]]:
    for line, whole, excused in _lines(text):
        if whole.lstrip().startswith(_CODE_COMMENT):
            continue
        for m in _BUILD.finditer(whole):
            if not excused and re.search(r"\s-", m.group(2)):
                yield line, m.group(1), _flags(m.group(2))


def _families(rel: str, text: str, families: "tuple[tuple[str, tuple[str, ...]], ...]") -> Iterator[Finding]:
    for line, whole, excused in _lines(text) if families else ():
        for pattern, parts in families:
            missing = [p for p in parts if p not in whole]
            if missing and not excused and re.search(pattern, whole):
                yield Finding(rel, line, RULE, f"a command that matches `{pattern}` lacks {', '.join(missing)}", key=f"{RULE}::{rel}::{pattern}")


def _scan(root: Path, reference: str, families: Mapping[str, Sequence[str]], use_git: Optional[bool]) -> tuple[list[Finding], ScanResult, bool]:
    unread = ScanResult(root=root, min_files=0)
    source = root / reference
    wanted: dict[str, frozenset[str]] = {}
    for _, target, flags in _builds(unread.text_of(source, reference) or "") if source.is_file() else ():
        wanted.setdefault(target, flags)
    named = ((path, relative_posix(path, root)) for path in iter_files(root, _MAY_HOLD_COMMANDS, use_git=use_git))
    files = [path for path, rel in named if not (rel.startswith(HISTORY) or rel == reference or _IS_TEST.search(rel))]
    parts = tuple((pattern, tuple(needed)) for pattern, needed in families.items())
    commands, problems = facts_of_texts(files, lambda rel, text: (list(_families(rel, text, parts)), list(_builds(text)) if "build" in text else []), root)
    findings: list[Finding] = []
    for rel, (incomplete, builds) in commands:
        findings.extend(incomplete)
        for line, target, flags in builds:
            if target in wanted and flags != wanted[target]:
                differs = [f"without {f}" for f in sorted(wanted[target] - flags)] + [f"with {f}" for f in sorted(flags - wanted[target])]
                message = f"flutter build {target} {', '.join(differs)}, unlike {reference}"
                findings.append(Finding(rel, line, RULE, message, key=f"{RULE}::{rel}::{target}::{','.join(differs)}"))
    scan = text_scan_result(root, (rel for rel, _ in commands), unread.unparsed + problems)
    return sorted(findings, key=lambda f: (f.path, f.line, f.message)), scan, bool(wanted)


def find_command_differences(
    repo_root: Union[str, Path], *, reference: str = "Dockerfile", families: Optional[Mapping[str, Sequence[str]]] = None, use_git: Optional[bool] = None
) -> list[Finding]:
    """Every copy of a command under *repo_root* that lacks a part, or has one the *reference* does not have."""
    return _scan(Path(repo_root), reference, families or {}, use_git)[0]


def assert_command_parity(
    repo_root: Union[str, Path],
    *,
    reference: str = "Dockerfile",
    families: Optional[Mapping[str, Sequence[str]]] = None,
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a copy that differs, and on fewer than *min_files* files to compare."""
    findings, scan, compared = _scan(Path(repo_root), reference, families or {}, use_git)
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="give every copy the same parts, or write `command differs: <reason>` above it",
    )
    if not compared:
        add_note(f"{reference} has no flutter build with a flag, so builds were not compared")
