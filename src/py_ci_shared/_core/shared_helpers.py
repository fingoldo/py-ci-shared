"""Small helpers that several scanners each copied with an identical body (52-T4). A scanner imports them from here under its
old private name, so its call sites do not change.

Each function is the body the copies shared: the AST helpers take a node or a body, the text helpers take the text and a
position. Nothing here depends on a scanner's own constants (a suppression marker, say); those stay in the scanner.
"""

from __future__ import annotations

import ast
import logging
import re
import shlex
from collections.abc import Collection, Iterable, Iterator
from typing import Callable, Optional, Union

from .aliases import ImportAliases
from .assignments import ASSIGNMENTS as ASSIGNMENTS
from .assignments import assigned as assigned
from .assignments import assigned_names as assigned_names
from .assignments import stored_targets as stored_targets
from .assignments import target_parts as target_parts
from .node_index import binop_operands, nodes_of, tree_memo, walk
from .source import parse_expression
from .unparse import unparse_stable
from .vocabulary import TEST_DIR_NAMES as TEST_DIR_NAMES

logger = logging.getLogger(__name__)

_LEAVING = (ast.Return, ast.Raise, ast.Continue, ast.Break)
#: ``pytest.skip``, ``pytest.xfail``, ``pytest.fail``, unittest's ``self.skipTest`` and ``self.fail``, ``sys.exit``, ``os._exit``, ``os.abort``.
_LEAVING_CALLS = frozenset({"skip", "xfail", "fail", "skipTest", "exit", "_exit", "abort"})


def exported_by(node: ast.AST) -> Optional[ast.expr]:
    """What *node* assigns or adds to ``__all__`` (``__all__ = [...]``, ``__all__: list[str] = [...]``, ``__all__ += [...]``), else ``None``."""
    if isinstance(node, ast.AugAssign):
        return node.value if isinstance(node.target, ast.Name) and node.target.id == "__all__" else None
    return dict(assigned_names(node)).get("__all__")


def bindings(tree: ast.AST) -> Iterator[tuple[ast.expr, ast.expr]]:
    """The pairs of :func:`assigned` for every assignment anywhere in *tree*, in walk order."""
    for node in nodes_of(tree, *ASSIGNMENTS):
        yield from assigned(node)


def name_bindings(tree: ast.AST) -> Iterator[tuple[str, ast.expr]]:
    """``(name, value)`` of every assignment to a plain name anywhere in *tree*, in walk order."""
    return ((target.id, value) for target, value in bindings(tree) if isinstance(target, ast.Name))


def argument(call: ast.Call, position: int, *names: str) -> Optional[ast.expr]:
    """What *call* passes at *position* or by keyword under one of *names*: ``os.replace(tmp, path)`` and ``os.replace(src=tmp, dst=path)`` are the same call.
    ``None`` when it passes neither."""
    if len(call.args) > position:
        return call.args[position]
    return next((keyword.value for keyword in call.keywords if keyword.arg in names), None)


def _names_given_a_constant(tree: ast.AST) -> frozenset[str]:
    return frozenset(name for name, value in name_bindings(tree) if isinstance(value, ast.Constant))


def constant_of(node: Optional[ast.AST], tree: ast.AST) -> Optional[ast.Constant]:
    """The constant *node* is, or the one it names where it stands (``daemon = True`` above ``Thread(daemon=daemon)``), else ``None``.

    A name counts when the scope that binds it does so in one place; another function's variable of the same name says nothing about it."""
    if isinstance(node, ast.Name):
        if node.id not in tree_memo(tree, "shared_helpers.names_given_a_constant", lambda: _names_given_a_constant(tree)):
            return None
        node = ImportAliases.from_tree(tree, scoped=True).value_of(node)
    return node if isinstance(node, ast.Constant) else None


#: How many names :func:`value_behind` follows, so that ``a = b`` and ``b = a`` in two scopes end somewhere.
_MOST_HOPS = 5


