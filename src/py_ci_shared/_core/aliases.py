"""Resolve what a name in a module refers to, however it was imported.

Most gates matched a call by its spelling (``node.func.attr == "reload"``, ``Name("patch")``), so ``import
importlib as il; il.reload(m)``, ``from unittest import mock; mock.patch(...)`` or a relative import slipped past
(audit 2026-09-24 systemic item 6). :class:`ImportAliases` maps every name bound by an import in a module to its
fully qualified dotted target; :meth:`ImportAliases.qualified_name` turns a ``Name``/``Attribute`` chain into
that dotted path.

Scope: module-level and nested imports are all collected (a function-local ``import x as y`` binds ``y`` in that
function; collapsing scopes is the usual trade-off for a lint and errs toward finding). Names that no import binds
resolve to themselves, so builtins and locals come back as their own spelling.

A name imported twice in one scope (``try: import ujson as js`` / ``except ImportError: import json as js``) has two targets. ``qualified_name`` gives the
last one; a gate that bans a target asks :meth:`ImportAliases.qualified_names`, which gives them all.
"""

from __future__ import annotations

import ast
import functools
import os
import weakref
from collections.abc import Collection, Iterator
from pathlib import Path
from typing import NamedTuple, Optional, Union

from .assignments import assigned
from .node_index import child_nodes, nodes_of, parent_map, tree_memo


def resolve_relative(module: Optional[str], level: int, package: Optional[str]) -> Optional[str]:
    """Absolute module for ``from <'.' * level><module> import ...`` inside *package*; ``None`` if it cannot resolve.

    *package* is the importing module's package (for ``pkg/sub/mod.py`` and ``pkg/sub/__init__.py`` alike it is
    ``pkg.sub``). ``level=0`` returns *module* unchanged.
    """
    if level == 0:
        return module
    if not package:
        return None
    parts = package.split(".")
    if level - 1 > len(parts) - 1:
        return None  # beyond the top-level package
    base = parts[: len(parts) - (level - 1)]
    return ".".join(base + ([module] if module else []))


def package_of(path: Path, src_root: Path, root_package: str) -> str:
    """Package of the module at *path* when *src_root* is the directory of *root_package*.

    ``src_root/a/b.py`` -> ``root_package.a``; ``src_root/a/__init__.py`` -> ``root_package.a``.
    """
    folder, root = os.path.split(path)[0], os.fspath(src_root)
    try:
        return _package_of_folder(folder, root, root_package)
    except ValueError:  # best-effort: the same answer from real paths, not kept because it depends on the current directory
        return ".".join(filter(None, (root_package, *Path(folder).resolve().relative_to(Path(root).resolve()).parts)))


@functools.lru_cache(maxsize=16_384)
def _package_of_folder(folder: str, src_root: str, root_package: str) -> str:
    """:func:`package_of` a module in *folder*: a repository has a few hundred folders and thousands of files."""
    return ".".join(filter(None, (root_package, *Path(folder).relative_to(src_root).parts)))


def module_of(path: Path, src_root: Path, root_package: str) -> str:
    pkg = package_of(path, src_root, root_package)
    return pkg if path.stem == "__init__" else f"{pkg}.{path.stem}"


def module_file(dotted: str, root: Path) -> Optional[Path]:
    """The file of the module *dotted* below the import root *root* (``pkg/mod.py`` or ``pkg/mod/__init__.py``), ``None`` when there is none."""
    base = root.joinpath(*dotted.split("."))
    return next((candidate for candidate in (base.with_suffix(".py"), base / "__init__.py") if candidate.is_file()), None)


def file_in_tree(dotted: str, root: Path) -> Optional[Path]:
    """The file of the module *dotted* when it belongs to the scanned tree: below *root*, below its ``src``, or *root* is the package itself."""
    bases = [root, root / "src", *([root.parent] if dotted.split(".")[0] == root.name else [])]
    return next((file for file in (module_file(dotted, base) for base in bases) if file is not None), None)


