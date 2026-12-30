"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from .._core.ast_try import TRY_NODES
from pathlib import Path

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of
from .._core.shared_helpers import argument, constant_of
from ._base import _rel, Finding, is_test_file, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, walk_nodes
from .._core.vocabulary import BROAD_EXCEPTIONS

__all__ = ["scan_raising_stub_swallowed"]

# --- a test stub that raises, into production code that swallows -----------------------------
#
# A test expresses "this must never be called" by raising inside the patched callable. The code
# under test wraps that call in `except Exception` and converts the raise into a benign path, so
# the assertion is swallowed and the test passes whatever happens.
#
# Confirmed instance (upwork scrapers, `test_locate_uses_cache_when_not_stale`): the stub raised
# unconditionally, `_part_has_upwork` caught every exception and returned None ("uncertain"), which
# routed the part into the hit list anyway -- so `hits == cached` held by coincidence, and the
# cache was being re-probed on every run for as long as the test was green.
#
# What makes this worth a mechanical check is that the test LOOKS strict. "Raise if this is
# called" is the strongest way to say "must not be called", and it is exactly the form that a
# broad handler downgrades to nothing.

_BROAD = set(BROAD_EXCEPTIONS)

# Patch spellings that install a replacement callable, as the CALLEE's last attribute:
# `patch(...)`, `monkeypatch.setattr(...)`, `patch.object(...)`.
_PATCH_FUNCS = {"patch", "setattr", "object"}