def value_behind(node: ast.expr, tree: ast.AST) -> ast.expr:
    """What *node* stands for where it is read: ``pl.col("a")`` for ``a`` below ``a = pl.col("a")``, also through a second name.

    Anything but a name is itself, and so is a name that the scope binding it binds in more than one place, in a loop or as a parameter."""
    for _ in range(_MOST_HOPS):
        value = ImportAliases.from_tree(tree, scoped=True).value_of(node) if isinstance(node, ast.Name) else None
        if value is None:
            break
        node = value
    return node


def _pieces(node: Optional[ast.expr]) -> "Optional[list[ast.expr]]":
    """What a string expression is joined from: the operands of a ``+`` chain, the parts of an f-string. ``None`` for anything else."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return binop_operands(node, (ast.Add,))
    return list(node.values) if isinstance(node, ast.JoinedStr) else None


class TextReader:
    """:func:`text_of` for one expression."""

    def __init__(self, tree: ast.AST, unknown: "Union[str, Callable[[ast.expr], str], None]") -> None:
        self.tree = tree
        self.unknown = unknown
        self._reading: list[int] = []  # the joined expressions around the current one: ``a = a + "x"`` must end

    def read(self, node: ast.expr) -> Optional[str]:
        if isinstance(node, ast.FormattedValue):
            return self._placeholder(node)
        node = value_behind(node, self.tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        pieces = _pieces(node)
        if pieces is None or id(node) in self._reading:
            return self._missing(node)
        self._reading.append(id(node))
        texts = [self.read(piece) for piece in pieces]
        self._reading.pop()
        return None if None in texts else "".join(text or "" for text in texts)

    def _placeholder(self, node: ast.FormattedValue) -> Optional[str]:
        if node.conversion != -1 or node.format_spec is not None:
            return self._missing(node.value)
        value = value_behind(node.value, self.tree)
        return str(value.value) if isinstance(value, ast.Constant) else self.read(value)

    def _missing(self, node: ast.expr) -> Optional[str]:
        return self.unknown(node) if callable(self.unknown) else self.unknown


def text_of(node: Optional[ast.expr], tree: ast.AST, *, unknown: Optional[str] = None) -> Optional[str]:
    """The text of a string expression: a literal, pieces joined by ``+`` or in an f-string, or a name that stands for one of these.

    A piece that only the running program knows is written as *unknown*; with ``None`` one such piece makes the whole text unknown."""
    return TextReader(tree, unknown).read(node) if node is not None else unknown


def final_name(func: ast.AST) -> Optional[str]:
    """The last name of a call target: ``a.b.c`` gives ``c``, ``f`` gives ``f``, anything else ``None``."""
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def head_name(node: ast.AST) -> Optional[str]:
    """The root name of an attribute chain: ``a.b.c`` gives ``a``; a chain not rooted at a name gives ``None``."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def is_test_path(rel: str) -> bool:
    """Whether a repo-relative path (``/`` separated) is a test file: under a ``test`` or ``tests`` directory, a ``conftest.py``, or named
    ``test_*``, ``*_test.py`` or ``*_test.dart``. The one definition: a file must not be a test for one gate and production code for another."""
    *folders, name = rel.split("/")
    return not TEST_DIR_NAMES.isdisjoint(folders) or name == "conftest.py" or name.startswith("test_") or name.endswith(("_test.py", "_test.dart"))


