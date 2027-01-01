"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any, NamedTuple

from .._core.node_index import walk
from .._core.visit_cache import visit_files
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, _iter_py_files, each_py_file, _line_text, _read_src_lines, _safe_parse

#: A constant that names something by a dotted path: ``app.job``, ``app:create_app``.
_DOTTED = re.compile(r"[\w.]+[.:]\w+")

__all__ = ["scan_dead_public_callables"]

# --- dead wiring: built, measured, documented, never called ---------------------------------------
#
# Confirmed repeatedly in the 2026-07-26 Autopsia audits: a deterministic modality mapper measured at
# 0.775 against a 0.425 majority baseline with zero callers; an ordinal-reasoning module written to
# retire a thresholding rule its own API never stopped using; a routing tier invoked only from tests;
# a whole hierarchy read surface over a 900k-concept vocabulary install that nothing queried.
#
# A plain "is this name mentioned anywhere else" grep is not enough for two reasons. The routing tier
# hid behind an IMPORT of its module, so an import-graph check saw a live edge over a callable nothing
# invoked. And a public function called only by another dead public function is dead too. So this is a
# reachability computation: seed with everything a caller outside the audited tree, a module body, a
# decorator or a `main()` can reach, propagate through call edges, and report the complement.


def _names_mentioned(node: ast.AST) -> set[str]:
    """Every identifier a subtree mentions: `Name` ids, attribute tails, and string constants.

    String constants count because dispatch tables and `getattr(mod, "screen")` reference by name;
    including them trades a few false negatives for far fewer false positives.
    """
    of: "dict[type, list[Any]]" = {ast.Name: [], ast.Attribute: [], ast.ImportFrom: [], ast.Constant: []}
    for child in walk(node):
        if child.__class__ in of:
            of[child.__class__].append(child)
    texts = {child.value for child in of[ast.Constant] if isinstance(child.value, str)}
    out = {child.id for child in of[ast.Name]}
    out.update([child.attr for child in of[ast.Attribute]])
    out.update([alias.name for child in of[ast.ImportFrom] for alias in child.names])
    out |= texts
    out.update(re.split(r"[.:]", text)[-1] for text in texts if _DOTTED.fullmatch(text))  # ``"app:create_app"``, ``"app.job"``
    return out


class _Function(NamedTuple):
    """What reachability needs to know about one top-level function."""

    lineno: int
    decorated: bool
    mentions: frozenset[str]


def _identifiers_mentioned(node: ast.AST) -> frozenset[str]:
    """The mentioned names that can name a function. The other string constants (docstrings, messages) are not worth holding for a whole corpus."""
    return frozenset(name for name in _names_mentioned(node) if name.isidentifier())


def _seed_live(funcs: dict[tuple[Path, str], _Function], referenced: set[str], entry_point_names: frozenset[str]) -> set[tuple[Path, str]]:
    """Functions reachable directly: entry points, decorated, or *referenced* at the module scope of any audited file or in a consumer.

    Module scope in ANY audited file seeds (`__all__`, a dispatch table, a default argument) -- that is a wiring statement, not a call from a
    possibly-dead function."""
    return {(path, name) for (path, name), func in funcs.items() if func.decorated or name in entry_point_names or name in referenced}


def _propagate_live(seed: set[tuple[Path, str]], funcs: dict[tuple[Path, str], _Function]) -> set[tuple[Path, str]]:
    """Close ``seed`` over the names each live function mentions."""
    by_name: dict[str, list[tuple[Path, str]]] = {}
    for key in funcs:
        by_name.setdefault(key[1], []).append(key)

    live: set[tuple[Path, str]] = set()
    stack = list(seed)
    while stack:
        key = stack.pop()
        if key in live:
            continue
        live.add(key)
        for mentioned in funcs[key].mentions:
            stack.extend(target for target in by_name.get(mentioned, ()) if target not in live)
    return live


def scan_dead_public_callables(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
    consumer_roots: tuple[Path, ...] = (),
    entry_point_names: frozenset[str] = frozenset({"main"}),
) -> list[Finding]:
    """Find public top-level callables under ``root`` that nothing outside a test suite can reach.

    ``root`` is the audited production tree. ``consumer_roots`` are additional trees that count as
    call sites but are not themselves audited (demo scripts, a separate ``bench/`` tree, an
    application that imports the library) -- pass them so a callable used only by a demo is not
    reported. Note what is deliberately NOT a consumer root: the test suite. A callable exercised
    only by its own tests is exactly the defect this scanner exists to name.

    Not flagged, because each is genuinely invoked by something this analysis cannot see:
    decorated functions (a FastAPI route, a pytest fixture, a registry decorator), anything named
    in ``entry_point_names``, and anything referenced at module scope (``__all__``, an argparse
    dispatch table, a default argument).

    Severity: P2. The code is not wrong; it is unreachable, which is worse than wrong because it
    accrues maintenance, documentation and measurement while changing nothing.
    """
    funcs: dict[tuple[Path, str], _Function] = {}
    referenced: set[str] = set()
    audited: set[Path] = set()

    def visit(path: Path) -> None:
        audited.add(path)
        tree = _safe_parse(path)
        if tree is None:
            return
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                funcs[(path, node.name)] = _Function(node.lineno, bool(node.decorator_list), _identifiers_mentioned(node))
            else:
                referenced.update(_identifiers_mentioned(node))

    each_py_file(root, exclude_dirs, visit)

    # The names used by CONSUMER files only. Built from every tree, an audited sibling merely naming
    # a callee seeded it live before propagation ran, so "a public function called only by another
    # dead public function is dead too" -- this module's stated purpose -- never held.
    def consume(path: Path) -> None:
        tree = _safe_parse(path)
        if tree is not None:
            referenced.update(_identifiers_mentioned(tree))

    for extra in consumer_roots:
        visit_files([path for path in _iter_py_files(Path(extra), exclude_dirs) if path not in audited], consume, extra)

    seed = _seed_live(funcs, referenced, entry_point_names)
    live = _propagate_live(seed, funcs)

    findings: list[Finding] = []
    for (path, name), func in sorted(funcs.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
        if (path, name) in live or name.startswith("_"):
            continue
        src_lines = _read_src_lines(path)
        findings.append(
            Finding(
                check="dead_public_callable",
                severity="P2",
                file=_rel(path, root),
                line=func.lineno,
                snippet=_line_text(src_lines, func.lineno),
                detail=(
                    f"public callable {name!r} is not reachable from any module body, entry point, decorator or "
                    f"consumer outside the test suite -- it is built, documented and dead. Wire it or delete it."
                ),
            )
        )
    return findings
