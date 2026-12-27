"""A test that waits on the wall clock is slow and flaky. Opt-in ratchet over the test files of a repo.

Flagged, one finding per line: Dart ``Future.delayed(const Duration(milliseconds`` and Python ``time.sleep(``. A test
that needs time to pass should inject the clock (a fake clock, ``fake_async``, a monkeypatched ``time.sleep``) or wait on
the condition it is really after. A real sleep makes the suite slower on every run and passes or fails with machine load.

Test files are every ``.py`` and ``.dart`` file under a ``test``/``tests`` directory (helpers and ``conftest.py``
included); a ``test_*.py`` script outside one is exploratory and not scanned. ``time.sleep``, ``asyncio.sleep``, ``trio.sleep`` and
``anyio.sleep`` are waits however they were imported in ``python_mode="ast"`` (``asyncio.sleep(0)``, a plain yield, is not).
A comment line (stripped text starting with ``#``) and a line inside a Python docstring are not waits. Keys are ``<repo-relative path>: <normalized line>``, so re-indenting or moving a line does not
churn the baseline; identical lines in one file are numbered (``key``, ``key #2``, ...), so each copy is its own finding.
A wait that is itself what the test is about takes ``# wallclock-ok: <reason>`` on the line of the call.

Enable it explicitly (NOT in the default set)::

    [tool.py_ci_shared]
    enable = ["wallclock_test_waits"]

Record the existing waits in ``tool/meta/baselines/wallclock_test_waits.json`` as ``{"accepted": {key: note}}``, one note
per entry saying why the wait is kept. Only a NEW wall-clock wait in a test fails. A ``*_dir`` keyword is resolved
against the repo root.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Optional, Union

from ._core.markers import marker_reason
from ._core import ImportAliases, ParsedFile, ScanResult
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core import walk as shared_walk
from ._core.source import spelled_out, text_lines
from ._core.shared_helpers import argument, constant_of
from ._text_ratchet import DEFAULT_BASELINE_DIR, TEST_DIR_NAMES, enforce_findings, normalize_line, record_finding, require_text_floor, text_scan

__all__ = ["WAIT_PATTERNS", "find_wallclock_test_waits", "assert_no_new_wallclock_test_waits"]

WAIT_PATTERNS = (
    re.compile(r"Future\.delayed\(\s*(?:const\s+)?Duration\(milliseconds"),  # Dart
    re.compile(r"\btime\s*\.\s*sleep\s*\("),  # Python
    re.compile(r"\b(?:asyncio|trio|anyio)\.sleep\((?!\s*0?\s*\))"),  # Python async
)


_SLEEPS = frozenset({"time.sleep", "asyncio.sleep", "trio.sleep", "anyio.sleep"})


def is_wallclock_test_file(rel: str) -> bool:
    """A ``.py`` or ``.dart`` file inside a ``test``/``tests`` directory (any name, so helpers and ``conftest.py`` count)."""
    parts = rel.split("/")
    return any(p in TEST_DIR_NAMES for p in parts[:-1]) and parts[-1].endswith((".py", ".dart"))


def _docstring_lines(tree: ast.Module) -> set[int]:
    """1-based line numbers inside a module, class or function docstring."""
    lines: set[int] = set()
    for node in shared_walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = node.body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            lines.update(range(body[0].lineno, (body[0].end_lineno or body[0].lineno) + 1))
    return lines


def _python_sleep_lines(tree: ast.Module) -> set[int]:
    """The lines holding a real ``time.sleep(...)`` call."""
    aliases = ImportAliases.from_tree(tree, scoped=True)
    lines: set[int] = set()
    for node in shared_walk(tree):
        if isinstance(node, ast.Call) and not _SLEEPS.isdisjoint(aliases.qualified_names(node)):
            seconds = constant_of(argument(node, 0, "delay", "seconds"), tree)
            if seconds is not None and seconds.value == 0:
                continue  # sleep(0) yields the thread, it does not wait
            lines.add(node.lineno)
    return lines


def _spells_a_wait(rel: str, text: str) -> bool:
    """Every wait call and every text pattern for Python spells ``sleep`` (or the Dart ``Future.delayed``): a Python file with neither has nothing to flag."""
    return not rel.endswith(".py") or "sleep" in spelled_out(text) or "Future.delayed" in text


def _find_check(root: Union[str, Path], *, python_mode: str = "ast", min_files: int = 1) -> FileCheck:
    if python_mode not in ("text", "ast"):
        raise ValueError(f"python_mode must be 'text' or 'ast', not {python_mode!r}")
    files, unreadable = text_scan(root, ("*.py", "*.dart"))
    # An unreadable file is in the corpus too: the gate reached it and reports it, so it counts toward the floor.
    corpus_count = sum(is_wallclock_test_file(f.rel) for f in files) + sum(is_wallclock_test_file(k.rsplit(": ", 1)[0]) for k in unreadable)
    require_text_floor("wallclock_test_waits", corpus_count, min_files=min_files, root=root)
    waiting = [f for f in files if is_wallclock_test_file(f.rel) and _spells_a_wait(f.rel, f.text)]
    # a Python file that does not parse has no entry: it has no docstrings to leave out and is held to the text rule
    facts: "dict[Path, tuple[set[int], Optional[set[int]]]]" = {}

    def visit(parsed: ParsedFile) -> None:
        facts[parsed.path] = (_docstring_lines(parsed.tree), _python_sleep_lines(parsed.tree) if python_mode == "ast" else None)

    def finish(_scan: ScanResult) -> "dict[str, str]":
        found = {k: v for k, v in unreadable.items() if is_wallclock_test_file(k.rsplit(": ", 1)[0])}
        for file in waiting:
            docstrings, real = facts.get(file.path, (set(), None))
            lines = text_lines(file.text)
            for number, line in enumerate(lines, start=1):
                if line.lstrip().startswith("#") or number in docstrings or len(marker_reason(lines, "wallclock-ok", number) or "") >= 10:
                    continue
                if real is not None:
                    waits = number in real
                else:
                    waits = any(pattern.search(line) for pattern in WAIT_PATTERNS)
                if waits:
                    record_finding(found, f"{file.rel}: {normalize_line(line)}", f"line {number} waits on the wall clock inside a test")
        return found

    return FileCheck([f.path for f in waiting if f.rel.endswith(".py")], visit, finish, min_files=0)


@checked_per_file(_find_check)
def find_wallclock_test_waits(root: Union[str, Path], *, python_mode: str = "ast", min_files: int = 1) -> dict[str, str]:
    """``{key: description}`` for each line of a test file under *root* that waits on the wall clock.

    ``python_mode="ast"`` (the default) flags only a real wait call in a Python file: ``time.sleep``, ``asyncio.sleep``,
    ``trio.sleep`` or ``anyio.sleep`` however it was imported (``from time import sleep`` included). A wait written inside a
    string literal is not a wait. A file that does not parse falls back to the text rule, so an unparsable file never escapes
    the gate. Dart is always matched by its text.
    ``python_mode="text"`` flags a line that contains ``time.sleep(`` anywhere, including inside a string literal. It is the
    rule every baseline recorded before 1.23.12 was written with; a refresh under it re-adds those keys.
    """
    return run_check(_find_check(root, python_mode=python_mode, min_files=min_files))


def _assert_check(repo_root: Union[str, Path], *, baseline_dir: Optional[str] = None, python_mode: str = "ast", min_files: int = 1) -> FileCheck:
    def report(found: "dict[str, str]") -> None:
        enforce_findings(
            "wallclock_test_waits",
            found,
            repo_root=repo_root,
            baseline_dir=baseline_dir or DEFAULT_BASELINE_DIR,
            label="wallclock_test_waits",
            guidance="A test that sleeps on the wall clock is slow and flaky. Inject the clock or wait on the condition instead, or accept it with a note.",
        )

    return _find_check(repo_root, python_mode=python_mode, min_files=min_files).then(report)


@checked_per_file(_assert_check)
def assert_no_new_wallclock_test_waits(
    repo_root: Union[str, Path], *, baseline_dir: Optional[str] = None, python_mode: str = "ast", min_files: int = 1
) -> None:
    """Fail on a wall-clock wait in a test that the baseline does not accept (``tool/meta/baselines/wallclock_test_waits.json``)."""
    run_check(_assert_check(repo_root, baseline_dir=baseline_dir, python_mode=python_mode, min_files=min_files))
