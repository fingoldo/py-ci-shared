"""Shared ratchet: no NEW function over the cyclomatic-complexity limit, and the ones already over it may not grow.

Ruff's ``C901`` (mccabe) reports every function over ``max-complexity``, but a repo with a backlog can only ignore the
rule wholesale, and then nothing stops the next function from joining it. This gate turns the rule into a ratchet
against a committed baseline ``{"path::Qual.name": complexity}``:

* a function over *limit* that is not in the baseline fails: split the new branch into a helper;
* a baselined function more complex than its recorded value fails;
* a baselined function that got simpler, or fell to *limit* or under, fails until the baseline is refreshed (a
  refresh lowers or drops the entry), so the gain is locked in rather than available to be spent again;
* a baselined function that no longer exists fails the same way.

Complexity is ruff's mccabe number, computed here from the AST so the gate needs no ruff at run time: 1, plus one for
each ``if``/``elif``, ``for``, ``while``, ``except`` handler, ``try ... else``, ``match`` case (an irrefutable last
case excepted) and nested ``def``, recursing into ``with``, class and nested bodies; boolean operators and
comprehensions add nothing, as in ruff. Nested functions are measured on their own under a ``<locals>`` qualname too.
Two definitions under one qualname (a property getter and setter, overload stubs) report the HIGHER value.

A refresh (*refresh*, ``--refresh-complexity-baseline`` or ``PY_CI_SHARED_REFRESH=complexity``) is shrink-only unless
growth is opted into (*grow*, ``--py-ci-refresh-grow``, ``PY_CI_SHARED_REFRESH_ALLOW_GROW=1``).

A file the parser cannot read fails the gate, and a refresh is refused while one exists. With *allow_unparsed* such a
file is tolerated instead: its baseline entries are neither judged nor dropped, so a refresh keeps them. A baseline that
is not valid JSON fails with "unreadable; fix or delete it" rather than a raw ``JSONDecodeError``.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional

from ._core.outcome import refresh_hint, refreshed_skip
from ._core import BaselineError, ParsedFile, ScanResult, atomic_write_text, dump_json, refresh_requested, write_ratchet
from ._core.scopes import iter_scopes
from ._core.perfile import FileCheck, checked_per_file, collected_over, run_check

__all__ = [
    "DEFAULT_LIMIT",
    "REFRESH_FLAG",
    "assert_complexity_does_not_grow",
    "complexities_by_line",
    "complexity_problems",
    "function_complexities",
    "function_complexity",
    "held_by_unparsed",
    "load_complexity_baseline",
    "load_complexity_notes",
    "write_complexity_baseline",
]

REFRESH_FLAG = "--refresh-complexity-baseline"
DEFAULT_LIMIT = 10  # ruff's default max-complexity

_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _irrefutable(pattern: ast.AST) -> bool:
    if isinstance(pattern, ast.MatchAs):
        return pattern.pattern is None
    if isinstance(pattern, ast.MatchOr):
        return any(_irrefutable(p) for p in pattern.patterns)
    return False


_TRIES: tuple[type[ast.stmt], ...] = (ast.Try, getattr(ast, "TryStar", ast.Try))


def _try_complexity(stmt: Any) -> int:
    """``try`` (or ``try*``): its bodies, one per handler, one for an ``else``."""
    total: int = _body_complexity(stmt.body) + _body_complexity(stmt.orelse) + _body_complexity(stmt.finalbody)
    total += 1 if stmt.orelse else 0
    return total + sum(1 + _body_complexity(h.body) for h in stmt.handlers)


#: The statements that hold no others: they add nothing, and nearly all statements are such.
_SIMPLE = frozenset(kind for kind in ast.stmt.__subclasses__() if not {"body", "cases"}.intersection(kind._fields))


def _body_complexity(stmts: Iterable[ast.stmt]) -> int:
    total = 0
    for stmt in stmts:
        if stmt.__class__ in _SIMPLE:
            continue
        if isinstance(stmt, ast.If):
            total += 1 + _body_complexity(stmt.body) + _body_complexity(stmt.orelse)
        elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            total += 1 + _body_complexity(stmt.body) + _body_complexity(stmt.orelse)
        elif isinstance(stmt, (ast.With, ast.AsyncWith, ast.ClassDef)):
            total += _body_complexity(stmt.body)
        elif isinstance(stmt, _FUNCS):
            total += 1 + _body_complexity(stmt.body)
        elif isinstance(stmt, getattr(ast, "Match", ())):
            cases = stmt.cases  # type: ignore[attr-defined]
            total += sum(1 + _body_complexity(case.body) for case in cases)
            if cases and cases[-1].guard is None and _irrefutable(cases[-1].pattern):
                total -= 1
        elif isinstance(stmt, _TRIES):
            total += _try_complexity(stmt)
    return total


def function_complexity(node: ast.AST) -> int:
    """Ruff's C901 number for one ``def``."""
    return 1 + _body_complexity(getattr(node, "body", []))


