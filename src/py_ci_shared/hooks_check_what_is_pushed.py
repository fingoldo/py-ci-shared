"""A git hook checks the commit that leaves the machine, all of it, and a release cannot be waved through.

Reported in the hooks, and the first rule in *scripts* too:

* ``dropped-exit-code``: the output of an analyzer, a linter or a test run goes through a pipe into ``grep``, ``tail``, ``head``,
  ``tee`` or ``sed``, and the script has no ``pipefail``. The shell then sees the exit code of the last command, which is 0 for a
  failed run. A pipe inside ``$(...)`` whose text is only shown counts too: its exit code is lost the same way;
* ``working-tree-checked``: a ``pre-push`` that runs a check and never compares the working tree with what is pushed. A fix
  that was never committed makes it pass. Accepted: ``git diff --quiet <sha>``, ``git status --porcelain``, ``git stash``,
  ``git worktree add``, ``git archive``, or a script whose name says ``pushed`` or ``clean``;
* ``renames-left-out``: ``git diff --cached --diff-filter=ACM`` without ``R``. A file that is moved and changed in one commit
  is then checked by nothing;
* ``release-can-skip``: a hook reads an environment variable that turns a check off (``SKIP_…``, ``NO_…``, ``…_WAIVE_…``,
  ``FAST…``) and never looks at ``refs/tags/``, so a release goes out with the same shortcut as a draft.

A line with ``# hook accepts: reason`` on it or directly above is left alone.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ParsedFile, ScanResult, relative_posix
from ._core.outcome import add_note
from ._gate_run import enforce_findings
from .comment_repo_paths import _EMPTY_TREE

__all__ = ["REFRESH_FLAG", "assert_hooks_check_what_is_pushed", "find_hooks_not_checking_what_is_pushed"]

GATE = "hooks_check_what_is_pushed"
REFRESH_FLAG = "--refresh-hooks-check-what-is-pushed-baseline"
RULE_EXIT = "dropped-exit-code"
RULE_TREE = "working-tree-checked"
RULE_RENAME = "renames-left-out"
RULE_RELEASE = "release-can-skip"
_CHECK = r"(?:(?:flutter|dart)\s+(?:analyze|test|format)|pytest|ruff\s+(?:check|format)|mypy|eslint|npm\s+(?:run\s+)?(?:test|lint)|go\s+(?:test|vet)|cargo\s+(?:test|clippy)|tool/[\w.-]*check[\w.-]*)"
_RUNS_A_CHECK = re.compile(_CHECK)
_PIPED = re.compile(_CHECK + r"[^|\n]*[^|\n]\|(?!\|)\s*(?:grep|tail|head|tee|sed|awk|cat)\b")
_PIPEFAIL = re.compile(r"\bset\s+[^\n;]*\bpipefail\b|\bPIPESTATUS\b")
_SHELL = re.compile(r"\A#!.*\b(?:ba|z|da|k)?sh\b")
_KNOWS_THE_PUSH = re.compile(
    r"\bgit\b[^\n;&|]*\b(?:diff\b[^\n;&|]*--quiet|status\b[^\n;&|]*--porcelain|stash\b|worktree\s+add|archive\b)|[\w/.-]*(?:pushed|clean)[\w-]*\.(?:sh|py)"
)
_CACHED_DIFF = re.compile(r"\bgit\b[^\n;&|]*\bdiff\b[^\n;&|]*--(?:cached|staged)[^\n;&|]*")
_FILTER = re.compile(r"--diff-filter=([A-Z]+)\b")
_TURNS_OFF = re.compile(r"\$\{?((?:[A-Z0-9]+_)*(?:SKIP|NO|WAIVE|FAST|QUICK|BYPASS|DISABLE)(?:_[A-Z0-9]+)*)\b")
_ACCEPTED = re.compile(r"#\s*hook accepts:\s*\S")


def _logical_lines(text: str) -> Iterator[tuple[int, str, bool]]:
    """Every command line with its number, continuation lines joined, and whether a note accepts it."""
    pending, start, noted = "", 0, False
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not pending and (stripped.startswith("#") or not stripped):
            noted = bool(_ACCEPTED.search(stripped))
            continue
        start = start or number
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        whole = pending + stripped
        yield start, whole, noted or bool(_ACCEPTED.search(whole))
        pending, start, noted = "", 0, False
    if pending:
        yield start, pending, noted


def _dropped_exit_codes(rel: str, lines: Iterable[tuple[int, str]], text: str) -> Iterator[Finding]:
    if _PIPEFAIL.search(text):
        return
    for number, line in lines:
        if m := _PIPED.search(line):
            yield Finding(rel, number, RULE_EXIT, f"`{m.group(0)[:90]}`: a failed run ends with the exit code of the last command; set pipefail")


def _hook_findings(rel: str, name: str, lines: Sequence[tuple[int, str]]) -> Iterator[Finding]:
    code = "\n".join(line for _, line in lines)
    first_check = next((number for number, line in lines if _RUNS_A_CHECK.search(line)), None)
    if name.startswith("pre-push") and first_check and not _KNOWS_THE_PUSH.search(code):
        yield Finding(rel, first_check, RULE_TREE, "the checks read the working tree, and nothing compares it with the commit that is pushed")
    for number, line in lines:
        for diff in _CACHED_DIFF.findall(line):
            kinds = _FILTER.search(diff)
            if kinds and "M" in kinds.group(1) and "R" not in kinds.group(1):
                yield Finding(rel, number, RULE_RENAME, f"--diff-filter={kinds.group(1)} leaves out a file that was moved and changed: add R")
    if "refs/tags" in code:
        return
    seen: set[str] = set()
    for number, line in lines:
        for variable in _TURNS_OFF.findall(line):
            if variable not in seen:
                seen.add(variable)
                yield Finding(rel, number, RULE_RELEASE, f"{variable} leaves a check out, also when a release tag is pushed", key=f"{RULE_RELEASE}::{variable}")


def _scan(hooks_dir: Path, scripts: Sequence[Path]) -> tuple[list[Finding], ScanResult]:
    root = hooks_dir.parent
    scan = ScanResult(root=root, min_files=0)
    findings: list[Finding] = []
    hooks = [p for p in sorted(hooks_dir.iterdir()) if p.is_file() and not p.name.endswith(".sample")] if hooks_dir.is_dir() else []
    for path in [*hooks, *scripts]:
        text = path.read_bytes().decode("utf-8-sig", errors="replace")
        if not _SHELL.match(text) and path.suffix != ".sh":
            continue
        rel = relative_posix(path, root)
        scan.files.append(ParsedFile(path, rel, _EMPTY_TREE, ""))
        lines = [(number, line) for number, line, accepted in _logical_lines(text) if not accepted]
        findings.extend(_dropped_exit_codes(rel, lines, text))
        if path in hooks:
            findings.extend(_hook_findings(rel, path.name, lines))
    return findings, scan


def find_hooks_not_checking_what_is_pushed(hooks_dir: Union[str, Path], *, scripts: Sequence[Union[str, Path]] = ()) -> list[Finding]:
    """Every place where a hook in *hooks_dir* passes over something, and every dropped exit code in *scripts*."""
    return _scan(Path(hooks_dir), [Path(s) for s in scripts])[0]


def assert_hooks_check_what_is_pushed(
    hooks_dir: Union[str, Path],
    *,
    scripts: Sequence[Union[str, Path]] = (),
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
) -> None:
    """Fail on a hook that checks something else than what is pushed, and on a folder without a shell hook."""
    findings, scan = _scan(Path(hooks_dir), [Path(s) for s in scripts])
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="check the commit that is pushed, all of it, and keep the exit code",
    )
    if not (Path(hooks_dir) / "pre-push").is_file():
        add_note("no pre-push hook: what is pushed is checked by nothing here")
