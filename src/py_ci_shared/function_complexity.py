"""Shared ratchet: no NEW over-complex function, and the complex ones already there may not get more complex.

The same rule as :mod:`py_ci_shared.function_length`, for McCabe cyclomatic complexity instead of line count, against a
committed baseline ``{"path::Qual.name": ceiling}``:

* a function whose complexity exceeds *limit* and is not in the baseline fails - split the new branching into helpers;
* a baselined function above its ceiling fails;
* a baselined function that got simpler, or fell to *limit* or below, fails until the baseline is refreshed, so the
  gain is locked in rather than available to be spent again.

Complexity is ruff's C901 number, computed by :mod:`py_ci_shared.complexity_ratchet` from the AST (it matches
``ruff check --select C901`` on every function, so no ruff process is needed). This module keeps its original API and
baseline format for repositories that already call it; new code can use :mod:`py_ci_shared.complexity_ratchet`, which
adds ``fail_on_shrink``. Keys are ``path::Qual.name`` (nested functions under ``<locals>``), so moving a function does
not reset it.

Like :mod:`py_ci_shared.complexity_ratchet`, a file the parser cannot read fails the gate and blocks a refresh, unless
*allow_unparsed*, which tolerates it and leaves its baseline entries alone; an unreadable baseline fails by name.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional

from . import complexity_ratchet
from ._core.outcome import refresh_hint, refreshed_skip
from ._core import ParsedFile, ScanResult, dump_json, refresh_requested, scan_python
from ._core.node_index import block_children
from ._core.baseline import write_ratchet
from ._core.errors import BaselineError
from ._core.perfile import FileCheck, checked_per_file, run_check

__all__ = ["REFRESH_FLAG", "assert_complexity_does_not_grow", "complexity_problems", "function_complexities", "write_complexity_baseline"]

REFRESH_FLAG = "--refresh-function-complexity-baseline"


def _def_lines(tree: ast.AST, rel: str) -> dict[int, str]:
    """``{def line: "rel::Qual.name"}`` for every function in ``tree`` (a class adds ``Name.``, a function ``name.<locals>.``).

    A def can only sit in a statement block (a body, an ``else``, a ``finally``, an ``except`` or ``case`` clause), so only statements are visited: the recursive walk this
    replaced went through every expression node of every file."""
    out: dict[int, str] = {}
    stack: list[tuple[ast.AST, str]] = [(tree, "")]
    while stack:
        node, prefix = stack.pop()
        for child in reversed(block_children(node)):
            if isinstance(child, ast.ClassDef):
                stack.append((child, f"{prefix}{child.name}."))
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{prefix}{child.name}"
                out[child.lineno] = f"{rel}::{qual}"
                stack.append((child, f"{qual}.<locals>."))
            else:
                stack.append((child, prefix))
    return out


def _over_limit(parsed: ParsedFile, limit: int, all_keys: set[str]) -> dict[str, int]:
    """The functions of one file over *limit* with their complexity; the keys of all its functions are added to *all_keys*."""
    all_keys.update(_def_lines(parsed.tree, parsed.rel).values())
    values: dict[str, int] = {}
    complexity_ratchet._measure_tree(parsed.tree, parsed.rel, values, {})
    return {key: value for key, value in values.items() if value > limit}


def function_complexities(files: Iterable[Path], root: Path, *, limit: int) -> tuple[dict[str, int], set[str]]:
    """``({"path::Qual.name": complexity for every function over limit}, {every function key measured})``. Unparsable
    files are not measured here; :func:`assert_complexity_does_not_grow` fails on them."""
    all_keys: set[str] = set()
    values: dict[str, int] = {}
    for parsed in scan_python([Path(f) for f in files], root=Path(root)):
        values.update(_over_limit(parsed, limit, all_keys))
    return values, all_keys


def complexity_problems(complexities: dict[str, int], all_keys: set[str], baseline: dict[str, int], *, limit: int) -> list[str]:
    """Messages for functions whose complexity rose over their baseline ceiling, fell under it, or is over ``limit`` with no baseline entry."""
    problems: list[str] = []
    for key, n in sorted(complexities.items()):
        if key in baseline:
            if n > baseline[key]:
                problems.append(f"{key}: complexity {n}, over its ceiling of {baseline[key]} -- put the new branching in a helper")
            elif n < baseline[key]:
                problems.append(f"{key}: complexity {n}, under its ceiling of {baseline[key]} -- refresh the baseline to lock the gain in")
        else:
            problems.append(f"{key}: complexity {n}, over the limit of {limit} -- split it into helpers")
    for key in sorted(set(baseline) - set(complexities)):
        if key in all_keys:
            problems.append(f"{key}: now within the limit of {limit} -- remove the entry (a refresh drops it)")
        else:
            problems.append(f"{key}: in the baseline but gone -- remove the entry, or run " + refresh_hint(REFRESH_FLAG, "function_complexity") + " to drop it")
    return problems


def write_complexity_baseline(
    path: Path, complexities: dict[str, int], *, grow: Optional[bool] = None, request: Any = None, unparsed: Iterable[str] = ()
) -> None:
    """Write every over-limit function with its complexity as its ceiling; atomic, sorted, LF. Shrink-only unless growth
    is allowed (``PY_CI_SHARED_REFRESH_ALLOW_GROW=1``, ``--py-ci-refresh-grow`` or *grow*). Entries in an *unparsed*
    file are kept. Raises :class:`BaselineError` when the existing baseline is unreadable."""
    previous = complexity_ratchet.load_complexity_baseline(path) if Path(path).is_file() else None
    current = dict(complexities)
    if previous is not None:
        current.update(complexity_ratchet.held_by_unparsed(previous, unparsed))
    write_ratchet(path, dict(sorted(current.items())), gate="function-complexity", previous=previous, render=dump_json, grow=grow, request=request)


def _growth_check(
    files: Iterable[Path],
    root: Path,
    baseline_path: Path,
    *,
    limit: int = 25,
    min_functions: int = 50,
    refresh: Optional[bool] = None,
    request: Any = None,
    grow: Optional[bool] = None,
    allow_unparsed: bool = False,
) -> FileCheck:
    """:func:`assert_complexity_does_not_grow` as a per-file check."""
    complexities: dict[str, int] = {}
    all_keys: set[str] = set()

    def visit(parsed: ParsedFile) -> None:
        complexities.update(_over_limit(parsed, limit, all_keys))

    def finish(scan: ScanResult) -> None:
        import pytest

        if len(all_keys) < min_functions:
            pytest.fail(f"only {len(all_keys)} function(s) measured; expected at least {min_functions} -- the file walk broke and this would check nothing")
        unparsed = [u.rel for u in scan.unparsed]
        problems = [] if allow_unparsed else [f"{u.rel}:{u.line}: {u.kind}, so its functions were not measured: {u.message}" for u in scan.unparsed]
        if refresh if refresh is not None else refresh_requested(REFRESH_FLAG, request):
            if problems:
                pytest.fail("cannot refresh the function-complexity baseline while files are unparsable:\n  " + "\n  ".join(problems))
            try:
                write_complexity_baseline(baseline_path, complexities, grow=grow, request=request, unparsed=unparsed)
            except BaselineError as exc:
                pytest.fail(str(exc), pytrace=False)
            refreshed_skip(f"function-complexity baseline written to {baseline_path.name}")
        if not baseline_path.is_file():
            pytest.fail(
                f"function-complexity baseline {baseline_path.name} does not exist; create it with {refresh_hint(REFRESH_FLAG, 'function_complexity')} (a clean repo commits {{}})"
            )
        try:
            baseline = complexity_ratchet.load_complexity_baseline(baseline_path)
        except BaselineError as exc:
            pytest.fail(str(exc), pytrace=False)
        held = complexity_ratchet.held_by_unparsed(baseline, unparsed)
        problems += complexity_problems(complexities, all_keys, {k: v for k, v in baseline.items() if k not in held}, limit=limit)
        if problems:
            pytest.fail(f"{len(problems)} function-complexity problem(s) ({baseline_path.name}, limit {limit}):\n  " + "\n  ".join(problems))

    return FileCheck([Path(f) for f in files], visit, finish, rel_root=Path(root))


@checked_per_file(_growth_check)
def assert_complexity_does_not_grow(
    files: Iterable[Path],
    root: Path,
    baseline_path: Path,
    *,
    limit: int = 25,
    min_functions: int = 50,
    refresh: Optional[bool] = None,
    request: Any = None,
    grow: Optional[bool] = None,
    allow_unparsed: bool = False,
) -> None:
    """Fail on the rules in the module docstring, on any unparsable file (unless *allow_unparsed*) and on a missing or
    unreadable baseline (a clean repo commits ``{}``). A refresh (*refresh*, ``--refresh-function-complexity-baseline``
    or ``PY_CI_SHARED_REFRESH=function-complexity``) rewrites the baseline and skips; it is refused while a file is
    unparsable, since it would drop that file's entries as a shrink."""
    run_check(
        _growth_check(files, root, baseline_path, limit=limit, min_functions=min_functions, refresh=refresh, request=request, grow=grow, allow_unparsed=allow_unparsed)
    )
