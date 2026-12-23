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
from collections import Counter
from collections.abc import Iterable, Iterator
from typing import Optional

from .node_index import nodes_of, tree_memo, walk

logger = logging.getLogger(__name__)

#: The nodes that give a target a value: ``x = v``, ``x: T = v`` and ``(x := v)``. An augmented assignment changes a value and is none of them.
ASSIGNMENTS = (ast.Assign, ast.AnnAssign, ast.NamedExpr)


def _unpacked(target: ast.expr, value: ast.expr) -> list[tuple[ast.expr, ast.expr]]:
    """``a, b = v, w`` as ``(a, v)`` and ``(b, w)``; the pair itself when the two sides do not match element by element."""
    if not (isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) and len(target.elts) == len(value.elts)):
        return [(target, value)]
    if any(isinstance(item, ast.Starred) for item in (*target.elts, *value.elts)):
        return [(target, value)]
    return [pair for item, its_value in zip(target.elts, value.elts) for pair in _unpacked(item, its_value)]


def assigned(node: ast.AST) -> list[tuple[ast.expr, ast.expr]]:
    """``(target, value)`` for each target *node* gives a value: two for ``a = b = v`` and for ``a, b = v, w``, one for ``x: T = v`` and
    ``(x := v)``, none for ``x: T`` and for a node that is no assignment. ``a, b = f()`` is one pair with the tuple as its target.

    A rule that asks for ``ast.Assign`` alone goes blind, or reports correct code, as soon as somebody annotates the variable."""
    if isinstance(node, ast.Assign):
        return [pair for target in node.targets for pair in _unpacked(target, node.value)]
    if isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
        return [(node.target, node.value)]
    return []


def _opened(target: ast.expr) -> list[ast.expr]:
    """*target* itself, or what a tuple, a list or a star in it holds."""
    if isinstance(target, (ast.Tuple, ast.List)):
        return [part for item in target.elts for part in _opened(item)]
    return _opened(target.value) if isinstance(target, ast.Starred) else [target]


def stored_targets(node: ast.AST) -> list[ast.expr]:
    """Every name, attribute and subscript that *node* writes, ``+=`` and unpacking included: ``a`` and ``d[k]`` for ``a, d[k] = f()``; none for ``x: T``.

    For a rule that asks WHERE something is written; :func:`assigned` pairs each target with its value."""
    targets = [node.target] if isinstance(node, ast.AugAssign) else [target for target, _ in assigned(node)]
    return [part for target in targets for part in _opened(target)]


def assigned_names(node: ast.AST) -> list[tuple[str, ast.expr]]:
    """The ``(name, value)`` pairs among :func:`assigned`; an attribute, a subscript and an unpacked tuple are left out."""
    return [(target.id, value) for target, value in assigned(node) if isinstance(target, ast.Name)]


def exported_by(node: ast.AST) -> Optional[ast.expr]:
    """What *node* assigns or adds to ``__all__`` (``__all__ = [...]``, ``__all__: list[str] = [...]``, ``__all__ += [...]``), else ``None``."""
    if isinstance(node, ast.AugAssign):
        return node.value if isinstance(node.target, ast.Name) and node.target.id == "__all__" else None
    return dict(assigned_names(node)).get("__all__")


def name_bindings(tree: ast.AST) -> Iterator[tuple[str, ast.expr]]:
    """``(name, value)`` of every assignment to a plain name anywhere in *tree*, in walk order."""
    for node in walk(tree):
        if isinstance(node, ASSIGNMENTS):
            yield from assigned_names(node)


def argument(call: ast.Call, position: int, *names: str) -> Optional[ast.expr]:
    """What *call* passes at *position* or by keyword under one of *names*: ``os.replace(tmp, path)`` and ``os.replace(src=tmp, dst=path)`` are the same call.
    ``None`` when it passes neither."""
    if len(call.args) > position:
        return call.args[position]
    return next((keyword.value for keyword in call.keywords if keyword.arg in names), None)


def _constants_bound_once(tree: ast.AST) -> dict[str, ast.Constant]:
    """The names *tree* binds in exactly one place, by assigning a constant."""
    bound = Counter(node.id for node in nodes_of(tree, ast.Name) if not isinstance(node.ctx, ast.Load))
    bound.update(node.arg for node in nodes_of(tree, ast.arg))
    bound.update(node.name for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler) if node.name)
    bound.update(alias.asname or alias.name for alias in nodes_of(tree, ast.alias))
    return {name: value for name, value in name_bindings(tree) if bound[name] == 1 and isinstance(value, ast.Constant)}


def constant_of(node: Optional[ast.AST], tree: ast.AST) -> Optional[ast.Constant]:
    """The constant *node* is, or the one it names when *tree* binds that name in one place only (``daemon = True`` above ``Thread(daemon=daemon)``),
    else ``None``."""
    if isinstance(node, ast.Name):
        return tree_memo(tree, "shared_helpers.constants_bound_once", lambda: _constants_bound_once(tree)).get(node.id)
    return node if isinstance(node, ast.Constant) else None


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


#: Directory names that hold tests.
TEST_DIR_NAMES = frozenset({"test", "tests"})


def is_test_path(rel: str) -> bool:
    """Whether a repo-relative path (``/`` separated) is a test file: under a ``test`` or ``tests`` directory, a ``conftest.py``, or named
    ``test_*``, ``*_test.py`` or ``*_test.dart``. The one definition: a file must not be a test for one gate and production code for another."""
    *folders, name = rel.split("/")
    return not TEST_DIR_NAMES.isdisjoint(folders) or name == "conftest.py" or name.startswith("test_") or name.endswith(("_test.py", "_test.dart"))


def is_type_checking_test(test: ast.expr) -> bool:
    """Whether an ``if`` test is ``TYPE_CHECKING`` (bare or as ``typing.TYPE_CHECKING``)."""
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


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
