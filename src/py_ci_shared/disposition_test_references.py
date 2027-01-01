"""Shared check: a test an audit disposition names must exist.

``audit_disposition_parity`` checks the FILES a disposition names. The commonest claim in these
dispositions is a different one -- "covered by `TestX`", "test: `test_y.py::test_z`" -- and it
was the claim that went unchecked. On 2026-09-12 a disposition recorded that a guard in
production_scrapers' ``scan_loop`` was tested; no test tripped it, and it was found only because a
synthesis agent looked. A named test that does not exist is the cheapest false RESOLVED there is.

What counts as a claim, inside a disposition paragraph (from ``**Disposition`` / ``Disposition:`` to
the next blank line):

* ``tests/<path>.py`` -- the file must exist; with ``::Name`` (or ``::Class::name``) each part must be
  defined in that file.
* a backticked ``TestSomething`` or ``test_something`` -- must be defined in some test file of the
  project. ``test_plan_test`` may also be the Dart test file ``test_plan_test.dart``, and a gate of this
  package whose name begins with ``test_`` is the gate.

Problem strings carry no line numbers, so a baseline of historical references (renamed since) survives
edits to the round files.
"""

from __future__ import annotations
from ._core.packed import LateDict
from ._core.source import resolve_cached
from ._core.folders import Listing
from ._core.visit_cache import facts_of_files
from ._core.node_index import nodes_of
from ._core.outcome import entries_word

import ast
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import NamedTuple, Optional

from ._core import DEFAULT_EXCLUDE, ParsedFile, ScanResult, iter_files, read_source
from ._core.perfile import FileCheck, checked_per_file, run_check
from .audit_round_format import closing_word, table_cells, without_fenced_blocks

__all__ = ["assert_disposition_tests_exist", "disposition_paragraphs", "find_closed_rows_without_a_test", "find_missing_test_references"]


_GATE_NAMES = frozenset(p.stem for p in Path(__file__).parent.glob("test_*.py"))
# A paragraph opener, or a markdown table row with a `Disposition` cell (`| X-1 | Disposition: fixed, `test_y` |`).
_DISPOSITION_START = re.compile(r"^\s*(?:-\s*)?(?:\*\*Disposition|Disposition:)")
_TABLE_DISPOSITION = re.compile(r"^\s*\|(?:.*\|)?\s*(?:\*\*)?Disposition\b")


# `.py` must end the path (`x.pyi` is not `x.py`); a parametrised id (`::test_x[case]`) keeps its name.
def _test_path(tests_dir: str) -> "re.Pattern[str]":
    """``<folder>/<file>.py[::A[::b]]``, with any prefix, under ``tests`` or under the folder that the project names instead."""
    folders = "|".join(re.escape(folder) for folder in sorted({"tests", tests_dir.strip("/")}))
    return re.compile(rf"(?<![\w/])((?:[\w.\-]+/)*(?:{folders})/[\w./\-]+?\.py)(?![\w])(?:::(\w+)(?:\[[^\]`\s]*\])?)?(?:::(\w+)(?:\[[^\]`\s]*\])?)?")


_TEST_NAME = re.compile(r"`((?:Test[A-Z]\w*)|(?:test_\w+))(?:\[[^\]`]*\])?(?:::(\w+)(?:\[[^\]`]*\])?)?`")


class _Defined:
    """Top-level-or-nested def/class names of one file, and each class's own members."""

    def __init__(self, names: set[str], members: dict[str, set[str]]) -> None:
        self.names = names
        self.members = members


