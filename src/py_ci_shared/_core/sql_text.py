"""The SQL that an expression carries, as far as the source shows it.

A rule about queries judges what ``execute(...)`` is given: a literal, pieces joined by ``+`` or in an f-string, a name for one of these, also one kept in a
class (``Queries.SELECT_ALL``), and each of them inside ``text(...)``, ``SQL(...)``, ``dedent(...)``, ``"...".format(...)`` or ``"..." % values``.
"""

from __future__ import annotations

import ast
from typing import Callable, Optional, Union

from .aliases import ImportAliases
from .node_index import nodes_of
from .shared_helpers import TextReader, argument, assigned_names, value_behind

#: Stands for a piece that only the running program knows, never as nothing. Dropping it splices the text on either side together:
#: ``f"SELECT COUNT(*) FROM {table} WHERE ..."`` becomes "... FROM  WHERE ...", and a rule reads the table name as ``where``. ``?`` cannot start an
#: identifier, so a pattern declines the query instead of misreading it.
INTERPOLATION = "?"

#: Calls whose first argument is the statement.
_WRAPPERS = frozenset({"text", "SQL", "dedent"})
#: How many calls and names around a statement are looked through.
_MOST_LAYERS = 8


def _class_constant(node: ast.Attribute, tree: ast.AST) -> ast.expr:
    """The value of ``Queries.SELECT_ALL`` when ``class Queries`` of this file gives the name one value in its body, otherwise *node* itself."""
    owner = node.value.id if isinstance(node.value, ast.Name) else None
    statements = [stmt for cls in nodes_of(tree, ast.ClassDef) if cls.name == owner for stmt in cls.body]
    values = [value for stmt in statements for name, value in assigned_names(stmt) if name == node.attr]
    return values[0] if len(values) == 1 else node


class _StatementReader(TextReader):
    """:func:`sql_text` for one expression: what stands around the statement, or around a piece of it, is looked through."""

    def read(self, node: ast.expr) -> Optional[str]:
        for _ in range(_MOST_LAYERS):
            inner = self._unwrapped(node)
            if inner is node:
                break
            node = inner
        return super().read(node)

    def _unwrapped(self, node: ast.expr) -> ast.expr:
        """*node* without its outermost name, wrapper, method call or ``%``: ``"UPDATE ..."`` for ``text("UPDATE ...")``. Itself when there is none."""
        node = value_behind(node, self.tree)
        if isinstance(node, ast.Attribute):
            return _class_constant(node, self.tree)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            return node.left
        if not isinstance(node, ast.Call):
            return node
        if node.args and ImportAliases.from_tree(self.tree).is_called(node, _WRAPPERS):
            return node.args[0]
        # text("...").bindparams(...), SQL("...").format(...); of ", ".join(columns) the receiver is only the separator
        return node.func.value if isinstance(node.func, ast.Attribute) and node.func.attr != "join" else node


def sql_text(node: Optional[ast.expr], tree: ast.AST, *, unknown: "Union[str, Callable[[ast.expr], str]]" = INTERPOLATION) -> str:
    """The statement *node* carries, each piece that only the running program knows written as *unknown*, or as what *unknown* makes of the expression."""
    text = _StatementReader(tree, unknown).read(node) if node is not None else None
    return text or (INTERPOLATION if callable(unknown) else unknown)


def executed_sql(call: ast.Call, tree: ast.AST, *, unknown: "Union[str, Callable[[ast.expr], str]]" = INTERPOLATION) -> str:
    """The statement that a call such as ``cursor.execute(...)`` is given, as its first argument or by name."""
    return sql_text(argument(call, 0, "statement", "query", "sql"), tree, unknown=unknown)
