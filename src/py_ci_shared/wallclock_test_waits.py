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

from ._core.node_index import nodes_of
from ._core.markers import marker_reason
from ._core import DEFAULT_EXCLUDE, ImportAliases, ParsedFile, ScanResult
from ._core.corpus import iter_files, relative_posix
from ._core.errors import SourceError
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.source import spelled_out, text_lines
from ._core.shared_helpers import argument, constant_of
from ._gate_report import read_corpus_text
from ._text_ratchet import DEFAULT_BASELINE_DIR, TEST_DIR_NAMES, enforce_findings, normalize_line, record_finding, require_text_floor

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
    for node in nodes_of(tree, ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef):
        body = node.body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            lines.update(range(body[0].lineno, (body[0].end_lineno or body[0].lineno) + 1))
    return lines


def _python_sleep_lines(tree: ast.Module) -> set[int]:
    """The lines holding a real ``time.sleep(...)`` call."""
    aliases = ImportAliases.from_tree(tree, scoped=True)
    lines: set[int] = set()
    for node in nodes_of(tree, ast.Call):
        if not _SLEEPS.isdisjoint(aliases.qualified_names(node)):
            seconds = constant_of(argument(node, 0, "delay", "seconds"), tree)
            if seconds is not None and seconds.value == 0:
                continue  # sleep(0) yields the thread, it does not wait
            lines.add(node.lineno)
    return lines


def _spells_a_wait(source: str) -> bool:
    """Every wait call and every text pattern spells ``sleep`` or the Dart ``Future.delayed``: a Python file with neither has nothing to flag."""
    return "sleep" in spelled_out(source) or "Future.delayed" in source


def _waiting_lines(source: str, docstrings: "set[int]", real: "Optional[set[int]]") -> "list[tuple[int, str]]":
    """``(number, line)`` of each wait without a reason: the lines of *real* calls, or, where that is ``None``, the lines that match a pattern."""
    lines = text_lines(source)
    return [
        (number, line)
        for number, line in enumerate(lines, start=1)
        if (any(pattern.search(line) for pattern in WAIT_PATTERNS) if real is None else number in real)
        and not line.lstrip().startswith("#")
        and number not in docstrings
        and len(marker_reason(lines, "wallclock-ok", number) or "") < 10
    ]


def _waits_by_text(path: Path) -> "tuple[list[tuple[int, str]], str]":
    """The waits that the text rule sees in a file, and why it cannot be read, or an empty string. A binary file is not text and has none."""
    try:
        text = read_corpus_text(path)
    except SourceError as exc:
        return [], exc.message or exc.kind
    return ([] if text is None else _waiting_lines(text, set(), None)), ""


def _find_check(root: Union[str, Path], *, python_mode: str = "ast", min_files: int = 1, allow_unparsed: bool = False) -> FileCheck:
    if python_mode not in ("text", "ast"):
        raise ValueError(f"python_mode must be 'text' or 'ast', not {python_mode!r}")
    base = Path(root)
    listed = {path: relative_posix(path, base) for path in iter_files(base, ("*.py", "*.dart"), exclude=DEFAULT_EXCLUDE)}
    test_files = {path: rel for path, rel in listed.items() if is_wallclock_test_file(rel)}
    # Counted before any is read: a file that cannot be read is in the corpus too, the gate reached it and reports it.
    require_text_floor("wallclock_test_waits", len(test_files), min_files=min_files, root=root)
    waits: "dict[Path, list[tuple[int, str]]]" = {}

    def visit(parsed: ParsedFile) -> None:
        if _spells_a_wait(parsed.source):
            real = _python_sleep_lines(parsed.tree) if python_mode == "ast" else None
            waits[parsed.path] = _waiting_lines(parsed.source, _docstring_lines(parsed.tree), real)

    def finish(scan: ScanResult) -> "dict[str, str]":
        found: "dict[str, str]" = {}
        # Dart, and a Python file that does not parse: no tree tells a wait from a string or a docstring, so the text rule judges it
        as_text = {path for path, rel in test_files.items() if not rel.endswith(".py")} | {problem.path for problem in scan.unparsed}
        for path in as_text:
            waits[path], unreadable = _waits_by_text(path)
            if unreadable and not allow_unparsed:
                found[f"{test_files[path]}: unreadable"] = f"cannot be read as text ({unreadable}); the gate cannot judge it"
        for path, rel in test_files.items():
            for number, line in waits.get(path, ()):
                record_finding(found, f"{rel}: {normalize_line(line)}", f"line {number} waits on the wall clock inside a test")
        return found

    return FileCheck([path for path, rel in test_files.items() if rel.endswith(".py")], visit, finish, min_files=0)


@checked_per_file(_find_check)
def find_wallclock_test_waits(root: Union[str, Path], *, python_mode: str = "ast", min_files: int = 1, allow_unparsed: bool = False) -> dict[str, str]:
    """``{key: description}`` for each line of a test file under *root* that waits on the wall clock.

    ``python_mode="ast"`` (the default) flags only a real wait call in a Python file: ``time.sleep``, ``asyncio.sleep``,
    ``trio.sleep`` or ``anyio.sleep`` however it was imported (``from time import sleep`` included). A wait written inside a
    string literal is not a wait. A file that does not parse falls back to the text rule, so an unparsable file never escapes
    the gate. Dart is always matched by its text. A file that cannot be read as text is a finding, unless *allow_unparsed*.
    ``python_mode="text"`` flags a line that contains ``time.sleep(`` anywhere, including inside a string literal. It is the
    rule every baseline recorded before 1.23.12 was written with; a refresh under it re-adds those keys.
    """
    return run_check(_find_check(root, python_mode=python_mode, min_files=min_files, allow_unparsed=allow_unparsed))


def _assert_check(repo_root: Union[str, Path], *, baseline_dir: Optional[str] = None, python_mode: str = "ast", min_files: int = 1, allow_unparsed: bool = False) -> FileCheck:
    def report(found: "dict[str, str]") -> None:
        enforce_findings(
            "wallclock_test_waits",
            found,
            repo_root=repo_root,
            baseline_dir=baseline_dir or DEFAULT_BASELINE_DIR,
            label="wallclock_test_waits",
            guidance="A test that sleeps on the wall clock is slow and flaky. Inject the clock or wait on the condition instead, or accept it with a note.",
        )

    return _find_check(repo_root, python_mode=python_mode, min_files=min_files, allow_unparsed=allow_unparsed).then(report)


@checked_per_file(_assert_check)
def assert_no_new_wallclock_test_waits(
    repo_root: Union[str, Path], *, baseline_dir: Optional[str] = None, python_mode: str = "ast", min_files: int = 1, allow_unparsed: bool = False
) -> None:
    """Fail on a wall-clock wait in a test that the baseline does not accept (``tool/meta/baselines/wallclock_test_waits.json``)."""
    run_check(_assert_check(repo_root, baseline_dir=baseline_dir, python_mode=python_mode, min_files=min_files, allow_unparsed=allow_unparsed))
