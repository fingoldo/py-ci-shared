"""The shared walk skips the fields that never hold a node; it must find the same nodes, in the same order, as the standard library."""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Union

import pytest

from py_ci_shared._core import node_index

_SOURCES = {
    "scopes": "import a.b as c\nfrom . import d as e\ndef f(x: int, *a, y=1, **k) -> str:\n    global g\n    def h():\n        nonlocal x\n    return f'{x!r:>{y}}'\nclass C(B, m=1):\n    z: int = 3\n",
    "statements": "async def f():\n    async with a as b:\n        pass\n    async for i in c:\n        await d\n    try:\n        x += 1\n    except E as e:\n        raise F from e\n    return [i for i in j if k]\n",
    "types": "x = 1  # type: int\n@dec\ndef f(a):  # type: (int) -> int\n    return lambda q: {**a, 'k': [*q]}\n",
}


@pytest.mark.parametrize("source", _SOURCES.values(), ids=_SOURCES.keys())
def test_the_walk_and_the_children_match_the_standard_library(source: str) -> None:
    _assert_as_the_standard_library(source)


@pytest.mark.skipif(sys.version_info < (3, 10), reason="match is 3.10 syntax")
def test_a_match_statement_is_walked_as_the_standard_library_does() -> None:
    _assert_as_the_standard_library("match v:\n    case P(1, a=Q()) | [_, *rest]:\n        pass\n    case {'k': None, **other} as whole if whole:\n        pass\n")


@pytest.mark.skipif(sys.version_info < (3, 12), reason="type parameters are 3.12 syntax")
def test_type_parameters_are_walked_as_the_standard_library_does() -> None:
    _assert_as_the_standard_library("type A[T: int, *Ts, **P] = list[T]\ndef f[T](x: T) -> T: ...\nclass C[T]: ...\n")


def _assert_as_the_standard_library(source: str) -> None:
    tree = ast.parse(source, type_comments=True)
    assert list(node_index._walk(tree)) == list(ast.walk(tree))
    for node in ast.walk(tree):
        assert node_index.child_nodes(node) == list(ast.iter_child_nodes(node))


def test_the_walk_matches_on_the_source_of_the_standard_library() -> None:
    """Real code: a node type or a field the lists above forget would show here."""
    for path in sorted(Path(ast.__file__).parent.glob("a*.py")):
        tree = ast.parse(path.read_bytes())
        assert list(node_index._walk(tree)) == list(ast.walk(tree)), path.name


def test_a_node_class_of_the_caller_is_read_by_its_own_fields() -> None:
    class Own(ast.AST):
        _fields = ("name",)

    inner = ast.Pass()
    assert node_index.child_nodes(Own(name=inner)) == [inner]


def test_the_nodes_of_a_function_are_those_of_a_filtered_walk() -> None:
    """Only a module gets an index by type; a part of it is looked through, and the function itself counts as its first node."""
    from py_ci_shared._core import node_index

    tree = ast.parse("def f(a, *, b, c=1):\n    def g():\n        return {**a, 'k': f(b)}\n    return g\n")
    function = tree.body[0]
    node_index.nodes_of(tree, ast.Call)
    for types in ((ast.FunctionDef,), (ast.Call, ast.Name), (ast.expr,), (ast.Await,)):
        assert node_index.nodes_of(function, *types) == [node for node in ast.walk(function) if isinstance(node, types)]
    assert tree in node_index._INDEX and function not in node_index._INDEX


def test_a_flag_that_a_later_python_adds_to_a_node_is_not_taken_for_a_child() -> None:
    """Python 3.15 gave the imports ``is_lazy``, a number, and the walk went on into it."""

    declared = {"flag": int, "one": ast.expr, "many": list[ast.stmt], "maybe": Union[ast.expr, None]}
    Later = type("Later", (ast.AST,), {"_fields": tuple(declared), "_field_types": declared})

    assert [name for name in (*declared, "unknown") if node_index._declared_plain(Later, name)] == ["flag"]
    assert "is_lazy" in node_index._PLAIN_FIELDS
