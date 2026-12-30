"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs.

Shared-gate counterpart: py_ci_shared.vacuous_loop_assertions ratchets floorless assert-only loops by
function and ordinal. The two disagree on what counts as a floor, so neither replaces the other.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional

from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from .._core.shared_helpers import name_bindings
from ._base import _rel, _DEFAULT_EXCLUDE_DIRS, Finding, each_py_file, _line_text, _read_src_lines, _safe_parse, walk_nodes

__all__ = ["scan_vacuous_loop_assertion"]

# --- a test whose every assertion is inside a loop that may not run ----------------------------
#
# `for row in rows: assert row.uid` proves nothing when `rows` is empty, and the test passes. It is
# the most comfortable way for a test to stop testing: the query changes, the fixture stops
# matching, the collection comes back empty, and the suite stays green while the assertion inside
# has not executed once in months.
#
# The fix is one line -- `assert rows` before the loop -- which is also exactly what makes this
# statically decidable: a test that says how many it expects cannot silently drop to zero.
#
# Reported only when the test has NOTHING else holding it up:
#
# * every assertion in the function is inside a `for`. That one condition covers the fix as well:
#   `assert rows` before the loop IS an assertion outside it, so a test that pins the count is
#   already silent. An earlier draft had a separate "does anything guard the collection" check;
#   it could never fire, because anything it would have matched the outside-assertion rule had
#   already let through.
# * the iterated collection is not a literal (`for x in [1, 2, 3]` cannot be empty), and not a
#   `parametrize` argument, which pytest has already counted.
# * no `pytest.raises`, `assert_called`, mock assertion or `pytest.fail` outside the loop -- any of
#   those is an assertion the loop does not own.

_ASSERT_CALLS = ("assert_called", "assert_not_called", "assert_has_calls", "assert_any_call", "assert_awaited", "fail", "raises")


def _assertion_nodes(func: ast.AST, aliases: ImportAliases) -> list[ast.AST]:
    """Every statement that asserts something: a bare `assert`, a mock check, `pytest.raises`."""
    found: list[ast.AST] = []
    for node in nodes_of(func, ast.Assert, ast.Call, ast.With, ast.AsyncWith):
        if isinstance(node, ast.Assert):
            found.append(node)
        elif isinstance(node, ast.Call):
            if any(name.startswith(_ASSERT_CALLS) for name in aliases.called_names(node)):
                found.append(node)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                call = item.context_expr
                if isinstance(call, ast.Call) and aliases.is_called(call, {"raises", "warns"}):
                    found.append(node)
    return found


def _nonempty_literal_names(scopes: list[ast.AST]) -> set[str]:
    """Names bound to a non-empty literal collection in any of these scopes.

    This is what separates a collection that could come back empty from one that cannot. Without
    it the rule reported 478 loops across four codebases, dominated by iteration over module-level
    registries and constants -- `_PROVIDER_MODULES.items()`, `_CC_REGISTRY.items()`,
    `_KNOWN_STUB_ONLY_FILES` -- none of which can be empty and none of which is a defect.
    """
    return {name for scope in scopes for name, value in name_bindings(scope) if _is_nonempty_literal(value)}


def _is_nonempty_literal(node: ast.expr) -> bool:
    """Whether this expression is a collection literal with something in it."""
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return bool(node.elts)
    if isinstance(node, ast.Dict):
        return bool(node.keys)
    return False


#: What has to be a non-empty literal somewhere in the tree for an iterable to be non-empty: one of the names of EVERY tuple. ``()``: nothing, it is non-empty as it stands.
_Proof = tuple[tuple[str, ...], ...]
#: A loop that may be vacuous: what would clear it, and its finding.
_Candidate = tuple[Optional[_Proof], Finding]


def _nonempty_if(node: ast.expr, known: set[str], aliases: ImportAliases) -> Optional[_Proof]:
    """What makes this iterable provably non-empty by construction (see ``_Proof``), given the names *known* to be non-empty; None when nothing does."""
    if _is_nonempty_literal(node):
        return ()
    if isinstance(node, (ast.Name, ast.Attribute)):
        return () if aliases.is_called(node, known) else (aliases.called_names(node),)
    if isinstance(node, ast.Call):
        func = node.func
        # `REGISTRY.items()` is as non-empty as `REGISTRY`.
        if isinstance(func, ast.Attribute) and func.attr in {"items", "keys", "values"}:
            return _nonempty_if(func.value, known, aliases)
        #  in full, not just .  is an INDEX loop:
        # what could be empty is the frame, decided by a fixture this cannot see, and it supplied
        # the bulk of the remaining hits in one codebase. The shape this rule is for is iterating
        # a RESULT SET, where emptiness is the thing the reader can act on.
        if isinstance(func, ast.Name) and func.id == "range":
            return ()
        if isinstance(func, ast.Name) and func.id in {"enumerate", "sorted", "list", "tuple", "set", "reversed"} and node.args:
            return _nonempty_if(node.args[0], known, aliases)
        if isinstance(func, ast.Name) and func.id == "zip" and node.args:
            parts = [_nonempty_if(arg, known, aliases) for arg in node.args]
            return None if None in parts else tuple(names for part in parts if part is not None for names in part)
    return None


