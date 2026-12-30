"""Scope-aware traversal, computed once per tree and shared by every gate.

A gate that judges what a function does (what it binds, returns, assigns) needs the nodes that execute in that function's OWN body:
nested function, class and lambda bodies are other scopes. Written by hand that is a recursive walk per gate, and per function it
re-walks the body again for every question asked of it; on a large tree it was the single most expensive thing a gate did
(``shared_mutable_placeholder``: 180 s of a 324 s run, three body walks per function). :func:`iter_scopes` walks each scope's own nodes
exactly once per tree and memoises the result next to the tree (:func:`~py_ci_shared._core.node_index.tree_memo`, weakly keyed, so it is
freed with the tree).

The nodes of a scope are in no particular order. A nested definition node itself belongs to the scope it is written in (so ``bound``
names and decorators can be read), its body to the scope it opens. Class bodies are scopes of their own here, and a function defined in
a class is a child of that class's scope, so a gate can follow enclosing names down any nesting.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator
from typing import NamedTuple, Optional, Union

from .node_index import _NODE_FIELDS, child_nodes, nodes_of, parent_of, tree_memo

__all__ = ["SCOPE_TYPES", "Scope", "body_nodes", "function_nodes", "functions_around", "iter_scopes", "qualified_functions", "scope_nodes", "statement_nodes"]

#: Node types that open a scope of their own (a lambda opens one too, but holds no statements, so it is only a boundary).
SCOPE_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_Opener = Union[ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef]


class Scope(NamedTuple):
    """One scope of a tree: its definition node, the nodes that execute in its own body, and the scope it is written in.

    ``node`` and ``parent`` are ``None`` for the module scope: the memo lives next to the tree and a value holding its own key would keep it alive forever,
    so the caller, which has the tree, reads the module as ``tree``.
    """

    node: "Optional[Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef]]"
    nodes: "list[ast.AST]"
    parent: "Optional[Scope]"


def _own_nodes(opener: _Opener) -> "list[ast.AST]":
    """Nodes that execute in *opener*'s own body; nested function, class and lambda bodies are other scopes (the definition node is kept)."""
    return own_nodes_list(opener.body if isinstance(opener, ast.Module) else child_nodes(opener), SCOPE_TYPES)


def own_nodes_list(roots: "Iterable[ast.AST]", stops: "tuple[type, ...]") -> "list[ast.AST]":
    """:func:`own_nodes` as a list, several times faster: for a caller that needs all of them."""
    out: "list[ast.AST]" = []
    stack = list(roots)
    fields_of, push, extend = _NODE_FIELDS, stack.append, stack.extend
    while stack:
        node = stack.pop()
        out.append(node)
        if isinstance(node, stops):
            continue
        fields = fields_of.get(node.__class__)
        if fields is None:  # a class that ``ast`` does not have
            extend(child_nodes(node))
            continue
        # ``child_nodes`` inlined: the same children in the same order, without a call and a list per node (every node of every tree passes here)
        for name in fields:
            value = getattr(node, name, None)
            if value is None:
                continue
            if value.__class__ is list:
                extend(value if None not in value else [item for item in value if item is not None])
            else:
                push(value)
    return out


def own_nodes(roots: "Iterable[ast.AST]", stops: "tuple[type, ...]") -> "Iterator[ast.AST]":
    """Every node reachable from *roots* without entering a node of a *stops* type; that node itself is still yielded.

    Callers pass the children of a scope (``child_nodes(scope)``) or a list of statements, and the node types that
    are their own scope, so each statement is judged by the function it belongs to.
    """
    stack = list(roots)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, stops):
            stack.extend(child_nodes(node))


def scope_nodes(scope: ast.AST) -> "list[ast.AST]":
    """The nodes of *scope*'s own scope, its arguments, decorators and annotations included: ``own_nodes(child_nodes(scope), SCOPE_TYPES)``.

    Collected once per scope and shared by every gate that asks (do not mutate): a dozen gates look at each function of a tree, some of them several times."""
    return tree_memo(scope, "py_ci_shared.scope_nodes", lambda: _own_nodes(scope))  # type: ignore[arg-type]


def body_nodes(scope: ast.AST) -> "list[ast.AST]":
    """:func:`scope_nodes` without the header: the nodes that run when the function does, ``own_nodes(scope.body, SCOPE_TYPES)``. A lambda's body is one expression."""

    def build() -> "list[ast.AST]":
        body = scope.body  # type: ignore[attr-defined]
        return own_nodes_list(body if isinstance(body, list) else [body], SCOPE_TYPES)

    return tree_memo(scope, "py_ci_shared.body_nodes", build)


