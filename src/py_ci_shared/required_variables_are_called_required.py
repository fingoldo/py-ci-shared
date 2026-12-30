"""What a container refuses to start without is not called optional where somebody sets it.

One app's start script stopped without ``API_ORIGIN``; the file of the hosting platform said of the same variable "Empty is
valid". Who believed it had a service that never came up.

The start scripts are the ones a Dockerfile's ``CMD`` or ``ENTRYPOINT`` names, and the shell scripts they call. Such a script
demands a variable with ``${NAME:?...}`` or with ``[ -z "$NAME" ]`` and an ``exit`` that is not 0 behind it. Read for it are the
files of hosting platforms (``railway.toml``, ``render.yaml``, ``fly.toml``, ``app.json``, compose files), the examples of an
environment (``.env.example``) and every README: within three lines of the name nothing may say "optional", "empty is valid",
"may be empty", "can be left empty", "not required" or "defaults to". The words count for the variable that stands nearest
before them in the same paragraph.

Usage in a consumer's meta test::

    from py_ci_shared.required_variables_are_called_required import assert_required_variables_are_called_required

    def test_required_variables_are_called_required():
        assert_required_variables_are_called_required(REPO_ROOT)
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ParsedFile, ScanResult, iter_files, relative_posix
from ._core.source import text_lines
from ._gate_report import facts_of_texts
from ._gate_run import enforce_findings
from ._shell_blocks import parse_shell
from .comment_repo_paths import _EMPTY_TREE
from .container_builds_are_pinned import CONTAINER_FILES, _instructions

__all__ = ["DOCUMENTS", "REFRESH_FLAG", "RULE", "assert_required_variables_are_called_required", "find_required_called_optional", "required_variables"]

RULE = "required-variable-called-optional"
GATE = "required_variables_are_called_required"
REFRESH_FLAG = "--refresh-required-variables-are-called-required-baseline"
DOCUMENTS = (
    *("railway.toml", "railway.json", "render.yaml", "fly.toml", "app.json", "app.yaml"),
    *("docker-compose*.yml", "docker-compose*.yaml", "compose*.yml", "compose*.yaml"),
    *(".env.example", ".env.sample", "*.env.example", "README*.md"),
)
_DEMANDED = re.compile(r"\$\{([A-Za-z_]\w*):?\?")
_EMPTY = re.compile(r"^(?:\[\[?|test)\s+-z\s+[\"']?\$\{?([A-Za-z_]\w*)")
_FAILS = re.compile(r"^(?:exit|return)\s+(?!0\b)\S+")
_CALLS_IT_OPTIONAL = re.compile(
    r"(?<!not )(?<!n't )(?<!no longer )(?<!never )\boptional\b"
    r"|\bempty is (?:valid|fine|ok|allowed)\b|\b(?:may|can) be (?:left )?(?:empty|unset|blank|out)\b|\bnot required\b|\bdefaults to\b",
    re.IGNORECASE,
)


def _demanded_by(text: str) -> set[str]:
    statements = parse_shell(text_lines(text))
    assigned = {m.group(1) for s in statements for m in [re.match(r"^([A-Za-z_]\w*)=", s.text)] if m}
    names = {name for s in statements for name in _DEMANDED.findall(s.text)}
    for i, statement in enumerate(statements):
        m = _EMPTY.match(statement.text)
        if m is None:
            continue
        # What runs when it is empty: the rest of the line behind `&&`, or the body that opens next.
        body = next((s.block for s in statements[i + 1 : i + 2]), None)
        behind = [s for s in statements[i + 1 :] if s.block == body and (s.block != statement.block or (s.conditional and s.line == statement.line))]
        if any(_FAILS.match(s.text) for s in behind):
            names.add(m.group(1))
    return {n for n in names - assigned if not n.isdigit() and n.isupper()}


def required_variables(repo_root: Union[str, Path], *, use_git: Optional[bool] = None) -> tuple[dict[str, str], list[Path]]:
    """``name -> start script`` of every variable a start script demands, and the start scripts that were read."""
    scan = ScanResult(root=Path(repo_root), min_files=0)
    found = _required(Path(repo_root), scan, use_git)
    scan.check_unparsed()
    return found


def _required(root: Path, scan: ScanResult, use_git: Optional[bool]) -> tuple[dict[str, str], list[Path]]:
    scripts: dict[str, Path] = {}
    for path in iter_files(root, ("*.sh",), use_git=use_git):
        scripts.setdefault(path.name, path)
    wanted: list[str] = []
    for dockerfile in iter_files(root, CONTAINER_FILES, use_git=use_git):
        for _, instruction in _instructions(scan.text_of(dockerfile, relative_posix(dockerfile, root)) or ""):
            if re.match(r"(?:CMD|ENTRYPOINT)\s", instruction, re.IGNORECASE):
                wanted.extend(posixpath.basename(p) for p in re.findall(r"[\w./-]+\.sh\b", instruction))
    names: dict[str, str] = {}
    read: list[Path] = []
    while wanted:
        script = scripts.get(wanted.pop())
        if script is None or script in read:
            continue
        read.append(script)
        text = scan.text_of(script, relative_posix(script, root)) or ""
        for name in _demanded_by(text):
            names.setdefault(name, relative_posix(script, root))
        wanted.extend(posixpath.basename(p) for s in parse_shell(text_lines(text)) for p in re.findall(r"[\w./-]+\.sh\b", s.text))
    return names, read


_ASSIGNED = re.compile(r"\s*(?:[#;]\s*)?[A-Z][A-Z0-9_]*\s*=")


def _claims(text: str, names: frozenset[str]) -> list[tuple[int, str, str]]:
    out: list[tuple[int, str, str]] = []
    last: Optional[tuple[int, str]] = None
    pending: list[tuple[int, str]] = []
    for number, line in enumerate(text_lines(text), start=1):
        if not line.strip(" \t#/*;"):
            last, pending = None, []
            continue
        assigned = _ASSIGNED.match(line)
        if assigned:
            last = None  # "# optional" above `NAME=` speaks of that name, not of the one before
        else:
            pending = []
        # A word in capitals is a variable when it has an underscore, or when a script demands it: a README also says "CSP" and "RUNTIME".
        words = [(m.start(), 0, m.group(0)) for m in re.finditer(r"(?<!\w)[A-Z][A-Z0-9_]*(?!\w)", line) if "_" in m.group(0) or m.group(0) in names]
        words += [(m.start(), 1, m.group(0)) for m in _CALLS_IT_OPTIONAL.finditer(line)]
        for _, is_claim, word in sorted(words):
            if not is_claim:
                last = (number, word)
                out.extend((n, word, claim) for n, claim in pending if word in names)
                pending = []
            elif last is None:
                pending.append((number, word))
            elif number - last[0] <= 3 and last[1] in names:
                out.append((number, last[1], word))
        if assigned:
            last, pending = None, []
    return out


def _scan(root: Path, use_git: Optional[bool]) -> tuple[list[Finding], ScanResult]:
    scan = ScanResult(root=root, min_files=0)
    names, read = _required(root, scan, use_git)
    scan.files.extend(ParsedFile(p, relative_posix(p, root), _EMPTY_TREE, "") for p in read)
    findings: list[Finding] = []
    demanded = frozenset(names)
    claims, problems = facts_of_texts(iter_files(root, DOCUMENTS, use_git=use_git) if names else [], lambda _, text: _claims(text, demanded), root)
    scan.unparsed.extend(problems)
    for rel, own in claims:
        for line, name, claim in own:
            message = f"says {claim!r} of {name}, without which {names[name]} does not start"
            findings.append(Finding(rel, line, RULE, message, key=f"{RULE}::{rel}::{name}"))
    return sorted(findings, key=lambda f: (f.path, f.line, f.message)), scan


def find_required_called_optional(repo_root: Union[str, Path], *, use_git: Optional[bool] = None) -> list[Finding]:
    """Every place that calls a variable optional which a start script demands."""
    return _scan(Path(repo_root), use_git)[0]


def assert_required_variables_are_called_required(
    repo_root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on such a place, and on fewer than *min_files* start scripts found through the Dockerfiles."""
    findings, scan = _scan(Path(repo_root), use_git)
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="say that the variable is required, or give the script a default",
    )
