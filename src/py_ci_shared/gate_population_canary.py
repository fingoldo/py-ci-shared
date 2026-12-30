"""Shared harness: a pattern-matching gate must prove it still looks at something, and still matches it.

A gate reporting zero findings is either healthy ("I read 340 files and none offended") or inert ("I read
nothing"), and in a green suite the two are indistinguishable. glossum's 2026-09-01 audit, finding 06-F01: the
SDK-mock gate's pattern required ``(`` immediately after ``create``, so ``client.messages.create = AsyncMock(...)``
never entered its population. The gate matched exactly one file in the tree, that file sat in an exempt directory,
and so it reported an empty offending set while the defect it existed to catch sat untouched.

The distinguishing quantity is the candidate population -- the files the gate SCANNED, not the ones that matched --
plus a positive control for each pattern. Both are mechanical, and neither is specific to one repository.

What a gate module declares to opt in:

* ``_candidate_files()`` (or ``_CANDIDATE_FILES``): the files it walks. Non-empty is the whole assertion: a gate
  walking ``glossum/**/*.py`` has a population even in a repo where nothing matches.
* ``_CANARY``: strings at least one of the module's compiled patterns must match. For the gate above the set is
  ``(".messages.create(", ".messages.create = AsyncMock(", ".chat.completions.create(")`` -- the middle string is
  the one that would have failed on the day the gate was written.
* ``_EXPECTED_EMPTY_POPULATION = "<reason>"``: for a gate whose population is deliberately a filtered subset that
  can be empty today. It turns an invisible no-op into a recorded decision, and the reason has to be written out.

Usage in a consumer's test_meta folder::

    from py_ci_shared.gate_population_canary import (
        assert_every_gate_declares_its_population, assert_population_is_not_empty, assert_canary_is_matched,
        gate_canaries,
    )

    _HERE = Path(__file__).resolve().parent

    def test_every_baselined_gate_declares_its_population():
        assert_every_gate_declares_its_population(_HERE)

    @pytest.mark.parametrize("path", sorted(_HERE.glob("test_*.py")), ids=lambda p: p.name)
    def test_each_gate_examined_something(path):
        assert_population_is_not_empty(path)

    @pytest.mark.parametrize(("path", "canary"), gate_canaries(_HERE), ids=lambda v: getattr(v, "name", v))
    def test_each_declared_canary_is_matched(path, canary):
        assert_canary_is_matched(path, canary)
"""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path
from types import ModuleType
from typing import Any

from ._core.paths import display_root
from ._core.node_index import nodes_of
from ._core.ast_try import TRY_NODES
from ._core import parse_file
from ._core.corpus import one_path
from ._core.folders import files_there
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._core.source import read_bytes_cached

__all__ = [
    "CANARY",
    "CANDIDATE_CONSTANT",
    "CANDIDATE_FUNCTION",
    "EXPECTED_EMPTY",
    "MIN_REASON_LENGTH",
    "OFFENDING_FUNCTION",
    "assert_canary_is_matched",
    "assert_every_gate_declares_its_population",
    "assert_population_is_not_empty",
    "canary_problem",
    "compiled_patterns",
    "find_gates_without_population",
    "gate_canaries",
    "gate_modules",
    "load_gate",
    "population_problem",
]

CANDIDATE_FUNCTION = "_candidate_files"
CANDIDATE_CONSTANT = "_CANDIDATE_FILES"
CANARY = "_CANARY"
EXPECTED_EMPTY = "_EXPECTED_EMPTY_POPULATION"
OFFENDING_FUNCTION = "_build_offending_set"
MIN_REASON_LENGTH = 20


def _names_bound_in(tree: ast.Module) -> set[str]:
    """Every name *tree* binds at module level, including those under a module-level ``if``/``try``/``with``."""
    names: set[str] = set()
    stack: list[ast.stmt] = list(tree.body)
    while stack:
        node = stack.pop(0)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names |= {n.id for t in node.targets for n in nodes_of(t, ast.Name) if isinstance(n, ast.Name)}
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names |= {(a.asname or a.name).split(".", 1)[0] for a in node.names if a.name != "*"}
        elif isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
            stack.extend(node.body)
            stack.extend(getattr(node, "orelse", []))
        elif isinstance(node, TRY_NODES):
            stack.extend(getattr(node, "body", []))
            for handler in getattr(node, "handlers", []):
                stack.extend(handler.body)
            stack.extend(getattr(node, "orelse", []))
            stack.extend(getattr(node, "finalbody", []))
    return names


def _module_level_names(path: Path) -> set[str]:
    """Every name a module binds at module level: functions, classes, assignments and imports, including those under a
    module-level ``if``/``try``/``with`` (``try: from _shared import _candidate_files``).

    Read from the source rather than by importing, so the convention check costs one parse per gate and cannot be
    defeated by a module that fails to import in the checking environment. Raises ``py_ci_shared._core.SourceError``
    when the file cannot be read or parsed: an unreadable gate is not a gate without a population.
    """
    return _names_bound_in(parse_file(path))


def gate_modules(tests_dir: Path) -> list[Path]:
    """The ``test_*.py`` files of *tests_dir*, sorted: the gates a consumer parametrizes over."""
    return files_there(sorted(tests_dir.glob("test_*.py")))


