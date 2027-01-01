"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs.

Shared-gate counterpart: py_ci_shared.nondiscriminating_shapes names per-shape reasons (wide literal
ranges, envelope and median-error asserts, late skips). The shape lists barely overlap, so both run.
"""

from __future__ import annotations

import ast
from pathlib import Path
from collections.abc import Iterator, Sequence
from typing import Optional

from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from .._core.shared_helpers import ASSIGNMENTS, assigned_names, final_name
from ._base import _rel, Finding, is_line_exempt, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, walk_nodes, child_nodes

__all__ = ["DEFAULT_ASSERTING_CALLS", "DEFAULT_TEST_PREFIX", "scan_nondiscriminating_test_functions"]

# --- test functions that cannot fail -------------------------------------
#
# Twenty-seven findings in the 2026-09-01 mlframe audit, every one a test that passed for a reason unrelated to
# the property it claimed to check, several provably incapable of failing at all:
#
# * A negative contract ("bf16 must NOT be auto-set on CPU") whose whole body was a `fit()` call, closing with
#   "if we got here without crashing, the plumbing worked" -- false, because the library under test ACCEPTS the
#   wrong value with a warning rather than an error.
# * A Hypothesis property test wrapping all four of its assertions in `except AssertionError: pass`, so across
#   50 generated examples none could fail the suite.
# * Five prediction-sanity tests guarded by `hasattr` + not-None + non-empty, so a suite that stopped producing
#   predictions -- the regression they are the last line of defence against -- passed all five by satisfying
#   none of the guards.
# * A documented expectation written as an `if` with a `pass` body, directly beneath the comment saying the
#   state it permits would be wrong.
# * An imperative `pytest.xfail(...)` discarding the measurement just taken -- one of which was concealing a
#   gap that had already CLOSED.
#
# Complementary to `vacuous_assertion`, which judges the assertion EXPRESSION (a full-domain `or`). This one
# judges STRUCTURE: whether any assertion is reachable and unconditional at all.

DEFAULT_TEST_PREFIX = "test_"
_FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)

# Calls that carry a real check even though they are not `assert` statements.
DEFAULT_ASSERTING_CALLS: frozenset[str] = frozenset(
    {"raises", "warns", "approx", "fail", "assert_array_equal", "assert_allclose", "assert_frame_equal", "assert_series_equal"}
)

_REASON_HELP = {
    "no-assert": "the body runs code and checks nothing; 'it did not crash' is not the contract, and a library that accepts a wrong value with a warning makes that reasoning false outright",
    "swallows-assertionerror": "`except AssertionError: pass` (or a broad except with no re-raise) means no assertion inside can ever fail the suite",
    "all-asserts-conditional": "every assertion sits behind an `if`, so the STRONGER failure -- the object not being produced at all -- skips the check instead of failing it; assert the precondition too",
    "pass-body-if": "a documented expectation written as a no-op; if the comment says a state is wrong, assert that it does not occur",
    "imperative-xfail": "`pytest.xfail(...)` discards the measurement just taken; measure first and xfail only when the gap is confirmed still open, so a gap that CLOSES is reported rather than concealed",
}


def _own_nodes(func: ast.AST) -> Iterator[ast.AST]:
    """Walk ``func``'s BODY without descending into nested function definitions -- a helper's assertions are its own.

    Only the body: ``ast.iter_child_nodes`` would also yield ``decorator_list``, which turns the
    declarative ``@pytest.mark.xfail`` this scanner RECOMMENDS into an imperative-xfail finding.
    """
    stack: list[ast.AST] = list(func.body) if isinstance(func, _FUNC_NODES) else list(child_nodes(func))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, _FUNC_NODES):
            stack.extend(child_nodes(node))


_JUDGED = (ast.Assert, ast.Call, ast.ExceptHandler, ast.If)


def _judged_nodes(func: ast.AST) -> "list[ast.AST]":
    """The nodes of :func:`_own_nodes` that a check asks about."""
    if not isinstance(func, _FUNC_NODES) or len(nodes_of(func, *_FUNC_NODES)) > 1:
        return [node for node in _own_nodes(func) if isinstance(node, _JUDGED)]
    header = {id(node) for part in (*func.decorator_list, func.args, *([func.returns] if func.returns else [])) for node in nodes_of(part, ast.Call)}
    return [node for node in nodes_of(func, *_JUDGED) if id(node) not in header]


def _has_any_check(func: ast.AST, asserting_calls: frozenset[str], aliases: ImportAliases, nodes: "Optional[Sequence[ast.AST]]" = None) -> bool:
    """True when the function contains an assert statement or a call that performs a check."""
    nodes = list(_own_nodes(func)) if nodes is None else nodes
    if any(isinstance(node, ast.Assert) for node in nodes):
        return True  # asked first: working out what a call is named costs far more
    for node in nodes:
        if isinstance(node, ast.Call):
            # lstrip("_") so a PRIVATE assertion helper counts. Test suites name their shared
            # checkers _assert_traceback_preserved / _assert_np_state_equal as often as they
            # name them assert_..., and matching only the public spelling flagged a whole file of
            # single-line tests that delegate to one such helper -- the exact refactor this scanner
            # should encourage, reported as the defect it is the cure for.
            if any(name in asserting_calls or name.lstrip("_").startswith("assert") for name in (*aliases.called_names(node), final_name(node.func) or "")):
                return True
    return False


def _checking_functions(tree: ast.Module, asserting_calls: frozenset[str], aliases: ImportAliases) -> set[str]:
    """The functions of the module that perform a check: by themselves, through the per-file form of one (``assert_no_x.per_file(...)``), or by calling
    another such function."""
    calls: "dict[str, set[str]]" = {}
    checking: "set[str]" = set()
    for function in tree.body:
        if not isinstance(function, _FUNC_NODES):
            continue
        nodes = _judged_nodes(function)
        per_file = [node.func.value for node in nodes if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "per_file"]
        if _has_any_check(function, asserting_calls, aliases, nodes) or any(_is_check_name(final_name(gate), asserting_calls) for gate in per_file):
            checking.add(function.name)
        calls[function.name] = {node.func.id for node in nodes if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    while True:
        more = {name for name, called in calls.items() if name not in checking and called & checking}
        if not more:
            return checking
        checking |= more


def _is_check_name(name: "Optional[str]", asserting_calls: frozenset[str]) -> bool:
    return name is not None and (name in asserting_calls or name.lstrip("_").startswith("assert"))


def _registered_checks(tree: ast.Module, asserting_calls: frozenset[str], aliases: ImportAliases) -> frozenset[str]:
    """Module-level names bound to a call that is GIVEN a check: ``_gate = shared_pass.add(assert_no_x, root)``.

    Calling such a handle runs the check and raises what it raised. The callable counts by its name, or as a function of this module that performs a check."""
    bound = [(name, value) for node in tree.body if isinstance(node, ASSIGNMENTS) for name, value in assigned_names(node) if isinstance(value, ast.Call)]
    if not bound:
        return frozenset()
    checking = _checking_functions(tree, asserting_calls, aliases)
    names: "set[str]" = set()
    for name, call in bound:
        given = [final_name(argument) for argument in [*call.args, *(k.value for k in call.keywords)]]
        if any(one in checking or _is_check_name(one, asserting_calls) for one in given):
            names.add(name)
    return frozenset(names)


def _swallows_assertion_error(func: ast.AST, aliases: ImportAliases, nodes: "Optional[Sequence[ast.AST]]" = None) -> bool:
    """True when a handler catches AssertionError (directly or via Exception/bare) and does not re-raise."""
    for node in _own_nodes(func) if nodes is None else nodes:
        if not isinstance(node, ast.ExceptHandler):
            continue
        caught = {"BaseException"} if node.type is None else {n.id for n in nodes_of(node.type, ast.Name) if isinstance(n, ast.Name)}
        if not (caught & {"AssertionError", "Exception", "BaseException"}):
            continue
        if any(isinstance(inner, ast.Raise) for inner in walk_nodes(node)):
            continue
        # A handler containing its own assertion is CHECKING the failure, not swallowing it.
        if any(isinstance(inner, ast.Assert) for inner in walk_nodes(node)):
            continue
        # `pytest.fail(...)` / `self.fail(...)` fails HARDER than the assertion it replaces.
        if any(isinstance(inner, ast.Call) and aliases.is_called(inner, "fail") for inner in walk_nodes(node)):
            continue
        return True
    return False


def _every_assert_is_conditional(func: ast.AST, nodes: "Optional[Sequence[ast.AST]]" = None) -> bool:
    """True when the function has assertions and every one of them is nested inside an `if`."""
    nodes = list(_own_nodes(func)) if nodes is None else nodes
    asserts = [n for n in nodes if isinstance(n, ast.Assert)]
    if not asserts:
        return False
    conditional: set[int] = set()
    for node in nodes:
        if isinstance(node, ast.If):
            conditional.update(id(inner) for inner in nodes_of(node, ast.Assert))
    return all(id(a) in conditional for a in asserts)


def _has_pass_only_if(func: ast.AST, nodes: "Optional[Sequence[ast.AST]]" = None) -> bool:
    """True when an `if` body is exactly `pass` -- a documented expectation written as a no-op."""
    return any(
        isinstance(node, ast.If) and len(node.body) == 1 and isinstance(node.body[0], ast.Pass) for node in (_own_nodes(func) if nodes is None else nodes)
    )


def _has_imperative_xfail(func: ast.AST, aliases: ImportAliases, nodes: "Optional[Sequence[ast.AST]]" = None) -> bool:
    """True when the body calls ``pytest.xfail(...)``, which discards whatever was measured."""
    called = [aliases.qualified_name(node) or "" for node in (_own_nodes(func) if nodes is None else nodes) if isinstance(node, ast.Call)]
    # The receiver must be `pytest` itself: `pytest.mark.xfail` is the declarative marker.
    return any(name.endswith(".xfail") and name.count(".") == 1 for name in called)


def _reasons(func: ast.AST, asserting_calls: frozenset[str], aliases: ImportAliases, xfails: bool) -> list[str]:
    """Every nondiscriminating shape this function exhibits, as short slugs. *xfails*: whether the file has the word ``xfail`` at all."""
    out: list[str] = []
    # Walked once; each of the five checks below reads the same nodes, and only of these kinds.
    nodes = _judged_nodes(func)
    if not _has_any_check(func, asserting_calls, aliases, nodes):
        out.append("no-assert")
    if _swallows_assertion_error(func, aliases, nodes):
        out.append("swallows-assertionerror")
    if _every_assert_is_conditional(func, nodes):
        out.append("all-asserts-conditional")
    if _has_pass_only_if(func, nodes):
        out.append("pass-body-if")
    if xfails and _has_imperative_xfail(func, aliases, nodes):
        out.append("imperative-xfail")
    return out


def scan_nondiscriminating_test_functions(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
    *,
    test_prefix: str = DEFAULT_TEST_PREFIX,
    asserting_calls: frozenset[str] = DEFAULT_ASSERTING_CALLS,
) -> list[Finding]:
    """Flag a test function that cannot fail for the reason it claims to check.

    Considers only files named ``<test_prefix>*.py`` and functions named ``<test_prefix>*``, so fixtures,
    helpers and conftest scaffolding are out of scope by construction. Reports every shape a function exhibits,
    not just the first.

    Severity: P1. Such a test is worse than absent -- it reads as coverage of the property it names while
    passing unconditionally.
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        # Both conventions: `test_x.py` and `x_test.py` (the sibling scanners accept both).
        if not (py.name.startswith(test_prefix) or py.name.endswith("_" + test_prefix.rstrip("_") + ".py")):
            return
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        checks = asserting_calls | _registered_checks(tree, asserting_calls, aliases)
        xfails = any("xfail" in line for line in src_lines)
        for func in nodes_of(tree, *_FUNC_NODES):
            if not func.name.startswith(test_prefix):
                continue
            reasons = _reasons(func, checks, aliases, xfails)
            if not reasons or is_line_exempt(src_lines, func.lineno, "nondiscriminating_test"):
                continue
            findings.append(
                Finding(
                    check="nondiscriminating_test",
                    severity="P1",
                    file=rel,
                    line=func.lineno,
                    snippet=_line_text(src_lines, func.lineno),
                    detail=f"`{func.name}` cannot fail for the reason it claims to check -- " + "; ".join(f"{r}: {_REASON_HELP[r]}" for r in reasons),
                )
            )

    each_py_file(root, exclude_dirs, visit)
    return findings
