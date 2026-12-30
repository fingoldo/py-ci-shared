"""Which functions of a module numba or ``torch.jit.script`` compiles, and with which options.

``njit_fastmath_nan`` and ``njit_unsupported_calls`` judge the bodies of compiled functions. A function is one of them when it is decorated with a compiler or
handed to it, and the compiler is read in the ways it is written: ``@njit``, ``@numba.njit(cache=True)``, ``fast = njit(fastmath=True)`` with ``@fast``,
``functools.partial(njit, fastmath=True)``, ``kernel = njit(fastmath=True)(plain)``, ``kernel = njit(plain, fastmath=True)``. A name that is imported more than
once counts for each module that it can come from, so the kernels behind ``try: from numba import njit`` / ``except ImportError: from ._fallback import njit``
are compiled ones.

Not read: a decorator that another module makes, options that another module holds (``@njit(**OPTIONS)`` with an imported ``OPTIONS``), and a name that is
assigned in more than one place.
"""

from __future__ import annotations

import ast
from typing import NamedTuple, Optional, Union

from ._core import ImportAliases, Scope, iter_scopes, nodes_of
from ._core.node_index import tree_cached
from ._core.scopes import function_param_names
from ._core.shared_helpers import value_behind

__all__ = ["Compiled", "compiled_functions"]

_COMPILERS = frozenset({"njit", "jit", "vectorize", "guvectorize", "cfunc", "stencil"})
_SCRIPT = "torch.jit.script"
_PACKAGES = frozenset({"numba", "torch"})
_MOST_STEPS = 8  # `fast = fast(1)` stands for itself
_Function = Union[ast.FunctionDef, ast.AsyncFunctionDef]


class Compiled(NamedTuple):
    """A compiled function: its definition, the options by name and the lines on which it is defined and handed to the compiler."""

    func: _Function
    options: "dict[str, ast.expr]"
    at: ast.AST


def _imports_a_compiler(tree: ast.Module) -> bool:
    for node in nodes_of(tree, ast.Import, ast.ImportFrom):
        modules = [node.module or ""] if isinstance(node, ast.ImportFrom) else [alias.name for alias in getattr(node, "names", [])]
        if any(module.split(".")[0] in _PACKAGES for module in modules):
            return True
    return False


class _Reader:
    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree
        self.aliases = ImportAliases.from_tree(tree)

    def _is_compiler(self, node: ast.expr) -> bool:
        names = self.aliases.qualified_names(node)
        return any(name == _SCRIPT or (name.startswith("numba.") and name.rsplit(".", 1)[-1] in _COMPILERS) for name in names)

    def compiler_options(self, node: ast.expr, steps: int = 0) -> "Optional[dict[str, ast.expr]]":
        """The options of the compiler that *node* stands for, ``None`` when it is no compiler."""
        if isinstance(node, (ast.Name, ast.Attribute)) and self._is_compiler(node):
            return {}
        node = value_behind(node, self.tree)
        if steps >= _MOST_STEPS:
            return None
        if not isinstance(node, ast.Call):
            return {} if isinstance(node, (ast.Name, ast.Attribute)) and self._is_compiler(node) else None
        is_partial = "functools.partial" in self.aliases.qualified_names(node.func) and node.args
        known = self.compiler_options(node.args[0] if is_partial else node.func, steps + 1)
        return None if known is None else {**known, **self._keywords(node, steps)}

    def _keywords(self, call: ast.Call, steps: int) -> "dict[str, ast.expr]":
        out: "dict[str, ast.expr]" = {}
        for keyword in call.keywords:
            out.update(self._entries(keyword.value, steps + 1) if keyword.arg is None else {keyword.arg: keyword.value})
        return out

    def _entries(self, node: ast.expr, steps: int) -> "dict[str, ast.expr]":
        """What ``**node`` passes, as far as it is written in this module."""
        node = value_behind(node, self.tree)
        if steps >= _MOST_STEPS:
            return {}
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
            first = self._entries(node.args[0], steps + 1) if node.args else {}
            return {**first, **self._keywords(node, steps)}
        out: "dict[str, ast.expr]" = {}
        for key, value in zip(node.keys, node.values) if isinstance(node, ast.Dict) else ():
            if key is None:
                out.update(self._entries(value, steps + 1))
            elif isinstance(key, ast.Constant) and isinstance(key.value, str):
                out[key.value] = value
        return out


def _definitions(scope: Scope, known: "dict[int, list[_Function]]") -> "list[_Function]":
    """The functions defined in *scope*, looked for once for each scope (*known*)."""
    if id(scope) not in known:
        known[id(scope)] = [n for n in scope.nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    return known[id(scope)]


def _function_named(name: str, scope: "Optional[Scope]", known: "dict[int, list[_Function]]") -> "list[_Function]":
    """The definitions that *name* can mean in *scope*; none when a parameter has the name."""
    start = scope
    while scope is not None:
        if scope is start or not isinstance(scope.node, ast.ClassDef):  # a class body is invisible to the functions written inside it
            found = [n for n in _definitions(scope, known) if n.name == name]
            if found or (scope.node is not None and name in function_param_names(scope.node)):
                return found
        scope = scope.parent
    return []


@tree_cached
def compiled_functions(tree: ast.Module) -> "list[Compiled]":
    """Every compiled function of *tree*, once for each compiler it is given to. The list is shared: do not change it."""
    if not _imports_a_compiler(tree):
        return []
    reader = _Reader(tree)
    known: "dict[int, list[_Function]]" = {}
    out: "list[Compiled]" = []
    for scope in iter_scopes(tree):
        for node in scope.nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found = [reader.compiler_options(decorator) for decorator in node.decorator_list]
                out.extend(Compiled(node, options, node) for options in found if options is not None)
            elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Name):
                functions = _function_named(node.args[0].id, scope, known)
                options = reader.compiler_options(node) if functions and reader.compiler_options(node.func) is not None else None
                out.extend(Compiled(func, options, node) for func in functions if options is not None)
    return out