def _scope_roots(scope: ast.AST) -> "list[ast.AST]":
    """The statements (or the body expression of a lambda) that run in *scope*, last first so ``pop()`` walks in source order."""
    if isinstance(scope, ast.Lambda):
        return [scope.body]
    return list(scope.body)[::-1]  # type: ignore[attr-defined,no-any-return]


#: A comprehension runs in a scope of its own; only its first iterable is evaluated around it.
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
#: The capture patterns of a ``case``; Python 3.9 has none.
_CAPTURES = tuple(getattr(ast, name) for name in ("MatchAs", "MatchStar", "MatchMapping") if hasattr(ast, name))


_MAY_BIND = frozenset((ast.Assign, ast.NamedExpr, ast.AnnAssign, ast.AugAssign, ast.For, ast.AsyncFor, ast.With, ast.AsyncWith, ast.ExceptHandler, *_CAPTURES))


def _runs_in(scope: ast.AST, child: ast.AST, below: Optional[ast.AST]) -> bool:
    """Whether code in *child*, a child of *scope*, runs in the scope that *scope* opens (False when it opens none). *below* is the child of *child* it is
    in."""
    if isinstance(scope, ast.Lambda):
        return child is scope.body
    if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return any(child is stmt for stmt in scope.body)
    if isinstance(scope, _COMPREHENSIONS):
        return child is not scope.generators[0] or below is not scope.generators[0].iter
    return isinstance(scope, ast.Module)


def _scope_params(scope: ast.AST) -> "list[str]":
    if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        return []
    a = scope.args
    args = [*a.posonlyargs, *a.args, *a.kwonlyargs, *([a.vararg] if a.vararg else []), *([a.kwarg] if a.kwarg else [])]
    return [arg.arg for arg in args]


def _bound_targets(n: ast.AST) -> "list[tuple[ast.AST, Optional[ast.expr]]]":
    """``(target, assigned value or None)`` pairs the node *n* binds (assignment, loop, ``with``, walrus, ``except`` and ``case`` targets)."""
    if n.__class__ not in _MAY_BIND:
        return []
    if isinstance(n, (ast.Assign, ast.NamedExpr)):
        return list(assigned(n))
    if isinstance(n, ast.AnnAssign):
        return [(n.target, n.value)]
    if isinstance(n, (ast.AugAssign, ast.For, ast.AsyncFor)):
        return [(n.target, None)]
    if isinstance(n, (ast.With, ast.AsyncWith)):
        return [(item.optional_vars, None) for item in n.items if item.optional_vars is not None]
    name = getattr(n, "name", None) or getattr(n, "rest", None) if isinstance(n, (ast.ExceptHandler, *_CAPTURES)) else None
    return [(ast.Name(id=name, ctx=ast.Store()), None)] if name else []


def _target_names(target: ast.AST, value: "Optional[ast.expr]") -> "list[tuple[str, Optional[ast.expr]]]":
    """``(name, assigned value or None)`` for each name an assignment target binds (tuple and star targets carry no single value)."""
    if isinstance(target, ast.Name):
        return [(target.id, value)]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [pair for e in target.elts for pair in _target_names(e, None)]
    if isinstance(target, ast.Starred):
        return _target_names(target.value, None)
    return []


def _names_bound_by(n: ast.AST) -> "list[tuple[str, Optional[ast.expr]]]":
    """``(name, assigned value or None)`` for each name that *n* itself binds other than by an import."""
    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [(n.name, None)]
    return [pair for target, value in _bound_targets(n) for pair in _target_names(target, value)]


def _chain(node: ast.AST) -> "tuple[Optional[ast.Name], str]":
    """``(root name, ".attr.attr")`` of a ``Name``/``Attribute`` chain, or of the callee of a ``Call``; no root for anything else."""
    if isinstance(node, ast.Call):
        node = node.func  # one level only: the callee of `f()()` is a call result, not a name
    tail = ""
    while isinstance(node, ast.Attribute):
        tail = f".{node.attr}{tail}"
        node = node.value
    return (node if isinstance(node, ast.Name) else None), tail