def union_members(annotation: ast.AST, aliases: ImportAliases) -> list[str]:
    """The parts of ``A | B | None`` / ``Optional[A]`` / ``Union[A, None]``, as source text. ``Annotated[T, ...]`` is ``T``, a quoted annotation is
    what it quotes.

    A name imported under another one (``from typing import Optional as _Optional``) counts as the original."""
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        return union_members(annotation.left, aliases) + union_members(annotation.right, aliases)
    if isinstance(annotation, ast.Subscript):
        base = aliases.called(annotation.value)
        inner = annotation.slice
        if base == "Annotated":
            first = inner.elts[0] if isinstance(inner, ast.Tuple) and inner.elts else inner
            return union_members(first, aliases)
        if base in ("Optional", "Union"):
            members = [m for e in inner.elts for m in union_members(e, aliases)] if isinstance(inner, ast.Tuple) else union_members(inner, aliases)
            # Optional[X] means X | None: the None is implicit and has to be added, or the
            # whole spelling reads as non-optional.
            return [*members, "None"] if base == "Optional" else members
        return [unparse_stable(annotation)]  # dict[str, int] stays one opaque member
    if isinstance(annotation, ast.Constant) and annotation.value is None:
        return ["None"]
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        # A string annotation ("int | None"): parse it rather than matching substrings.
        try:
            return union_members(parse_expression(annotation.value), aliases)
        except SyntaxError as exc:
            logger.warning("string annotation %r does not parse, kept as one opaque member and not split: %s", annotation.value, type(exc).__name__)
            return [annotation.value]
    named = aliases.qualified_name(annotation) if isinstance(annotation, (ast.Name, ast.Attribute)) else None
    return [named or unparse_stable(annotation)]


def annotated_class(annotation: Optional[ast.expr], aliases: ImportAliases, foreign: "Callable[[str], bool]") -> Optional[str]:
    """The one class *annotation* names besides ``None``, without its module: ``Config`` for ``app.Config``, ``Optional[Config]`` and ``"Config | None"``.
    ``None`` for a union of two, and for a class that *foreign* says is from elsewhere."""
    names = set(union_members(annotation, aliases)) - {"None"} if annotation is not None else set()
    if len(names) != 1:
        return None
    name = next(iter(names))
    return None if foreign(name) else name.rpartition(".")[2]


def is_main_guard(node: ast.AST) -> bool:
    """*node* is the statement ``if __name__ == "__main__":``, in either operand order."""
    test = node.test if isinstance(node, ast.If) else None
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
        return False
    sides = [test.left, test.comparators[0]]
    return any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides) and any(isinstance(s, ast.Constant) and s.value == "__main__" for s in sides)