def _definitions(tree: ast.Module) -> _Defined:
    names = {n.name for n in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)}
    members: dict[str, set[str]] = {}
    for node in nodes_of(tree, ast.ClassDef):
        if isinstance(node, ast.ClassDef):
            members.setdefault(node.name, set()).update(c.name for c in node.body if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    return _Defined(names, members)


def disposition_paragraphs(text: str) -> list[str]:
    """Every disposition paragraph in a round file, fenced blocks excluded. A table row with a ``Disposition``
    cell is a paragraph of its own. Windows path separators are normalised to ``/``."""
    out: list[str] = []
    current: list[str] = []
    fenced = False
    for line in text.replace("\\", "/").splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        if current:
            if line.strip() == "" or line.startswith("#") or line.lstrip().startswith("|"):
                out.append(" ".join(current))
                current = []
            else:
                current.append(line.strip())
                continue
        if _TABLE_DISPOSITION.match(line):
            out.append(line.strip())
        elif _DISPOSITION_START.match(line):
            current = [line.strip()]
    if current:
        out.append(" ".join(current))
    return out


def _member_problems(where: str, ref: str, first: str, second: str, defined: _Defined) -> set[str]:
    """``first`` must be defined; ``second`` (when given) must be a member of the CLASS ``first``."""
    if first not in defined.names:
        missing = [first] + ([second] if second and second not in defined.names else [])
        return {f"{where}: `{ref}::{part}`: not defined in that file" for part in missing}
    if second and second not in defined.members.get(first, set()):
        return {f"{where}: `{ref}::{second}`: not defined in that file"}
    return set()


def _referenced(para: str, project_root: Path, tests_dir: str, other_roots: "tuple[Path, ...]", there: Listing) -> "Iterator[tuple[str, Optional[Path], str, str]]":
    """``(reference as written, the file it means or None when there is none, class or function, member)`` for each path reference of one paragraph."""
    for raw, first, second in _test_path(tests_dir).findall(para):
        rel = raw.rstrip(".")
        # `x.py`, or with this project's own prefix (`pkg/tests/x.py`), or a SIBLING project's
        # (`other_pkg/tests/x.py`), resolved against that sibling.
        if rel.startswith(tests_dir + "/"):
            # A bare `x.py` in a SIBLING's round: the fix landed there and the round names the
            # package in its prose, not inside the backticks. A dashboard disposition citing
            # `test_check_indexes_reconciliation.py` (realtime_applications') read as missing here.
            candidates = [project_root / rel, *(r / rel for r in other_roots)]
        else:
            candidates = [project_root / rel, project_root / rel.split("/", 1)[-1]]
        candidates += [r.parent / rel for r in other_roots if rel.startswith(r.name + "/")]
        yield rel, next((c for c in candidates if there.kind(os.fspath(c)) == "file"), None), first, second


def _path_reference_problems(where: str, para: str, project_root: Path, tests_dir: str, other_roots: "tuple[Path, ...]", read: "_Read", there: Listing) -> set[str]:
    """`tests/<file>.py[::A[::b]]` references in one paragraph whose file or members are missing."""
    problems: set[str] = set()
    for rel, path, first, second in _referenced(para, project_root, tests_dir, other_roots, there):
        if path is None:
            problems.add(f"{where}: `{rel}`: no such test file")
            continue
        if not first:
            continue
        key = resolve_cached(path)
        if key in read.unparsed:
            problems.add(f"{where}: `{rel}`: cannot be parsed, so its tests cannot be confirmed ({read.unparsed[key]})")
            continue
        problems |= _member_problems(where, rel, first, second, read.defined[key])
    return problems


def _name_reference_problems(where: str, para: str, all_names: set[str], tests_dir: str, class_members: "dict[str, set[str]] | None" = None) -> set[str]:
    """Backticked `TestX` / `test_x` (optionally `TestX::member`, member of that class) that no test file defines."""
    problems: set[str] = set()
    for name, member in _TEST_NAME.findall(para):
        if name not in all_names:
            missing: "str | None" = name
        elif member and (member not in class_members.get(name, set()) if class_members is not None else member not in all_names):
            missing = member
        else:
            missing = None
        if missing:
            ref = f"{name}::{member}" if member else name
            problems.add(f"{where}: `{ref}`: no test of that name in {tests_dir}/")
    return problems


class _Read(NamedTuple):
    """What the pass read, by resolved path: the definitions of each file, and why the others could not be parsed."""

    defined: "Mapping[Path, _Defined]"
    unparsed: "dict[Path, str]"


def _find_check(
    audit_files: Iterable[Path],
    project_root: Path,
    *,
    tests_dir: str = "tests",
    other_roots: Iterable[Path] = (),
    allow_unparsed: bool = False,
) -> FileCheck:
    siblings = tuple(other_roots)
    test_files = [f for r in (project_root, *siblings) if (r / tests_dir).is_dir() for f in iter_files(r / tests_dir, ("*.py",), exclude=DEFAULT_EXCLUDE)]
    dart_names: set[str] = set()
    for r in (project_root, *siblings):
        if (r / tests_dir).is_dir():
            dart_names |= {f.stem for f in iter_files(r / tests_dir, ("test_*_test.dart",), exclude=DEFAULT_EXCLUDE)}
    # The paragraphs are text, read before the walk: a file that a reference names, outside the test folders too, is part of this check's corpus.
    audits, there = list(audit_files), Listing()
    told = facts_of_files(audits, lambda audit: list(disposition_paragraphs(read_source(audit))), project_root)
    paragraphs = [(audit.name, para) for audit, own in zip(audits, told) for para in own]
    cited = [path for _, para in paragraphs for _, path, first, _ in _referenced(para, project_root, tests_dir, siblings, there) if path is not None and first]
    definitions: "LateDict[Path, _Defined]" = LateDict()

    def visit(parsed: ParsedFile) -> None:
        definitions[resolve_cached(parsed.path)] = _definitions(parsed.tree)

    def finish(scan: ScanResult) -> list[str]:
        read = _Read(definitions, {resolve_cached(problem.path): problem.message for problem in scan.unparsed})
        all_names: set[str] = set(_GATE_NAMES) | dart_names
        class_members: dict[str, set[str]] = {}
        problems: set[str] = set()
        for f in test_files:
            key = resolve_cached(f)
            if key in read.unparsed:
                if not allow_unparsed:
                    problems.add(f"{f.name}: cannot be parsed, so the tests it defines cannot be confirmed ({read.unparsed[key]})")
                continue
            defined = read.defined[key]
            all_names.update(defined.names)
            for cls, members in defined.members.items():
                class_members.setdefault(cls, set()).update(members)
        for where, para in paragraphs:
            problems.update(_path_reference_problems(where, para, project_root, tests_dir, siblings, read, there))
            problems.update(_name_reference_problems(where, para, all_names, tests_dir, class_members))
        return sorted(problems)

    return FileCheck([*test_files, *cited], visit, finish, min_files=0)


@checked_per_file(_find_check)
def find_missing_test_references(
    audit_files: Iterable[Path],
    project_root: Path,
    *,
    tests_dir: str = "tests",
    other_roots: Iterable[Path] = (),
    allow_unparsed: bool = False,
) -> list[str]:
    """``<file>: <reference>: <why>`` for every named test that is not there.

    *other_roots* are sibling projects a disposition may cite: their test files resolve a
    `sibling/tests/x.py` path, and the names they define count for a bare `TestX` too -- a fix that
    landed in the sibling is tested there. A test file that cannot be parsed is itself a problem: the names
    it would define cannot be confirmed.
    """
    return run_check(_find_check(audit_files, project_root, tests_dir=tests_dir, other_roots=other_roots, allow_unparsed=allow_unparsed))


_ROW_ID = re.compile(r"\b[A-Z][A-Z0-9]*-\d+[a-z]?\b")
_TEST_FILE = re.compile(r"\b(?:[\w./-]*/)?(test_\w+|\w+_test)\b(?:\.(?:py|dart|ts))?")
_NO_TEST = re.compile(r"\bno test:\s*\S+(?:\s+\S+){2,}", re.IGNORECASE)
_FIXED = ("RESOLVED", "FIXED", "DONE")


def _row_text(cells: "list[str]") -> str:
    return " ".join(cells).replace("`", " ").replace("*", " ")


def _closed_rows(tracker: Path) -> "dict[str, str]":
    """``id -> text`` of every row of one tracker that is closed as fixed."""
    closed = {}
    for line in without_fenced_blocks(read_source(tracker)).splitlines():
        cells = table_cells(line) if line.lstrip().startswith("|") else []
        found = next((_ROW_ID.search(c) for c in cells if _ROW_ID.search(c)), None)
        if found and any(closing_word(c, _FIXED) for c in cells):
            closed[found.group(0)] = _row_text(cells)
    return closed


def find_closed_rows_without_a_test(audits_dir: Path, test_dirs: Iterable[Path], *, since: str) -> list[str]:
    """Rows of the trackers of rounds dated *since* or later that are closed as RESOLVED, FIXED or DONE and point at no test.

    A row points at one with the name of a test file that exists under *test_dirs*, with ``no test: <reason>`` of three words or
    more, or with the id of another row that is closed. Whether that test fails without the repair is a matter of review.
    """
    names = {f.stem for d in test_dirs for f in iter_files(d, ("*_test.dart", "test_*.py", "*_test.py", "*.spec.ts"))}
    problems = []
    found = sorted([*audits_dir.glob("*/TRACKER*.md"), *audits_dir.glob("implemented/*/TRACKER*.md")])
    trackers = [tracker for tracker in found if tracker.parent.name[:10] >= since]
    for tracker, closed in zip(trackers, facts_of_files(trackers, _closed_rows, audits_dir)):
        for row, text in closed.items():
            others = (set(_ROW_ID.findall(text)) - {row}) & closed.keys()
            if not others and not _NO_TEST.search(text) and not {m.group(1) for m in _TEST_FILE.finditer(text)} & names:
                problems.append(f"{tracker.parent.name}/{tracker.name}: {row} is closed and names no test that exists, and no reason (`no test: ...`)")
    return problems


def _assert_check(
    audit_files: Iterable[Path],
    project_root: Path,
    *,
    known: Iterable[str] = (),
    min_files: int = 1,
    tests_dir: str = "tests",
    other_roots: Iterable[Path] = (),
    allow_unparsed: bool = False,
) -> FileCheck:
    known = list(known)  # consumed on more than one path below; a generator would be empty the second time
    import pytest

    files = list(audit_files)
    if len(files) < min_files:
        pytest.fail(f"only {len(files)} audit file(s) given; expected at least {min_files} -- this would check nothing")

    def report(missing: list[str]) -> None:
        found = set(missing)
        new, stale = sorted(found - set(known)), sorted(set(known) - found)
        if new or stale:
            pytest.fail(
                (f"{len(new)} disposition(s) name a test that does not exist:\n  " + "\n  ".join(new) if new else "")
                + (f"\n{len(stale)} accepted {entries_word(len(stale))} now resolve -- remove them:\n  " + "\n  ".join(stale) if stale else "")
            )

    return _find_check(files, project_root, tests_dir=tests_dir, other_roots=other_roots, allow_unparsed=allow_unparsed).then(report)


@checked_per_file(_assert_check)
def assert_disposition_tests_exist(
    audit_files: Iterable[Path],
    project_root: Path,
    *,
    known: Iterable[str] = (),
    min_files: int = 1,
    tests_dir: str = "tests",
    other_roots: Iterable[Path] = (),
    allow_unparsed: bool = False,
) -> None:
    """Shrink-only: a missing reference not in *known* fails, and so does a *known* one that resolves again."""
    run_check(
        _assert_check(
            audit_files,
            project_root,
            known=known,
            min_files=min_files,
            tests_dir=tests_dir,
            other_roots=other_roots,
            allow_unparsed=allow_unparsed,
        )
    )