def _qualified_scopes(tree: ast.Module) -> list[tuple[str, ast.stmt]]:
    """``(qualified name, def or class)`` for every function and class scope, in source order, from the shared scope index.

    A class body is ``Cls.``, a function body ``name.<locals>.``; the index yields parents before children, and sorting by
    position restores the source order the walk this replaces visited them in (it matters where two defs share a line)."""
    qual_of: dict[int, str] = {}
    out: list[tuple[str, ast.stmt]] = []
    for scope in iter_scopes(tree):
        if scope.node is None:
            continue
        parent = scope.parent
        if parent is None or parent.node is None:
            prefix = ""
        elif isinstance(parent.node, ast.ClassDef):
            prefix = f"{qual_of[id(parent)]}."
        else:
            prefix = f"{qual_of[id(parent)]}.<locals>."
        qual_of[id(scope)] = f"{prefix}{scope.node.name}"
        out.append((qual_of[id(scope)], scope.node))
    return sorted(out, key=lambda item: (item[1].lineno, item[1].col_offset))


def _measure_tree(tree: ast.Module, rel: str, out: dict[str, int], lines: dict[tuple[str, int], int]) -> None:
    for qual, node in _qualified_scopes(tree):
        if not isinstance(node, _FUNCS):
            continue
        key = f"{rel}::{qual}"
        value = function_complexity(node)
        out[key] = max(out.get(key, 0), value)
        lines[(rel, node.lineno)] = value


def _file_complexities(parsed: ParsedFile) -> "list[dict[str, int]]":
    out: dict[str, int] = {}
    _measure_tree(parsed.tree, parsed.rel, out, {})
    return [out]


def _file_lines(parsed: ParsedFile) -> "list[dict[tuple[str, int], int]]":
    lines: dict[tuple[str, int], int] = {}
    _measure_tree(parsed.tree, parsed.rel, {}, lines)
    return [lines]


def function_complexities(files: Iterable[Path], root: Path) -> dict[str, int]:
    """``{"path::Qual.name": complexity}`` for every function. Unparsable files are not measured here;
    :func:`assert_complexity_does_not_grow` fails on them."""
    return {key: value for own in collected_over(files, _file_complexities, root=root)[0] for key, value in own.items()}


def complexities_by_line(files: Iterable[Path], root: Path) -> dict[tuple[str, int], int]:
    """``{(path, def line): complexity}``, the shape ruff reports in, for comparing the two."""
    return {key: value for own in collected_over(files, _file_lines, root=root)[0] for key, value in own.items()}


def complexity_problems(values: dict[str, int], baseline: dict[str, int], *, limit: int = DEFAULT_LIMIT, fail_on_shrink: bool = True) -> list[str]:
    """One line per way *values* break the ratchet against *baseline*; shrink lines only when *fail_on_shrink*."""
    problems: list[str] = []
    for key, n in sorted(values.items()):
        if key in baseline:
            if n > baseline[key]:
                problems.append(f"{key}: complexity {n}, over its recorded {baseline[key]} -- put the new branch in a helper")
            elif fail_on_shrink and n < baseline[key] and n <= limit:
                problems.append(
                    f"{key}: complexity {n}, now within the limit of {limit} -- remove the entry, or run {refresh_hint(REFRESH_FLAG, 'complexity_ratchet')} to drop it"
                )
            elif fail_on_shrink and n < baseline[key]:
                problems.append(f"{key}: complexity {n}, under its recorded {baseline[key]} -- refresh the baseline to lock the gain in")
        elif n > limit:
            problems.append(f"{key}: complexity {n}, over the limit of {limit} -- split it into helpers before it joins the backlog")
    if fail_on_shrink:
        problems += [
            f"{key}: in the baseline but gone -- remove the entry, or run {refresh_hint(REFRESH_FLAG, 'complexity_ratchet')} to drop it"
            for key in sorted(set(baseline) - set(values))
        ]
    return problems


