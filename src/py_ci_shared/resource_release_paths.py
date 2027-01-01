"""Shared check: a resource a module OWNS is released on the failure path too.

2026-09-05 glossum agent wave, findings 05-F9 through 05-F12. Forty-four modules built a
SQLAlchemy engine with ``create_async_engine(...)`` and called ``await eng.dispose()`` as
the last statement of the happy path. Any raise in between -- a bad query, a missing
column, a Ctrl+C -- leaked the engine's whole connection pool, and on Windows its asyncpg
sockets, for the life of the process. Not one of the forty-four had the call in a
``finally``. The audit report named four sites; the sweep found the rest, which is the
argument for a gate: these are short analysis scripts that get copied from each other, so
the shape spreads by construction.

WHAT IT DOES NOT REPORT, deliberately
-------------------------------------
A module that creates a resource and never releases it AT ALL is not a finding here. Some
hand the object to a caller that owns its lifecycle, and reporting those would turn a
precise check into a noisy one. What this catches is the shape that says "I own this" --
by calling the release itself -- and then honours that only when nothing goes wrong.

Nor does it try to prove the release is reachable from every branch: a release of the same
receiver (``eng.dispose(...)``, any arguments) inside an ``async with``/``with`` body or a
``finally`` anywhere in the module is accepted. That is deliberately generous. The failure
this exists for is the total absence of one. Constructors are matched however they were
imported (``create_async_engine as cae``), and a file that cannot be parsed fails the gate.

Usage::

    from py_ci_shared.resource_release_paths import assert_released_on_every_path

    def test_engines_are_disposed_in_a_finally():
        assert_released_on_every_path(
            files=sorted(REPO.rglob("*.py")),
            constructors={"create_async_engine"},
            release="dispose",
            repo_root=REPO,
            min_subjects=10,
        )
"""

from __future__ import annotations

import ast
from ._core.node_index import nodes_of
from ._core.source import resolve_cached
from ._core.unparse import unparse_stable
from collections.abc import Iterable, Iterator
from pathlib import Path

from ._core import ImportAliases, ParsedFile, parse_file
from ._core.node_index import walk as _fast_walk
from ._core.perfile import collected_over

__all__ = ["assert_released_on_every_path", "creates_resource", "find_unprotected_releases", "subjects"]


def _callee_names(call: ast.Call, aliases: ImportAliases) -> set[str]:
    """The spelled name of *call*'s callee and the last segment of its import-resolved name
    (``from x import create_async_engine as cae; cae()`` -> ``{"cae", "create_async_engine"}``)."""
    func = call.func
    names = {func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")}
    qualified = aliases.qualified_name(call)
    if qualified:
        names.add(qualified.rsplit(".", 1)[-1])
    return names


def _calls(tree: ast.AST) -> Iterable[str]:
    aliases = ImportAliases.from_tree(tree)
    for node in nodes_of(tree, ast.Call):
        if isinstance(node, ast.Call):
            yield from _callee_names(node, aliases)


def creates_resource(tree: ast.AST, constructors: frozenset[str]) -> bool:
    """True when the module calls one of *constructors*, however it was imported."""
    return any(name in constructors for name in _calls(tree))


def _release_calls(nodes: Iterable[ast.AST], release: str) -> Iterator[ast.Call]:
    """Every ``<receiver>.<release>(...)`` call under *nodes*, whatever its arguments (``dispose(close=False)``)."""
    for top in nodes:
        for node in nodes_of(top, ast.Call):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == release:
                yield node


def _receiver(call: ast.Call) -> str:
    func = call.func
    if not isinstance(func, ast.Attribute):
        raise TypeError(f"release call without a receiver at line {call.lineno}")
    return unparse_stable(func.value)


def _protected_calls(tree: ast.AST, release: str) -> list[ast.Call]:
    """Release calls that sit in a ``finally`` block or a ``with``/``async with`` body."""
    out: list[ast.Call] = []
    for node in _fast_walk(tree):
        finalbody = getattr(node, "finalbody", None)  # ast.Try, and ast.TryStar on 3.11+
        if finalbody:
            out.extend(_release_calls(finalbody, release))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            out.extend(_release_calls(node.body, release))
    return out


def _unprotected_lines(tree: ast.AST, release: str) -> list[int]:
    protected = _protected_calls(tree, release)
    protected_ids = {id(c) for c in protected}
    covered_receivers = {_receiver(c) for c in protected}
    out = {call.lineno for call in _release_calls([tree], release) if id(call) not in protected_ids and _receiver(call) not in covered_receivers}
    return sorted(out)


def find_unprotected_releases(path: Path, release: str) -> list[int]:
    """Line numbers calling ``<receiver>.<release>(...)`` outside any ``finally``/``with``, for receivers that
    have no protected release anywhere in the module. Raises ``SourceError`` for an unreadable/unparsable file:
    an empty answer for it would read as "released on every path"."""
    return _unprotected_lines(parse_file(path), release)


def subjects(files: Iterable[Path], constructors: Iterable[str]) -> list[Path]:
    """The files this check applies to: those that construct one of the resources. Unparsable files are left out
    here; :func:`assert_released_on_every_path` reports them."""
    wanted = frozenset(constructors)
    return collected_over([Path(p) for p in files], lambda f: [f.path] if creates_resource(f.tree, wanted) else [])[0]


def assert_released_on_every_path(
    *,
    files: Iterable[Path],
    constructors: Iterable[str],
    release: str,
    repo_root: Path,
    min_subjects: int = 1,
    ignore: Iterable[Path] = (),
    allow_unparsed: bool = False,
) -> None:
    """Fail when a module releases its own resource only on the success path, or when a file cannot be parsed.

    ``min_subjects`` guards the gate against becoming the thing it checks for: if the file
    selection stops matching, this fails loudly instead of passing over an empty set.
    """
    import pytest

    wanted = frozenset(constructors)
    ignored = {resolve_cached(p) for p in ignore}

    def of_file(parsed: ParsedFile) -> list[tuple[str, list[int]]]:
        return [(parsed.rel, _unprotected_lines(parsed.tree, release))] if creates_resource(parsed.tree, wanted) else []

    applicable, scan = collected_over([Path(p) for p in files if resolve_cached(p) not in ignored], of_file, root=repo_root)

    problems: list[str] = [
        f"{p.rel}:{p.line}: {p.kind}: {p.message} - whether it releases what it constructs was not checked" for p in (() if allow_unparsed else scan.unparsed)
    ]
    if len(applicable) < min_subjects:
        problems.append(
            f"only {len(applicable)} module(s) construct {sorted(wanted)} -- expected at "
            f"least {min_subjects}. The scan lost its subject; a passing result here would mean "
            f"nothing."
        )

    for rel, lines in applicable:
        if lines:
            problems.append(
                f"{rel} calls .{release}() at line(s) {lines} but from no `finally` or `with`: "
                f"a raise before that point leaks the resource for the lifetime of the process (success path only)"
            )

    if problems:
        pytest.fail(f"{len(problems)} module(s) release a resource only on the success path, or could not be checked:\n  " + "\n  ".join(problems))