def _raises_unconditionally(node: ast.AST) -> bool:
    """Does this function/lambda body do nothing but raise?

    Deliberately strict. A stub that raises only under a condition is expressing "raise in THIS
    case", which is a different and usually legitimate thing -- the degradation-path tests that
    set `side_effect = psycopg2.InterfaceError` precisely so the production handler catches it.
    """
    if isinstance(node, ast.Lambda):
        return False  # a lambda cannot contain a bare `raise` statement
    body = getattr(node, "body", None)
    if not isinstance(body, list) or not body:
        return False
    statements = [s for s in body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    return len(statements) == 1 and isinstance(statements[0], ast.Raise)


def _stub_names_that_raise(scope: ast.AST) -> set[str]:
    """Function names defined WITHIN this scope whose body is a single `raise`.

    Scoped to one test, not to the module, and that is the difference between a working rule
    and a useless one. `_gql` is a name every other test in a file defines for itself: in the
    suite this rule was written against, five tests define a `_gql` that returns a canned
    response and one defines a `_gql` that raises. Collected module-wide, the raising one
    tainted all five, and the rule's single hit on a real repository was a false positive.
    """
    names: set[str] = set()
    for node in nodes_of(scope, ast.FunctionDef, ast.AsyncFunctionDef):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node is not scope:
            if _raises_unconditionally(node):
                names.add(node.name)
    return names


def _asserts_on_a_raise(func: ast.AST, aliases: ImportAliases) -> bool:
    """Does this test expect the exception itself -- i.e. does it use `pytest.raises`?

    This is ONE of the two exclusions the rule needs. The other -- an assertion on the driving
    call's RETURN VALUE, which means the test exercises the degradation path on purpose -- is
    decided separately by :func:`_spy_style_assertions`, not here.
    """
    return any(isinstance(node, ast.Call) and aliases.is_called(node, "raises") for node in walk_nodes(func))


def _spy_style_assertions(func: ast.AST) -> bool:
    """Does the test assert on a spy rather than on a value -- `.called`, `.assert_*`, a list?

    This is the shape the rule is about: the test believes the stub's raise is what enforces
    "never called", and asserts something adjacent. If the test asserts on the driving call's
    return value instead, the swallow is the behaviour under test.
    """
    for node in nodes_of(func, ast.Attribute):
        if isinstance(node, ast.Attribute) and (node.attr in ("called", "call_count", "call_args", "call_args_list") or node.attr.startswith("assert_")):
            return True
    return False


def _handler_is_broad(handler: ast.ExceptHandler) -> bool:
    """Does this handler catch Exception/BaseException, or nothing at all?"""
    if handler.type is None:
        return True
    names: list[str] = []
    if isinstance(handler.type, ast.Name):
        names = [handler.type.id]
    elif isinstance(handler.type, ast.Tuple):
        names = [e.id for e in handler.type.elts if isinstance(e, ast.Name)]
    return bool(set(names) & _BROAD)


def _reraises(handler: ast.ExceptHandler) -> bool:
    """Does this handler re-raise? Then it does not swallow, whatever else it does."""
    return any(isinstance(n, ast.Raise) for n in walk_nodes(handler))


def _swallowing_calls(tree: ast.AST) -> set[str]:
    """Names called inside a broad `except` that does not re-raise, in this production module."""
    swallowed: set[str] = set()
    for node in nodes_of(tree, *TRY_NODES):
        if not any(_handler_is_broad(h) and not _reraises(h) for h in node.handlers):
            continue
        for stmt in node.body:
            for sub in nodes_of(stmt, ast.Call):
                if isinstance(sub, ast.Call):
                    target = sub.func
                    name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
                    if name:
                        swallowed.add(name)
    return swallowed


def _installs_raiser(node: ast.Call, raising_stubs: set[str]) -> bool:
    """True when one of the call's arguments is a name bound to a raising stub."""
    return any(isinstance(arg, ast.Name) and arg.id in raising_stubs for arg in [*node.args, *(kw.value for kw in node.keywords)])


def _patched_attr_of(node: ast.Call, tree: ast.Module) -> str | None:
    """The attribute a patch call targets: the last segment of its dotted string or its attribute argument, else the last attribute it is given."""
    given = [constant_of(arg, tree) for arg in (argument(node, 0, "target"), argument(node, 1, "name", "attribute"))]
    spelled = [constant.value for constant in given if constant is not None and isinstance(constant.value, str)]
    if spelled:
        return spelled[-1].rsplit(".", 1)[-1]
    attributes = [arg.attr for arg in node.args if isinstance(arg, ast.Attribute)]
    return attributes[-1] if attributes else None


def _patched_targets_of_raising_stubs(func: ast.AST, raising_stubs: set[str], tree: ast.Module) -> list[tuple[str, int]]:
    """(patched attribute name, line) for every patch installing one of *raising_stubs*."""
    aliases = ImportAliases.from_tree(tree)
    out: list[tuple[str, int]] = []
    for node in nodes_of(func, ast.Call):
        if not isinstance(node, ast.Call) or not aliases.is_called(node, _PATCH_FUNCS) or not _installs_raiser(node, raising_stubs):
            continue
        attr = _patched_attr_of(node, tree)
        if attr:
            out.append((attr, node.lineno))
    return out


def scan_raising_stub_swallowed(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find test stubs that raise into production code which catches broadly and carries on.

    The test says "this must never be called" in the strongest available way -- by raising -- and
    a broad handler downstream turns that into a benign path, so the assertion beside it cannot
    fail. That is how a cache stayed unused, and re-probed on every run, behind a green test.

    Reported only when the test does NOT expect the exception (`pytest.raises`) and DOES assert on
    a spy rather than on the driving call's return value. A test that asserts on the return value
    is exercising the degradation path on purpose, which is the rule's main false positive.
    """
    swallowing: "list[tuple[str, str]]" = []  # a name that production calls inside a swallowing handler, and the file
    stubs: "list[tuple[str, str, str, int, str]]" = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        rel = _rel(py, root)
        if not is_test_file(py, root):
            swallowing.extend((name, rel) for name in _swallowing_calls(tree))
            return
        for func in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
            stubs.extend((func.name, attr, rel, line, _line_text(_read_src_lines(py), line)) for attr, line in _raising_stubs_of(func, tree))

    each_py_file(root, exclude_dirs, visit)
    swallowed_in = dict(sorted(swallowing, reverse=True))  # the first file of each name
    return [
        Finding(
            check="raising_stub_swallowed",
            severity="P2",
            file=rel,
            line=line,
            snippet=snippet,
            detail=(
                f"`{test}` patches `{attr}` with a stub that raises unconditionally, "
                f"but {swallowed_in[attr]} calls `{attr}` inside a broad `except` that does not "
                "re-raise -- the raise is converted to a benign path and the assertion "
                "beside it cannot fail. Assert on a RECORDED call instead of raising."
            ),
        )
        for test, attr, rel, line, snippet in stubs
        if attr in swallowed_in
    ]


def _raising_stubs_of(func: ast.FunctionDef | ast.AsyncFunctionDef, tree: ast.Module) -> list[tuple[str, int]]:
    """``(patched name, line)`` for the raising stubs that one spy-style test installs; none when the test expects the exception."""
    if not func.name.startswith("test_"):
        return []
    raising_stubs = _stub_names_that_raise(func)
    if not raising_stubs or _asserts_on_a_raise(func, ImportAliases.from_tree(tree)) or not _spy_style_assertions(func):
        return []
    return _patched_targets_of_raising_stubs(func, raising_stubs, tree)
