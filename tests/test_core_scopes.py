"""``iter_scopes``: each scope's own nodes, collected once per tree, parents before children, freed with the tree."""

from __future__ import annotations

import ast
import gc
import textwrap
import weakref


from py_ci_shared._core import scopes
from py_ci_shared._core.scopes import iter_scopes

SRC = textwrap.dedent("""
    X = []

    class C:
        attr = {}

        def m(self):
            def g():
                return X
            return g

    def f(a):
        k = lambda: a
        return X
    """)


def _names(scope) -> "set[str]":
    return {n.id for n in scope.nodes if isinstance(n, ast.Name)}


def _returned_names(scope) -> "list[str]":
    return [n.value.id for n in scope.nodes if isinstance(n, ast.Return) and isinstance(n.value, ast.Name)]


def test_each_scope_holds_only_its_own_body():
    """A nested definition's body is not part of the enclosing scope; the definition node itself is."""
    tree = ast.parse(SRC)
    by_name = {getattr(s.node, "name", None): s for s in iter_scopes(tree)}
    assert set(by_name) == {None, "C", "m", "g", "f"}
    assert _returned_names(by_name["g"]) == ["X"]
    assert _returned_names(by_name["m"]) == ["g"]  # g's own ``return X`` is not m's
    assert _returned_names(by_name["f"]) == ["X"]
    assert any(n is by_name["g"].node for n in by_name["m"].nodes)
    assert _returned_names(by_name[None]) == []


def test_parents_come_before_children_and_chain_up():
    """The enclosing scope chain of a nested function is its class, then the module."""
    scopes = iter_scopes(ast.parse(SRC))
    order = {id(s): i for i, s in enumerate(scopes)}
    children = [s for s in scopes if s.parent is not None]
    assert len(children) == 4  # every scope but the module has a parent
    assert all(order[id(s.parent)] < order[id(s)] for s in children)
    g = next(s for s in scopes if getattr(s.node, "name", None) == "g")
    assert [getattr(p.node, "name", None) for p in (g.parent, g.parent.parent, g.parent.parent.parent)] == ["m", "C", None]


def test_lambda_body_is_a_boundary_not_a_scope():
    """A lambda's body does not leak into the function that holds it, and a lambda opens no scope of its own."""
    tree = ast.parse(SRC)
    scopes = iter_scopes(tree)
    f = next(s for s in scopes if getattr(s.node, "name", None) == "f")
    assert any(isinstance(n, ast.Lambda) for n in f.nodes)
    assert "a" not in _names(f)  # ``a`` is read only inside the lambda body
    assert len(scopes) == 5


def test_computed_once_per_tree_and_freed_with_it():
    """The second call returns the memoised list; the memo does not keep the tree alive."""
    tree = ast.parse(SRC)
    first = iter_scopes(tree)
    assert iter_scopes(tree) is first
    ref = weakref.ref(tree)
    del tree, first
    gc.collect()
    assert ref() is None


def _reference_own_nodes(opener):
    """The traversal before ``child_nodes`` was inlined: the oracle for node set and order."""
    from py_ci_shared._core import scopes as module
    from py_ci_shared._core.node_index import child_nodes

    out = []
    stack = list(opener.body) if isinstance(opener, ast.Module) else list(child_nodes(opener))
    while stack:
        node = stack.pop()
        out.append(node)
        if isinstance(node, module.SCOPE_TYPES):
            continue
        stack.extend(child_nodes(node))
    return out


def test_own_nodes_are_the_same_nodes_in_the_same_order_without_a_child_nodes_call_per_node(monkeypatch):
    from py_ci_shared._core import scopes as module

    tree = ast.parse(SRC + "\nasync def h(x):\n    async with x as y:\n        return [i for i in y if i]\nZ = lambda q: q + 1\n")
    expected = {id(s.node): _reference_own_nodes(s.node or tree) for s in iter_scopes(tree)}
    fresh = ast.parse(SRC + "\nasync def h(x):\n    async with x as y:\n        return [i for i in y if i]\nZ = lambda q: q + 1\n")
    calls: "list[int]" = []
    real = module.child_nodes
    monkeypatch.setattr(module, "child_nodes", lambda node: calls.append(1) or real(node))
    scopes = iter_scopes(fresh)
    assert [type(n).__name__ for s in scopes for n in s.nodes] == [type(n).__name__ for key in expected for n in expected[key]]
    assert len(calls) <= len(scopes)  # one per definition (its opener), not one per node


def test_scope_and_body_nodes_are_what_own_nodes_gives_and_do_not_keep_the_tree():
    source = """
@deco(lambda d: d)
def f(a=[1], *, b: int = g(2)) -> str:
    def inner(): return x
    class K:
        y = 1
    return [z for z in (lambda q: q)(a)]
pick = lambda v: v + 1
"""
    tree = ast.parse(source)
    for scope in (tree, *(node for node in ast.walk(tree) if isinstance(node, scopes.SCOPE_TYPES))):
        body = scope.body if isinstance(scope.body, list) else [scope.body]
        assert scopes.body_nodes(scope) == list(scopes.own_nodes(body, scopes.SCOPE_TYPES))
        assert scopes.scope_nodes(scope) == list(scopes.own_nodes(ast.iter_child_nodes(scope), scopes.SCOPE_TYPES))
        assert scopes.body_nodes(scope) is scopes.body_nodes(scope)
        assert scopes.statement_nodes(scope) == [node for node in scopes.body_nodes(scope) if not isinstance(node, scopes.SCOPE_TYPES)]
    gone = weakref.ref(tree)
    del tree, scope, body
    gc.collect()
    assert gone() is None


def test_functions_around_names_every_function_that_holds_a_node_and_no_other():
    tree = ast.parse(SRC)
    returned = [node for node in ast.walk(tree) if isinstance(node, ast.Return) and isinstance(node.value, ast.Name) and node.value.id == "g"]
    assert [function.name for function in scopes.functions_around(tree, returned)] == ["m"]
    inner = [node for node in ast.walk(tree) if isinstance(node, ast.Return) and isinstance(node.value, ast.Name) and node.value.id == "X"]
    assert [function.name for function in scopes.functions_around(tree, inner)] == ["f", "m", "g"]  # the order of ast.walk
    assert scopes.functions_around(tree, tree.body[:1]) == []


def test_the_list_of_own_nodes_equals_the_walk_in_order():
    tree = ast.parse(SRC)
    for stops in (scopes.SCOPE_TYPES, (ast.Lambda,)):
        assert scopes.own_nodes_list(tree.body, stops) == list(scopes.own_nodes(tree.body, stops))