class _Own(NamedTuple):
    """The bindings that stand in the body of one scope."""

    imports: "dict[str, tuple[str, ...]]"  # name -> targets
    others: "dict[str, list[Optional[ast.expr]]]"  # name -> assigned values, None for a binding that has no single value (a parameter, a loop)
    declared: "dict[str, type]"  # the names that live in a scope around this one -> ast.Global or ast.Nonlocal


def _is_none(value: "Optional[ast.expr]") -> bool:
    return isinstance(value, ast.Constant) and value.value is None


class ImportAliases:
    """``local name -> qualified dotted target`` for one module."""

    def __init__(self, mapping: Optional[dict[str, str]] = None, *, tree: Optional[ast.AST] = None, package: Optional[str] = None) -> None:
        self.mapping: dict[str, str] = dict(mapping or {})
        #: Every target of a name, in source order; ``mapping`` holds the last one.
        self._targets: "dict[str, tuple[str, ...]]" = {name: (target,) for name, target in self.mapping.items()}
        #: Set only by ``from_tree(..., scoped=True)``: resolution then follows Python's scoping for nodes of that tree. A weak reference: this table is
        #: kept in the memo of its tree, and a strong one would keep every tree it was asked about for the whole run.
        self._tree_ref = weakref.ref(tree) if tree is not None else None
        self._package = package
        self._owns: "dict[int, _Own]" = {}
        self._scans: "dict[int, tuple[dict[str, tuple[str, ...]], dict[str, list[Optional[ast.expr]]]]]" = {}
        self._bound: "dict[tuple[int, str], Optional[tuple[str, ...]]]" = {}
        self._chains: "dict[int, Optional[list[ast.AST]]]" = {}  # a chain depends only on the tree: computed once per node, the tree itself left out
        self._from_inside: "Optional[dict[int, dict[tuple[str, ast.AST], None]]]" = None
        self._answers: "dict[int, tuple[str, ...]]" = {}  # id of a name of the tree -> its targets

    @classmethod
    def from_tree(cls, tree: ast.AST, *, package: Optional[str] = None, scoped: bool = False) -> "ImportAliases":
        """Collect every import in *tree*. *package* (the module's own package) resolves relative imports;
        without it a relative import is recorded with its leading dots (``.sub.x``) so it stays matchable.

        ``scoped=True`` makes :meth:`qualified_name` follow Python's scoping for nodes of *tree*: an import binds only the
        scope it is written in (or the one that a ``global`` or ``nonlocal`` beside it names), and a parameter or a non-import assignment of the same name
        in a nearer scope SHADOWS the import (the name then resolves to ``None``, unless it is a one-hop alias such as ``p = pickle``). The flat default
        errs toward finding (a stray import anywhere binds the name everywhere) and is kept for existing callers."""
        def build() -> "ImportAliases":
            targets = cls._collect(nodes_of(tree, ast.Import, ast.ImportFrom), package)
            out = cls({name: found[-1] for name, found in targets.items()}, tree=tree if scoped else None, package=package)
            out._targets = targets
            return out

        return tree_memo(tree, ("ImportAliases.from_tree", package, scoped), build)

    @staticmethod
    def _collect(imports: "list[ast.AST]", package: Optional[str]) -> "dict[str, tuple[str, ...]]":
        out: "dict[str, tuple[str, ...]]" = {}

        def bind(name: str, target: str) -> None:
            out[name] = (*(known for known in out.get(name, ()) if known != target), target)

        for node in imports:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    head = alias.name.split(".", 1)[0]
                    bind(alias.asname or head, alias.name if alias.asname else head)  # `import a.b.c` binds `a`; the attribute chain supplies `.b.c`
            elif isinstance(node, ast.ImportFrom):
                base = resolve_relative(node.module, node.level, package)
                if base is None:
                    base = "." * node.level + (node.module or "")
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    sep = "" if base.endswith(".") or not base else "."
                    bind(alias.asname or alias.name, f"{base}{sep}{alias.name}")
        return out

    def qualified_name(self, node: ast.AST) -> Optional[str]:
        """Dotted target of a ``Name``/``Attribute`` chain (``il.reload`` -> ``importlib.reload``); for a ``Call``, of
        its callee. ``None`` for anything else (a subscript, a call result in the middle of the chain, ...)."""
        root, tail = _chain(node)
        if root is None:
            return None
        if self._tree_ref is None:
            return self.mapping.get(root.id, root.id) + tail
        heads = self._resolved(root)
        return heads[-1] + tail if heads else None

    def called(self, node: ast.AST) -> Optional[str]:
        """The last name of a callee (or of its ``Call``) as the module it comes from spells it: ``_njit`` is ``njit`` after
        ``from numba import njit as _njit``, ``np.sort`` is ``sort``. ``None`` for a subscript or a call result.

        For a text, and for a name that is looked up where it is defined. A rule that knows a function by its name asks :meth:`is_called`: a file can
        import a wrapper of its own under that name. The name a function has in THIS file is ``call_names.func_name``."""
        func = node.func if isinstance(node, ast.Call) else node
        if isinstance(func, ast.Name):
            return self.mapping.get(func.id, func.id).rpartition(".")[2]
        return func.attr if isinstance(func, ast.Attribute) else None

    def called_names(self, node: ast.AST) -> "tuple[str, ...]":
        """Every last name a callee (or its ``Call``) goes by: the one in this file, then the one in each module that it can come from. Empty for a
        subscript or a call result."""
        func = node.func if isinstance(node, ast.Call) else node
        if isinstance(func, ast.Name):
            return (func.id, *(target.rpartition(".")[2] for target in self._targets.get(func.id, ())))
        return (func.attr,) if isinstance(func, ast.Attribute) else ()

    def defined_names(self, node: ast.AST) -> "tuple[str, ...]":
        """The last name of a callee (or its ``Call``) in each module that it can come from; its own name when no import binds it. For a look-up among
        functions that are known by the name of their ``def``."""
        names = self.called_names(node)
        return names[1:] or names

    def is_called(self, node: ast.AST, known: "Union[str, Collection[str]]") -> bool:
        """Whether a callee (or its ``Call``) goes by a *known* name, here or in a module that it can come from.

        ``_njit`` is ``njit`` after ``from numba import njit as _njit``, and ``njit`` is one after ``from ._jit import cached_njit as njit`` and after
        ``try: from numba import njit`` / ``except ImportError: from ._compat import noop as njit``."""
        names = (known,) if isinstance(known, str) else known
        return any(name in names for name in self.called_names(node))

    def qualified_names(self, node: ast.AST) -> "tuple[str, ...]":
        """Every dotted target the chain can have, in source order: more than one when the name is imported more than once where it is bound.
        Empty where :meth:`qualified_name` gives ``None``."""
        root, tail = _chain(node)
        if root is None:
            return ()
        heads = self._resolved(root) if self._tree_ref is not None else self._targets.get(root.id, (root.id,))
        return tuple([head + tail for head in heads]) if tail else heads

    # ---- scope-aware resolution (opt-in, see from_tree(scoped=True)) ------------------------------------------------

    def _tree(self) -> Optional[ast.AST]:
        """The tree of scoped aliases, ``None`` for flat ones. A freed tree is an error: without it the names would resolve the flat way, unnoticed."""
        tree = self._tree_ref() if self._tree_ref is not None else None
        if tree is None and self._tree_ref is not None:
            raise ReferenceError("the tree of these scoped aliases is gone: hold it for as long as its names are resolved")
        return tree

    def _enclosing_scopes(self, node: ast.AST) -> "Optional[list[ast.AST]]":
        """Scopes whose body holds *node*, innermost first, ending with the module; ``None`` when *node* is not in the tree."""
        tree = self._tree()
        if tree is None or node is tree:
            return None
        key = id(node)
        if key not in self._chains:
            self._chains[key] = self._enclosing_chain(node, parent_map(tree))  # type: ignore[arg-type]  # any AST root works: built from its descendants
        inner = self._chains[key]
        if inner is None:
            return None
        return [*inner, tree] if isinstance(tree, ast.Module) else inner

    @staticmethod
    def _enclosing_chain(node: ast.AST, parents: "dict[int, Optional[ast.AST]]") -> "Optional[list[ast.AST]]":
        """:meth:`_enclosing_scopes` without the module at the end.

        A decorator, default or annotation belongs to the scope AROUND the function, a body statement to the function."""
        if id(node) not in parents:
            return None
        chain: "list[ast.AST]" = []
        below: Optional[ast.AST] = None
        child: ast.AST = node
        cur = parents[id(node)]
        while cur is not None:
            if _runs_in(cur, child, below):
                chain.append(cur)
            below, child, cur = child, cur, parents[id(cur)]
        return chain

    def _visible_scopes(self, name: ast.Name) -> "Iterator[ast.AST]":
        """The scopes in which Python looks *name* up, innermost first; none for a name of another tree."""
        scopes = self._enclosing_scopes(name) or []
        for i, scope in enumerate(scopes):
            if i and isinstance(scope, ast.ClassDef):  # a class body is invisible to the functions written inside it
                continue
            yield scope
            if self._own(scope).declared.get(name.id) is ast.Global:
                if isinstance(scopes[-1], ast.Module):
                    yield scopes[-1]
                return

    def _own(self, scope: ast.AST) -> _Own:
        if id(scope) not in self._owns:
            self._owns[id(scope)] = self._read_scope(scope)
        return self._owns[id(scope)]

    def _read_scope(self, scope: ast.AST) -> _Own:
        """What stands in *scope*'s own body."""
        import_statements: "list[ast.AST]" = []
        others: "dict[str, list[Optional[ast.expr]]]" = {}
        declared: "dict[str, type]" = {}
        if isinstance(scope, _COMPREHENSIONS):  # it binds its loop targets and nothing else: a walrus inside binds in the function around it
            return _Own({}, {name: [None] for generator in scope.generators for name, _ in _target_names(generator.target, None)}, {})
        for arg in _scope_params(scope):
            others.setdefault(arg, []).append(None)
        stack: "list[ast.AST]" = _scope_roots(scope)
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                import_statements.append(n)
            elif isinstance(n, (ast.Global, ast.Nonlocal)) and not isinstance(scope, ast.Module):  # in the module itself it changes nothing
                declared.update(dict.fromkeys(n.names, type(n)))
            for name, bound in _names_bound_by(n):
                others.setdefault(name, []).append(bound)
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):  # their bodies are scopes of their own
                stack.extend(reversed(child_nodes(n)))
        return _Own(self._collect(import_statements, self._package), others, declared)

    def _bound_from_inside(self) -> "dict[int, dict[tuple[str, ast.AST], None]]":
        """For each scope the names that a function below it may bind there, with that function: it says ``global torch`` or ``nonlocal torch``."""
        if self._from_inside is None:
            tree = self._tree()
            found: "dict[int, dict[tuple[str, ast.AST], None]]" = {}
            for statement in nodes_of(tree, ast.Global, ast.Nonlocal) if tree is not None else []:
                scopes = self._enclosing_scopes(statement) or []
                for name in statement.names if len(scopes) > 1 else []:
                    home = self._home_of(name, isinstance(statement, ast.Global), scopes[1:])
                    if home is not None:
                        found.setdefault(id(home), {})[name, scopes[0]] = None
            self._from_inside = found
        return self._from_inside

    def _home_of(self, name: str, is_global: bool, around: "list[ast.AST]") -> Optional[ast.AST]:
        """The scope of *around*, innermost first, that holds a *name* declared in a function inside it: the module, or the nearest function that binds it."""
        if is_global:
            return around[-1] if isinstance(around[-1], ast.Module) else None
        functions = [scope for scope in around if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))]
        owns = ((scope, self._own(scope)) for scope in functions)
        return next((scope for scope, own in owns if (name in own.imports or name in own.others) and name not in own.declared), None)

    def _scanned(self, scope: ast.AST) -> "tuple[dict[str, tuple[str, ...]], dict[str, list[Optional[ast.expr]]]]":
        """``(imports, other bindings)`` of the names that live in *scope*: name -> targets for imports, name -> assigned values for the rest. What a function
        inside it binds here by ``global`` or ``nonlocal`` belongs to them, and what *scope* itself declares so does not."""
        if id(scope) not in self._scans:
            own = self._own(scope)
            imports = {name: targets for name, targets in own.imports.items() if name not in own.declared}
            others = {name: list(values) for name, values in own.others.items() if name not in own.declared}
            for name, inner in self._bound_from_inside().get(id(scope), ()):
                there = self._own(inner)
                if name in there.imports:
                    imports[name] = tuple(dict.fromkeys((*imports.get(name, ()), *there.imports[name])))
                if name in there.others:
                    others.setdefault(name, []).extend(there.others[name])
            self._scans[id(scope)] = (imports, others)
        return self._scans[id(scope)]

    def _targets_in(self, scope: ast.AST, name: str) -> "Optional[tuple[str, ...]]":
        """The qualified targets of *name* as *scope* binds it: no target for a binding that shadows and cannot be followed, ``None`` when there is none."""
        key = (id(scope), name)
        if key not in self._bound:
            imports, others = self._scanned(scope)
            values = others.get(name, [])
            # An import beats a plain rebind (`try: import x` / `except: x = None`). This is also the answer while an alias is looked up: `a = b`, `b = a` ends.
            self._bound[key] = imports.get(name, () if values else None)
            known = [value for value in values if not _is_none(value)]  # `p = None` keeps the place until a function sets `p`
            if name not in imports and len(known) == 1 and isinstance(known[0], (ast.Name, ast.Attribute)):
                self._bound[key] = self._alias_of(known[0], name)
        return self._bound[key]

    def _alias_of(self, value: ast.expr, own_name: str) -> "tuple[str, ...]":
        """One-hop alias: ``p = pickle`` / ``L = pickle.loads`` resolve to what the right-hand side resolves to."""
        root, tail = _chain(value)
        return () if root is None or root.id == own_name else tuple([head + tail for head in self._resolve_scoped(root)])

    def _resolved(self, name: ast.Name) -> "tuple[str, ...]":
        """:meth:`_resolve_scoped`, remembered: dozens of gates ask about the same callees. Not for a look-up inside another one, which can be half done."""
        key = id(name)
        known = self._answers.get(key)
        if known is None:
            known = self._resolve_scoped(name)
            if self._chains.get(key) is not None:  # a node of this tree: the id of any other one can be given out again
                self._answers[key] = known
        return known

    def _resolve_scoped(self, name: ast.Name) -> "tuple[str, ...]":
        if self._enclosing_scopes(name) is None:
            return self._targets.get(name.id, (name.id,))
        for scope in self._visible_scopes(name):
            bound = self._targets_in(scope, name.id)
            if bound is not None:
                return bound
        return (name.id,)  # bound nowhere: a builtin (or a name from `import *`), spelled as itself

    def value_of(self, name: ast.Name) -> Optional[ast.expr]:
        """The expression that *name* holds where it is read: ``5`` for ``wait`` below ``wait = 5``. Only for ``scoped=True``.

        ``None`` when the name is bound in more than one place (a function that declares it ``global`` and assigns it is one), by an import, a loop, a
        parameter or the like."""
        for scope in self._visible_scopes(name):
            imports, others = self._scanned(scope)
            if name.id in imports or name.id in others:
                values = [] if name.id in imports else others[name.id]
                return values[0] if len(values) == 1 else None
        return None

    def is_imported(self, local_name: str) -> bool:
        return local_name in self.mapping

    def __contains__(self, local_name: object) -> bool:
        return local_name in self.mapping

    def __repr__(self) -> str:
        return f"ImportAliases({self.mapping!r})"
