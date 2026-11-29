"""The per-tree node index returns exactly what a filtered ``ast.walk`` returns, and computes each memo once."""

from __future__ import annotations

import sys

import ast

from py_ci_shared._core import clear_parse_cache, nodes_of, parse_file, tree_memo

_SRC = """
import os
from a import b
def f():
    import sys as s
    from .c import d
    try:
        from e import g
    except ImportError:
        pass
class K:
    import json
"""


def _walk_filtered(tree: ast.AST, *types: type) -> list:
    return [n for n in ast.walk(tree) if isinstance(n, types)]


def test_one_type_matches_a_filtered_walk():
    tree = ast.parse(_SRC)
    assert nodes_of(tree, ast.ImportFrom) == _walk_filtered(tree, ast.ImportFrom)


def test_several_types_keep_walk_order():
    """Order matters: a later import rebinding a name must still come later."""
    tree = ast.parse(_SRC)
    got = nodes_of(tree, ast.Import, ast.ImportFrom, ast.Try)
    assert got == _walk_filtered(tree, ast.Import, ast.ImportFrom, ast.Try)
    assert len(got) == 7


def test_a_base_class_matches_its_subclasses_like_isinstance():
    tree = ast.parse(_SRC)
    assert nodes_of(tree, ast.stmt) == _walk_filtered(tree, ast.stmt)


def test_absent_types_give_an_empty_list():
    assert nodes_of(ast.parse("x = 1"), ast.ImportFrom) == []


def test_a_memo_is_computed_once_per_tree_and_key():
    tree = ast.parse(_SRC)
    calls = []

    def compute():
        calls.append(1)
        return len(nodes_of(tree, ast.Import))

    assert tree_memo(tree, "count", compute) == tree_memo(tree, "count", compute) == 3
    assert len(calls) == 1
    other = ast.parse(_SRC)
    tree_memo(other, "count", compute)
    assert len(calls) == 2, "a different tree object is a different entry"


def test_clearing_the_parse_cache_drops_memos(tmp_path):
    path = tmp_path / "m.py"
    path.write_text(_SRC, encoding="utf-8")
    tree = parse_file(path)
    calls = []
    tree_memo(tree, "k", lambda: calls.append(1))
    clear_parse_cache()
    tree_memo(tree, "k", lambda: calls.append(1))
    assert len(calls) == 2


def test_a_replaced_tree_is_freed_with_its_index_and_memos(tmp_path):
    """K-9: the index held every tree strongly, so each rewrite of a file pinned one more tree forever."""
    import gc
    import weakref

    from py_ci_shared._core import node_index

    clear_parse_cache()
    path = tmp_path / "m.py"
    refs = []
    for i in range(5):
        path.write_text(f"x = {i}\n", encoding="utf-8")
        tree = parse_file(path)
        nodes_of(tree, ast.Assign)
        tree_memo(tree, "k", lambda: 1)
        refs.append(weakref.ref(tree))
        del tree
    gc.collect()
    assert sum(r() is not None for r in refs) == 1, "only the cached (current) tree may stay alive"
    assert node_index.index_size() == 1
    plain = ast.parse("y = 1\n")
    nodes_of(plain, ast.Assign)
    ref = weakref.ref(plain)
    del plain
    gc.collect()
    assert ref() is None and node_index.index_size() == 1, "a tree built outside the parse cache is not pinned either"


def test_the_root_node_is_still_returned_in_walk_order():
    """The root is not stored in the index (it would keep its own key alive); nodes_of still returns it first."""
    tree = ast.parse(_SRC)
    assert nodes_of(tree, ast.Module) == [tree]
    assert nodes_of(tree, ast.AST) == list(ast.walk(tree))
    assert nodes_of(tree, ast.Module, ast.Import) == _walk_filtered(tree, ast.Module, ast.Import)


def test_block_children_are_the_statements_of_each_block_in_field_order():
    import ast
    import sys

    from py_ci_shared._core.node_index import block_children

    tree = ast.parse("try:\n    a = 1\nexcept E:\n    b = 2\nelse:\n    c = 3\nfinally:\n    d = 4\n")
    node = tree.body[0]
    kinds = [(type(child).__name__, getattr(child, "lineno", 0)) for child in block_children(node)]
    assert kinds == [("Assign", 2), ("ExceptHandler", 3), ("Assign", 6), ("Assign", 8)]
    assert block_children(ast.parse("x = (lambda: 1) if y else 2").body[0]) == []
    if sys.version_info < (3, 10):
        return
    assert [type(c).__name__ for c in block_children(ast.parse("match x:\n    case 1:\n        pass\n").body[0])] == ["match_case"]


def test_import_statements_are_the_imports_of_the_type_index_found_without_building_it():
    """`import_statements` walks statement blocks only: the same import nodes as `nodes_of(tree, Import, ImportFrom)` for every module of this package, plus nested, try, match and class-body imports."""
    import ast
    from pathlib import Path

    from py_ci_shared._core import parse_file
    from py_ci_shared._core.node_index import import_statements, nodes_of

    sample = ast.parse(
        "import a\nif x:\n    import b\nelse:\n    from c import d\ntry:\n    import e\nexcept ImportError:\n    import f\nelse:\n    import g\nfinally:\n    import h\n"
        "class K:\n    import i\n\n    def m(self):\n        from . import j\n        with open('x') as fh:\n            import k\n"
        + ("match y:\n    case 1:\n        import l\n" if sys.version_info >= (3, 10) else "")  # a match statement is a syntax error before 3.10
        + "async def q():\n    async with z:\n        import m\n"
    )
    assert {id(n) for n in import_statements(sample)} == {id(n) for n in nodes_of(sample, ast.Import, ast.ImportFrom)}
    assert len(import_statements(sample)) == (12 if sys.version_info >= (3, 10) else 11)
    src = Path(__file__).resolve().parents[1] / "src" / "py_ci_shared"
    for path in sorted(src.rglob("*.py"))[:200]:
        tree = parse_file(path)
        assert {id(n) for n in import_statements(tree)} == {id(n) for n in nodes_of(tree, ast.Import, ast.ImportFrom)}, path.name


def test_docstring_ids_equal_the_walk_they_replaced_and_are_kept_per_tree():
    """`docstring_ids` walked every node of the tree on every call (three gates ask); the docstring owners now come from the type index and the set is memoised per tree."""
    import ast

    from py_ci_shared._core.node_index import docstring_ids

    tree = ast.parse('"""Module."""\n\n\nclass K:\n    """Class."""\n\n    def m(self):\n        """Method."""\n        "not a docstring"\n\n\nasync def f():\n    x = "plain"\n    return x\n')
    reference = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                reference.add(id(first.value))
    assert len(reference) == 3
    assert docstring_ids(tree) == reference
    assert docstring_ids(tree) is docstring_ids(tree)