def _vacuous_loop_candidates(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    aliases: ImportAliases,
    rel: str,
    src_lines: list[str],
) -> "list[_Candidate]":
    """The loops of a test whose every assertion sits in a loop, each with its P2 finding and with what would show that its collection cannot be empty."""
    if not nodes_of(func, ast.For, ast.AsyncFor):
        return []
    assertions = _assertion_nodes(func, aliases)
    if not assertions:
        return []
    loops = [node for node in nodes_of(func, ast.For, ast.AsyncFor) if isinstance(node, (ast.For, ast.AsyncFor))]

    inside: set[int] = set()
    for loop in loops:
        inside |= {id(sub) for sub in walk_nodes(loop)} - {id(loop)}
    if any(id(node) not in inside for node in assertions):
        return []

    known = _nonempty_literal_names([func])
    candidates: "list[_Candidate]" = []
    for loop in loops:
        owned = [node for node in assertions if id(node) in {id(sub) for sub in walk_nodes(loop)}]
        proof = _nonempty_if(loop.iter, known, aliases)
        if not owned or proof == ():
            continue
        # Only a collection PRODUCED here: a call, or a comprehension. Iterating a name
        # handed in by a fixture or imported from a registry is where every one of this
        # rule's 344 remaining hits lived, and its emptiness is decided somewhere this
        # cannot see. A query result can be empty in a way the reader can act on.
        if not isinstance(loop.iter, (ast.Call, ast.ListComp, ast.GeneratorExp, ast.SetComp, ast.DictComp)):
            continue
        finding = Finding(
            check="vacuous_loop_assertion",
            severity="P2",
            file=rel,
            line=loop.lineno,
            snippet=_line_text(src_lines, loop.lineno),
            detail=(
                f"every assertion in `{func.name}` is inside this loop, and nothing "
                "establishes that it iterates at all. If the collection comes back "
                "empty the test passes having asserted nothing, and it will keep "
                "passing. One line before the loop -- `assert <collection>`, or a "
                "count -- is the whole fix."
            ),
        )
        candidates.append((proof, finding))
    return candidates


def scan_vacuous_loop_assertion(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a test whose every assertion sits inside a loop that may iterate zero times.

    `for row in rows: assert row.uid` proves nothing when `rows` is empty, and the test passes. It
    is the most comfortable way for a test to stop testing: the query changes, the fixture stops
    matching, the collection comes back empty, and the suite stays green while the assertion has
    not run in months.

    Silent when anything asserts the collection is non-empty first, when the iterable is a literal
    that cannot be empty, and when any assertion sits outside the loop.
    """
    # PACKAGE-WIDE, because a test iterates registries it imports: `_ALIASES.items()`,
    # `_PROVIDER_MODULES.items()`, `_CC_REGISTRY.items()`, `EXPECTED_ABSENT.items()`. Resolved only
    # within the test file, those read as collections that might be empty, and they were the bulk
    # of this rule's remaining 176 hits across four codebases.
    everywhere: set[str] = set()
    per_test: "list[list[_Candidate]]" = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        everywhere.update(_nonempty_literal_names([tree]))
        # No filename filter: `_is_test` already requires a `test_`-prefixed function, and adding a
        # path check on top of it was dead code that read like protection.
        # Inlined rather than a helper returning bool: mypy needs the isinstance here to
        # narrow `func`, and a TypeGuard import only for that was dead weight vulture
        # was right to flag.
        test_funcs = [func for func in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef) if func.name.startswith("test_")]
        if not test_funcs:
            return  # only a test function can carry a finding
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        per_test.extend(_vacuous_loop_candidates(func, aliases, rel, src_lines) for func in test_funcs)

    each_py_file(root, exclude_dirs, visit)

    findings: list[Finding] = []
    for candidates in per_test:
        findings.extend([finding for proof, finding in candidates if proof is None or not all(everywhere.intersection(names) for names in proof)][:1])
    return findings