def functions_around(tree: ast.Module, nodes: "Iterable[ast.AST]") -> "list[Union[ast.FunctionDef, ast.AsyncFunctionDef]]":
    """The functions of *tree* that hold one of *nodes*, at any depth, in ``ast.walk`` order: cheaper than a walk of every function when the nodes are few."""
    around: "set[int]" = set()
    for node in nodes:
        above: "Optional[ast.AST]" = parent_of(tree, node)
        while above is not None and id(above) not in around:
            around.add(id(above))
            above = parent_of(tree, above)
    return [function for function in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef) if id(function) in around] if around else []


def function_nodes(scope: ast.AST) -> "list[ast.AST]":
    """The nodes of *scope*, its header included, that no nested function or lambda holds: unlike in :func:`scope_nodes`, a class body belongs to what is around it."""
    return tree_memo(scope, "py_ci_shared.function_nodes", lambda: own_nodes_list(child_nodes(scope), (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)))


def statement_nodes(scope: ast.AST) -> "list[ast.AST]":
    """:func:`body_nodes` without the nested definitions themselves: what a function does, and nothing of what it defines."""
    return tree_memo(scope, "py_ci_shared.statement_nodes", lambda: [node for node in body_nodes(scope) if not isinstance(node, SCOPE_TYPES)])


def iter_scopes(tree: ast.Module) -> "list[Scope]":
    """Every function, class and module scope of *tree*, parents before children, each scope's own nodes collected once.

    The result is shared (memoised on the tree): do not mutate it or the node lists in it.
    """

    def build() -> "list[Scope]":
        root = Scope(None, scope_nodes(tree), None)
        scopes = [root]
        todo = [root]
        while todo:
            current = todo.pop()
            for node in current.nodes:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    child = Scope(node, scope_nodes(node), current)
                    scopes.append(child)
                    todo.append(child)
        return scopes

    return tree_memo(tree, "py_ci_shared.scopes", build)


def function_param_names(func: ast.AST) -> set[str]:
    """The parameter names a function binds, positional, keyword-only and ``*args``; ``**kwargs`` is not included, as the gates that
    use this have always had it. Any other node (a module, a lambda's body) binds none."""
    names: set[str] = set()
    if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return names
    args = func.args
    for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
        names.add(arg.arg)
    if args.vararg:
        names.add(args.vararg.arg)
    return names


def qualified_functions(tree: ast.Module, *, locals_marker: bool = True) -> "list[tuple[str, Union[ast.FunctionDef, ast.AsyncFunctionDef]]]":
    """``(qualified name, definition)`` of every function in *tree*, in source order: methods as ``Class.method``, nested functions as ``outer.<locals>.inner``.

    With ``locals_marker=False`` a nested function is ``outer.inner`` (the spelling some gates match against). Computed once per tree from :func:`iter_scopes` and
    shared (do not mutate); many gates each carried their own copy of this recursion.
    """

    def build() -> "list[tuple[str, Union[ast.FunctionDef, ast.AsyncFunctionDef]]]":
        inner = ".<locals>." if locals_marker else "."
        prefix: "dict[int, str]" = {}
        out: "list[tuple[str, Union[ast.FunctionDef, ast.AsyncFunctionDef]]]" = []
        for scope in iter_scopes(tree):
            node = scope.node
            if node is None:
                prefix[id(scope)] = ""
                continue
            above = prefix[id(scope.parent)]  # type: ignore[index]  # parents come before children
            if isinstance(node, ast.ClassDef):
                prefix[id(scope)] = f"{above}{node.name}."
            else:
                qual = f"{above}{node.name}"
                out.append((qual, node))
                prefix[id(scope)] = f"{qual}{inner}"
        out.sort(key=lambda item: (item[1].lineno, item[1].col_offset))
        return out

    return tree_memo(tree, ("py_ci_shared.qualified_functions", locals_marker), build)


def scope_bodies(tree: ast.Module) -> "dict[int, list[ast.AST]]":
    """``id(function def) or id(tree) -> the nodes that run in that scope``, class bodies included (a class does not open a scope for the
    names it reads), stopping at each nested function and lambda (the def itself is kept). Built from :func:`iter_scopes`, once per tree.

    The nodes of a def include its header (decorators, parameters, return annotation); callers that need the body alone leave them out.
    The result is shared (memoised on the tree): do not mutate it.
    """

    def with_classes(nodes: "list[ast.AST]") -> "list[ast.AST]":
        out = list(nodes)
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                out.extend(with_classes(scope_index[id(node)]))
        return out

    scopes = iter_scopes(tree)
    scope_index = {id(s.node): s.nodes for s in scopes if s.node is not None}
    out: dict[int, list[ast.AST]] = {}
    for scope in scopes:
        if isinstance(scope.node, ast.ClassDef):
            continue
        key = id(tree) if scope.node is None else id(scope.node)
        out[key] = with_classes(scope.nodes)
    return out
