"""Whether an expression reads one of a set of names, and how: as a value, not as a call or a mapping."""

from __future__ import annotations

import ast

from ._core.node_index import nodes_of
from ._core.node_index import walk as _fast_walk


def uses(node: ast.AST, names: set[str]) -> bool:
    """Does *node* read one of *names* without CALLING it -- calling a name exercises behaviour."""
    if not names:
        return False
    called = {c.func.id for c in nodes_of(node, ast.Call) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
    return any(isinstance(s, ast.Name) and s.id in names and s.id not in called for s in _fast_walk(node))


def uses_outside(node: ast.AST, names: set[str], dropped: set[int]) -> bool:
    """:func:`uses`, ignoring the Name nodes whose ids are in *dropped*."""
    if not names:
        return False
    called = {c.func.id for c in nodes_of(node, ast.Call) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
    return any(isinstance(s, ast.Name) and s.id in names and s.id not in called and id(s) not in dropped for s in _fast_walk(node))


_MAPPING_METHODS = frozenset({"get", "items", "keys", "values"})


def mapping_names(node: ast.AST) -> set[int]:
    """Ids of the ``Name`` nodes under *node* that are used the way only a mapping can be: ``x["key"]`` or ``x.get(...)``.

    A string has no string-keyed subscript and no ``get`` / ``items`` / ``keys`` / ``values``, so such a name holds parsed
    data (a parser's result over a fixture), and a claim about it is a claim about that data, not about source text.
    """
    out: set[int] = set()
    for sub in nodes_of(node, ast.Subscript, ast.Call):
        if (
            isinstance(sub, ast.Subscript)
            and isinstance(sub.value, ast.Name)
            and isinstance(sub.slice, ast.Constant)
            and isinstance(sub.slice.value, (str, bytes))
        ):
            out.add(id(sub.value))
        elif isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr in _MAPPING_METHODS and isinstance(sub.func.value, ast.Name):
            out.add(id(sub.func.value))
    return out


def text_uses(node: ast.AST, names: set[str]) -> bool:
    """:func:`uses`, minus the names that the expression itself shows to be mappings."""
    if not names:
        return False
    mappings = mapping_names(node)
    called = {c.func.id for c in nodes_of(node, ast.Call) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
    return any(isinstance(s, ast.Name) and s.id in names and s.id not in called and id(s) not in mappings for s in _fast_walk(node))