def _read_complexity_baseline(path: Path) -> dict[str, Any]:
    """The raw JSON object at *path*, validated: each value is a ceiling integer or a ``{"count", "note"}`` record."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise BaselineError(f"complexity baseline {path} is unreadable ({type(exc).__name__}: {exc}); fix or delete it") from exc
    shape_ok = isinstance(data, dict) and all(isinstance(k, str) for k in data)
    if shape_ok:
        for value in data.values():
            if type(value) is int:
                continue
            if isinstance(value, dict) and type(value.get("count")) is int and isinstance(value.get("note"), str):
                continue
            shape_ok = False
            break
    if not shape_ok:
        raise BaselineError(
            f'complexity baseline {path} is not a {{"path::Qual.name": ceiling}} object, nor one whose values are '
            '{"count": ceiling, "note": reason}; fix or delete it'
        )
    return dict(data)


def load_complexity_baseline(path: Path) -> dict[str, int]:
    """The ``{"path::Qual.name": ceiling}`` baseline at *path*, in either form (a bare ceiling, or a ``{"count", "note"}``
    record whose note is the reason); :class:`BaselineError` when it cannot be read or is not one of those shapes."""
    return {k: (v if type(v) is int else v["count"]) for k, v in _read_complexity_baseline(path).items()}


def load_complexity_notes(path: Path) -> dict[str, str]:
    """The reasons recorded next to baseline entries in the ``{"count", "note"}`` form; bare ceilings have none."""
    return {k: v["note"] for k, v in _read_complexity_baseline(path).items() if isinstance(v, dict)}


def held_by_unparsed(baseline: dict[str, int], unparsed: Iterable[str]) -> dict[str, int]:
    """The entries of *baseline* in a file of *unparsed* (relative paths): nothing measured them, so nothing may judge or drop them."""
    rels = set(unparsed)
    return {k: v for k, v in baseline.items() if k.partition("::")[0] in rels}


def write_complexity_baseline(
    path: Path,
    values: dict[str, int],
    *,
    limit: int = DEFAULT_LIMIT,
    grow: Optional[bool] = None,
    request: Any = None,
    unparsed: Iterable[str] = (),
) -> None:
    """Record every function over *limit* with its complexity; shrink-only unless growth is allowed (then a new or
    raised entry raises ``BaselineGrowthError`` after the removals are written). Entries in an *unparsed* file are
    kept as they are. Raises :class:`BaselineError` when the existing baseline is unreadable."""
    over = {k: v for k, v in sorted(values.items()) if v > limit}
    previous = load_complexity_baseline(path) if Path(path).is_file() else None
    notes = load_complexity_notes(path) if Path(path).is_file() else {}
    if previous is not None:
        over.update(held_by_unparsed(previous, unparsed))
    write_ratchet(path, dict(sorted(over.items())), gate="complexity", previous=previous, render=dump_json, grow=grow, request=request)
    if notes and Path(path).is_file():
        # The ratchet writes bare ceilings; put back the reason of every entry that is still in the baseline.
        written = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        merged = {k: ({"count": v, "note": notes[k]} if k in notes and type(v) is int else v) for k, v in written.items()}
        atomic_write_text(path, dump_json(merged))


def _growth_check(
    files: Iterable[Path],
    root: Path,
    baseline_path: Path,
    *,
    limit: int = DEFAULT_LIMIT,
    min_functions: int = 50,
    fail_on_shrink: bool = True,
    refresh: Optional[bool] = None,
    request: Any = None,
    grow: Optional[bool] = None,
    allow_unparsed: bool = False,
) -> FileCheck:
    """:func:`assert_complexity_does_not_grow` as a per-file check."""
    values: dict[str, int] = {}

    def visit(parsed: ParsedFile) -> None:
        values.update(*_file_complexities(parsed))

    def finish(scan: ScanResult) -> None:
        import pytest

        if len(values) < min_functions:
            pytest.fail(f"only {len(values)} function(s) measured; expected at least {min_functions} -- the file walk broke and this would check nothing")
        unparsed = [u.rel for u in scan.unparsed]
        problems: list[str] = [] if allow_unparsed else [f"{u.rel}:{u.line}: {u.kind}, so its functions were not measured: {u.message}" for u in scan.unparsed]
        if refresh if refresh is not None else refresh_requested(REFRESH_FLAG, request):
            if problems:
                pytest.fail("cannot refresh the complexity baseline while files are unparsable:\n  " + "\n  ".join(problems))
            try:
                write_complexity_baseline(baseline_path, values, limit=limit, grow=grow, request=request, unparsed=unparsed)
            except BaselineError as exc:
                pytest.fail(str(exc), pytrace=False)
            refreshed_skip(f"complexity baseline written to {baseline_path.name}")
        if not Path(baseline_path).is_file():
            pytest.fail(
                f"complexity baseline {baseline_path.name} does not exist; create it with {refresh_hint(REFRESH_FLAG, 'complexity_ratchet')} (a clean repo commits {{}})"
            )
        try:
            baseline = load_complexity_baseline(baseline_path)
        except BaselineError as exc:
            pytest.fail(str(exc), pytrace=False)
        held = held_by_unparsed(baseline, unparsed)
        problems += complexity_problems(values, {k: v for k, v in baseline.items() if k not in held}, limit=limit, fail_on_shrink=fail_on_shrink)
        if problems:
            pytest.fail(f"{len(problems)} complexity problem(s) ({Path(baseline_path).name}, limit {limit}):\n  " + "\n  ".join(problems))

    return FileCheck([Path(f) for f in files], visit, finish, rel_root=Path(root))


@checked_per_file(_growth_check)
def assert_complexity_does_not_grow(
    files: Iterable[Path],
    root: Path,
    baseline_path: Path,
    *,
    limit: int = DEFAULT_LIMIT,
    min_functions: int = 50,
    fail_on_shrink: bool = True,
    refresh: Optional[bool] = None,
    request: Any = None,
    grow: Optional[bool] = None,
    allow_unparsed: bool = False,
) -> None:
    """Fail on the rules in the module docstring, on any unparsable file (unless *allow_unparsed*), on fewer than
    *min_functions* measured, and on a missing or unreadable baseline (a clean repo commits ``{}``). A refresh rewrites
    the baseline and skips."""
    run_check(
        _growth_check(files, root, baseline_path, limit=limit, min_functions=min_functions, fail_on_shrink=fail_on_shrink, refresh=refresh, request=request, grow=grow, allow_unparsed=allow_unparsed)
    )