def true_when_none(test: ast.expr, names: "set[str]") -> Optional[bool]:
    """Whether *test* holds when the one of *names* it asks about is ``None``: True for ``p is None`` and ``not p``, False for ``p is not None`` and ``p``.

    None for a test that asks something else."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        inside = true_when_none(test.operand, names)
        return None if inside is None else not inside
    if isinstance(test, ast.Name) and test.id in names:
        return False
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return None
    sides = [test.left, test.comparators[0]]
    if not any(isinstance(s, ast.Name) and s.id in names for s in sides) or not any(isinstance(s, ast.Constant) and s.value is None for s in sides):
        return None
    return {ast.Is: True, ast.Eq: True, ast.IsNot: False, ast.NotEq: False}.get(type(test.ops[0]))


def is_type_checking_test(test: ast.expr) -> bool:
    """Whether an ``if`` test is ``TYPE_CHECKING`` (bare or as ``typing.TYPE_CHECKING``)."""
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def leaves(block: "list[ast.stmt]", aliases: ImportAliases) -> bool:
    """The last statement of *block*, the body of an ``if``, never lets the statement after the ``if`` run."""
    last = block[-1] if block else None
    if isinstance(last, ast.Expr) and isinstance(last.value, ast.Call):
        return aliases.is_called(last.value, _LEAVING_CALLS)
    if isinstance(last, ast.If):
        return leaves(last.body, aliases) and leaves(last.orelse, aliases)
    return isinstance(last, _LEAVING)


def line_of_index(source: str, index: int) -> int:
    """The 1-based line that holds character ``index`` of ``source``."""
    return source.count("\n", 0, index) + 1


def module_statements(body: Iterable[ast.stmt]) -> Iterator[ast.stmt]:
    """Module-scope statements, descending into ``if``/``try``/``with`` blocks but never into a def or class."""
    for node in body:
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for name in ("body", "orelse", "finalbody"):
            yield from module_statements(getattr(node, name, None) or [])
        for handler in getattr(node, "handlers", None) or []:
            yield from module_statements(handler.body)


def normalize_distribution_name(name: str) -> str:
    """A distribution name as PEP 503 writes it: runs of ``-``, ``_`` and ``.`` become one ``-``, lower case."""
    return re.sub(r"[-_.]+", "-", name).lower()


def shell_tokens(command: str) -> list[str]:
    """``command`` split the way a POSIX shell would; a line that does not shell-split falls back to a whitespace split."""
    try:
        return shlex.split(command, posix=True)
    except ValueError as exc:
        logger.debug("could not shell-split command, falling back to whitespace split: %s", type(exc).__name__)
        return command.split()


def toml_quoted(text: str) -> str:
    """``text`` as a TOML basic string, with backslashes and double quotes escaped."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def dotted_key(node: ast.AST) -> str:
    """``a.b`` for a name or an attribute chain and the base of a subscript; ``""`` for anything else."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted_key(node.value)
        return f"{base}.{node.attr}" if base else ""
    if isinstance(node, ast.Subscript):
        return dotted_key(node.value)
    return ""


def callee_name(node: ast.AST) -> Optional[str]:
    """:func:`final_name` of *node*, of its callee when it is a call: what a decorator or a context manager is called."""
    return final_name(node.func if isinstance(node, ast.Call) else node)


def is_snippet(node: Optional[ast.expr], tree: ast.Module) -> bool:
    """Whether the source to parse is written out where it is parsed, or in a name of the same scope."""
    if node is None:
        return False
    node = value_behind(node, tree)
    if isinstance(node, ast.Call) and node.args and final_name(node.func) == "dedent":
        node = value_behind(node.args[0], tree)
    return isinstance(node, ast.JoinedStr) or (isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)))


def balanced_body(source: str, open_index: int, opener: str = "{", closer: str = "}") -> str:
    """The text between the *opener* at *open_index* and its matching *closer*; the rest of the text when there is none."""
    depth = 0
    for index in range(open_index, len(source)):
        if source[index] == opener:
            depth += 1
        elif source[index] == closer:
            depth -= 1
            if depth == 0:
                return source[open_index + 1 : index]
    return source[open_index + 1 :]


def reads_any_name(node: Optional[ast.AST], names: "Collection[str]") -> bool:
    """Whether one of *names* stands as a plain name anywhere under *node*."""
    return node is not None and any(isinstance(n, ast.Name) and n.id in names for n in walk(node))


def identifiers_in(node: Optional[ast.AST]) -> "set[str]":
    """Every name and attribute name under *node*; none for ``None``."""
    if node is None:
        return set()
    return {n.id if isinstance(n, ast.Name) else n.attr for n in walk(node) if isinstance(n, (ast.Name, ast.Attribute))}


def module_constants(tree: "Union[ast.Module, ast.ClassDef]") -> "dict[str, ast.AST]":
    """``{name: value}`` of the plain assignments in the body of a module or a class; the last one of a name wins."""
    return {name: value for node in tree.body for name, value in assigned_names(node)}


def line_containing(text: str, needle: str) -> int:
    """The 1-based number of the first line of *text* that holds *needle*; 0 when none does or *needle* is empty."""
    for number, line in enumerate(text.splitlines(), 1):
        if needle and needle in line:
            return number
    return 0


def is_private_name(name: str) -> bool:
    """A single-underscore name (``_helper``, ``_Cls``). A dunder is called by the interpreter, and ``_`` is a placeholder."""
    return name.startswith("_") and name != "_" and not (name.startswith("__") and name.endswith("__"))