def _find_check(tests_dir: Path, exempt: frozenset[str] = frozenset()) -> FileCheck:
    declared = {CANDIDATE_FUNCTION, CANDIDATE_CONSTANT, EXPECTED_EMPTY}
    gates = [one_path(path) for path in gate_modules(tests_dir) if path.name not in exempt]
    names: "dict[Path, set[str]]" = {}

    def visit(parsed: ParsedFile) -> None:
        names[parsed.path] = _names_bound_in(parsed.tree)

    def finish(scan: ScanResult) -> "list[str]":
        unparsed = {problem.path: problem for problem in scan.unparsed}
        out: list[str] = []
        for path in gates:
            problem = unparsed.get(path)
            if problem is not None:
                out.append(f"{path.name} ({problem.kind} at line {problem.line}: {problem.message})")
            elif OFFENDING_FUNCTION in names[path] and not (names[path] & declared):
                out.append(path.name)
        return out

    return FileCheck(gates, visit, finish, min_files=0)


def find_gates_without_population(tests_dir: Path, exempt: frozenset[str] = frozenset()) -> list[str]:
    """Gate modules that build an offending set without declaring the population they built it from."""
    return run_check(_find_check(tests_dir, exempt))


def load_gate(path: Path) -> ModuleType:
    """Import a gate module from its path, under a name that cannot collide with the real test module."""
    spec = importlib.util.spec_from_file_location(f"_gate_canary_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _population(module: ModuleType) -> list[Any] | None:
    """The files a gate says it walks, or None when it declares none."""
    builder = getattr(module, CANDIDATE_FUNCTION, None)
    if callable(builder):
        return list(builder())
    constant = getattr(module, CANDIDATE_CONSTANT, None)
    return None if constant is None else list(constant)


def population_problem(path: Path) -> str | None:
    """Why *path*'s gate examines nothing, or None when it examines something (or says why it cannot)."""
    module = load_gate(path)
    reason = getattr(module, EXPECTED_EMPTY, None)
    if isinstance(reason, str):
        if len(reason.strip()) < MIN_REASON_LENGTH:
            return f"{path.name}: {EXPECTED_EMPTY} needs a written reason, not {reason!r}"
        return None
    candidates = _population(module)
    if candidates is None:
        return None  # not an opted-in gate; the convention check is what reports those
    if not candidates:
        return (
            f"{path.name}: the gate examined 0 files, so its empty result says nothing about the tree. Fix what it "
            f"walks, or declare {EXPECTED_EMPTY} with the reason its population is legitimately a filtered subset."
        )
    return None


def compiled_patterns(module: ModuleType) -> dict[str, re.Pattern[str]]:
    """The module-level compiled patterns of *module*, by attribute name."""
    return {name: value for name, value in vars(module).items() if isinstance(value, re.Pattern) and not name.startswith("__")}


def gate_canaries(tests_dir: Path) -> list[tuple[Path, str]]:
    """``(gate, canary)`` for every string a gate declares its patterns must match."""
    out: list[tuple[Path, str]] = []
    for path in gate_modules(tests_dir):
        # called while pytest collects: a file whose text has no canary is not worth a parse
        if CANARY.encode() not in read_bytes_cached(path) or CANARY not in _module_level_names(path):
            continue
        canaries = getattr(load_gate(path), CANARY, ())
        if isinstance(canaries, (str, bytes)):
            raise TypeError(f"{path.name}: {CANARY} must be a tuple/list of strings; a bare string would be checked one character at a time")
        out.extend((path, canary) for canary in canaries)
    return out


def canary_problem(path: Path, canary: str) -> str | None:
    """Why no pattern in *path*'s gate matches *canary*, or None when one does."""
    patterns = compiled_patterns(load_gate(path))
    if not patterns:
        return f"{path.name}: declares {CANARY} but compiles no module-level pattern to match it against"
    if any(pattern.search(canary) for pattern in patterns.values()):
        return None
    return f"{path.name}: no pattern of {sorted(patterns)} matches its own canary {canary!r}; the gate no longer sees what it was written for"


def _assert_check(tests_dir: Path, exempt: frozenset[str] = frozenset(), *, min_files: int = 1) -> FileCheck:
    import pytest

    there = len(gate_modules(tests_dir))
    if there < min_files:
        pytest.fail(f"only {there} test_*.py file(s) in {display_root(tests_dir)}; expected at least {min_files} -- this would check nothing")

    def report(missing: "list[str]") -> None:
        if missing:
            pytest.fail(
                f"{len(missing)} gate(s) define {OFFENDING_FUNCTION}() with no {CANDIDATE_FUNCTION}() / "
                f"{CANDIDATE_CONSTANT} / {EXPECTED_EMPTY}: an empty result from them cannot be told from an empty "
                f"population:\n  " + "\n  ".join(missing)
            )

    return _find_check(tests_dir, exempt).then(report)


@checked_per_file(_assert_check)
def assert_every_gate_declares_its_population(tests_dir: Path, exempt: frozenset[str] = frozenset(), *, min_files: int = 1) -> None:
    """Fail on a gate that builds an offending set without saying which files it built it from, and on fewer than *min_files* gates in *tests_dir*."""
    run_check(_assert_check(tests_dir, exempt, min_files=min_files))


def assert_population_is_not_empty(path: Path) -> None:
    """Fail when a gate examined no files at all."""
    import pytest

    problem = population_problem(path)
    if problem:
        pytest.fail(problem)


def assert_canary_is_matched(path: Path, canary: str) -> None:
    """Fail when a gate's own positive control no longer matches its pattern."""
    import pytest

    problem = canary_problem(path, canary)
    if problem:
        pytest.fail(problem)
