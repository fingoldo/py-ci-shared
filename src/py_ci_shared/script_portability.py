"""A tracked script has ``eol=lf`` in ``.gitattributes``, and a shell script the mode 100755 in the index.

A script that is started by its ``#!`` line then works on Linux when it was committed from Windows. Two things break it
without a word on the machine that wrote it:

* **carriage returns.** With ``core.autocrlf=true`` a checkout writes CRLF, and an image built from that checkout answers
  ``/bin/sh^M: not found``. Every tracked file that begins with ``#!`` therefore needs the attribute ``eol=lf`` in
  ``.gitattributes``.
* **the mode.** On Windows every file looks executable and ``git add`` records 100644, so ``./deploy/start.sh`` is "permission
  denied" elsewhere. Shell scripts (``*.sh``, and files with a shell in their ``#!`` line, such as git hooks) need the mode
  100755 in the index: ``git update-index --chmod=+x <file>``.

A Python file is started as ``python file.py`` or with ``-m``, so its mode is left alone. Modes and attributes are read from
git, never from the disk; a folder without git cannot be checked and fails.

Usage in a consumer's meta test::

    from py_ci_shared.script_portability import assert_script_portability

    def test_scripts_are_portable():
        assert_script_portability(REPO_ROOT)
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ParsedFile, ScanResult, SourceProblem, relative_posix
from ._core.folders import files_there
from ._core.visit_cache import call_gate, visit_files
from ._gate_run import enforce_findings
from .comment_repo_paths import _EMPTY_TREE
from .committed_line_endings import _git, _records

__all__ = ["REFRESH_FLAG", "RULE_EOL", "RULE_MODE", "assert_script_portability", "find_unportable_scripts"]

RULE_EOL = "script-without-eol-lf"
RULE_MODE = "script-not-executable"
GATE = "script_portability"
REFRESH_FLAG = "--refresh-script-portability-baseline"
_REGULAR = ("100644", "100755")
_SHELL = re.compile(rb"^#!.*\b(?:ba|da|k|z)?sh\b")


def _shebangs(root: Path) -> dict[str, tuple[str, bytes]]:
    """``path -> (mode in the index, first line)`` of every tracked file that begins with ``#!``, also behind or between NUL bytes: a shell cannot start such a file."""
    modes = {path: head.split()[0] for head, path in _records(_git(root, "ls-files", "-s", "-z"))}
    # A corpus of a test keeps its scripts as `*.canary`: nothing starts them.
    files = files_there(root / path for path, mode in modes.items() if mode in _REGULAR and not path.endswith(".canary"))
    first_lines = call_gate(lambda: _first_lines(files, root))
    return {path: (modes[path], first) for path, first in first_lines.items()}


def _first_lines(files: Sequence[Path], root: Path) -> dict[str, bytes]:
    """``path -> first line`` of those of *files* that begin with ``#!``."""
    out: dict[str, bytes] = {}

    def visit(file: Path) -> None:
        with file.open("rb") as handle:
            first = handle.readline(200)
        first = first[3:] if first.startswith(b"\xef\xbb\xbf") else first
        if first.replace(b"\0", b"").lstrip(b"\xff\xfe").startswith(b"#!"):
            out[relative_posix(file, root)] = first

    visit_files(files, visit, root)
    return out


def _eol(root: Path, paths: Sequence[str]) -> dict[str, str]:
    if not paths:
        return {}
    stdin = b"".join(p.encode("utf-8", "surrogateescape") + b"\0" for p in paths)
    fields = _git(root, "check-attr", "-z", "--stdin", "eol", stdin=stdin).decode("utf-8", "surrogateescape").split("\0")
    return {fields[i]: fields[i + 2] for i in range(0, len(fields) - 2, 3)}


def _scan(root: Path, skip: Sequence[str]) -> tuple[list[Finding], ScanResult]:
    scripts = {p: v for p, v in _shebangs(root).items() if not p.startswith(tuple(skip))}
    eol = _eol(root, sorted(scripts))
    scan = ScanResult(root=root, min_files=0)
    findings: list[Finding] = []
    for path, (mode, first) in sorted(scripts.items()):
        if b"\0" in first:
            scan.unparsed.append(SourceProblem(root / path, path, 1, "unreadable", "holds a NUL byte in its first line (UTF-16?): nothing can start it"))
            continue
        scan.files.append(ParsedFile(root / path, path, _EMPTY_TREE, ""))
        if eol.get(path) != "lf":
            message = "begins with #! and has no eol=lf in .gitattributes: a Windows checkout gives it CRLF, and it does not start"
            findings.append(Finding(path, 1, RULE_EOL, message, key=f"{RULE_EOL}::{path}"))
        if mode != "100755" and (path.endswith(".sh") or _SHELL.match(first)):
            message = f"is a shell script with the mode {mode}: git update-index --chmod=+x {path}"
            findings.append(Finding(path, 1, RULE_MODE, message, key=f"{RULE_MODE}::{path}"))
    return findings, scan


def find_unportable_scripts(repo_root: Union[str, Path], *, skip: Sequence[str] = ()) -> list[Finding]:
    """Every tracked script that a Windows checkout or commit breaks. *skip* holds starts of repo-relative paths."""
    return _scan(Path(repo_root), skip)[0]


def assert_script_portability(
    repo_root: Union[str, Path],
    *,
    skip: Sequence[str] = (),
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
) -> None:
    """Fail on an unportable script, and on fewer than *min_files* tracked files with a ``#!`` line."""
    findings, scan = _scan(Path(repo_root), skip)
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="commit scripts so that they start on another system",
    )
