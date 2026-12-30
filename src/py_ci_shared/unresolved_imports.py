"""Every ``from X import Y`` must name something X actually defines.

A name that no longer exists behind a `from` import is invisible until the importing module is loaded.
Two shapes, both seen in production repos:

* **At module scope** the failure is an ImportError at COLLECTION. Under `pytest-split` every shard collects
  the whole tree, so ONE missing name fails every shard rather than the single shard that owns the test --
  observed as 39 of 40 shards red on a single removed helper.
* **Inside a function** the failure waits until that branch runs. A `from ..linear_model import X` sitting in
  the `if self.regressor is None:` branch of a public estimator's `fit` broke the DOCUMENTED DEFAULT while
  every test that passed an explicit regressor stayed green.

Resolution is static: the target module is parsed, never imported, so a scan costs no side effects and works
on modules whose imports are expensive or hardware-dependent. That also means a name created dynamically --
by `exec`, by a registry, by a module-level `globals()[...] = ...` facade, by a write to `sys.modules[__name__]`, or
re-exported through a `__getattr__` -- is invisible to the parse and must not be reported. Such modules are detected and skipped,
with the skip recorded so a reader can tell "checked and clean" from "not checked".
"""

from __future__ import annotations

import ast
import functools
from ._core.corpus import _prefix_relative
from ._core.packed import LateDict
from ._core.ast_try import TRY_NODES
from ._core.unparse import unparse_stable
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, NamedTuple, Optional, cast

from ._core import DEFAULT_EXCLUDE, ImportAliases, ParsedFile, ScanResult, SourceError, child_nodes, iter_files, nodes_of, parse_source, tree_memo
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.node_index import tree_cached
from ._core.node_index import walk as _fast_walk
from ._core.shared_helpers import argument, stored_targets, value_behind
from ._core.source import resolve_cached
from ._core.vocabulary import IMPORT_ERRORS
from ._core.shared_helpers import identifiers_in

__all__ = [
    "ModuleIndex",
    "assert_all_from_imports_resolve",
    "find_unresolved_from_imports",
]

_IMPORT_ERRORS = IMPORT_ERRORS
_BROAD_ERRORS = frozenset({"Exception", "BaseException"})
#: Calls that assert a failure of what stands in their ``with`` block or in the function they are given.
_ASSERTS_FAILURE = frozenset({"raises", "assertRaises", "assertRaisesRegex"})


def _module_level_nodes(body: "list[ast.stmt]") -> Iterator[ast.AST]:
    """Every node in the MODULE scope: module statements and compound-statement bodies, never the inside of a
    ``def``/``lambda``/``class`` body (their decorators, defaults and bases are module-scope expressions)."""
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            stack.extend([*node.decorator_list, *node.args.defaults])
            continue
        if isinstance(node, ast.ClassDef):
            stack.extend([*node.decorator_list, *node.bases, *(k.value for k in node.keywords)])
            continue
        if isinstance(node, ast.Lambda):
            continue
        stack.extend(child_nodes(node))


def _module_scope_nodes(tree: ast.Module) -> "list[ast.AST]":
    """:func:`_module_level_nodes` of *tree* as a list, built once per tree: the dynamic-module test, the star-import sources and the bound names each walked it again."""
    return tree_memo(tree, "unresolved_imports.module_scope_nodes", lambda: list(_module_level_nodes(tree.body)))


@tree_cached
def _is_dynamic_module(tree: ast.Module) -> bool:
    """Does the module build names at import time in a way a parse cannot see? A module-level ``__getattr__`` (a ``def``, an import, or
    ``__getattr__, __dir__, __all__ = lazy.attach(...)``), a write into ``globals()``, ``vars()`` or ``locals()`` outside a function, an ``exec`` at import
    time, or a write to ``sys.modules[__name__]`` or to an attribute of it. A class's ``__getattr__`` method is not one."""
    if "__getattr__" in _module_names(tree):
        return True
    for node in _module_scope_nodes(tree):
        if node.__class__ is ast.Call:
            if _is_dynamic_call(node, tree):  # type: ignore[arg-type]
                return True
        else:
            for target in stored_targets(node):
                if target.__class__ is not ast.Name and _is_unseen_name(target, tree):
                    return True
    return False


def _is_unseen_name(target: ast.expr, tree: ast.Module) -> bool:
    """``globals()[...]``, ``sys.modules[__name__]`` and ``sys.modules[__name__].NAME`` as the target of an assignment."""
    if isinstance(target, ast.Subscript):
        return _is_namespace(target.value, tree) or _is_this_module(target, tree)
    return isinstance(target, ast.Attribute) and _is_this_module(target.value, tree)


def _is_namespace(node: ast.expr, tree: ast.Module) -> bool:
    """The names of this module as a dict: ``globals()``, ``vars()``, ``locals()``, ``vars(m)`` and ``m.__dict__`` of the module itself, or a name for one."""
    node = value_behind(node, tree)
    if isinstance(node, ast.Attribute):
        return node.attr == "__dict__" and _is_this_module(node.value, tree)
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
        return False
    return node.func.id in ("globals", "vars", "locals") and all(_is_this_module(arg, tree) for arg in node.args)


def _is_this_module(node: ast.expr, tree: ast.Module) -> bool:
    """``sys.modules[__name__]`` or ``import_module(__name__)``, also behind a name."""
    node = value_behind(node, tree)
    if isinstance(node, ast.Subscript):
        key: "ast.expr | None" = node.slice if getattr(node.value, "attr", getattr(node.value, "id", "")) == "modules" else None
    else:
        key = argument(node, 0, "name") if isinstance(node, ast.Call) and ImportAliases.from_tree(tree).is_called(node, "import_module") else None
    return isinstance(key, ast.Name) and key.id == "__name__"


def _is_dynamic_call(node: ast.Call, tree: ast.Module) -> bool:
    """``exec(...)``, ``globals().update(...)``, ``vars().setdefault(...)``, ``setattr(sys.modules[...], ...)`` and ``setattr`` on a name for this module."""
    func = node.func
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
    if name == "exec":
        return True
    if name in ("update", "setdefault"):
        return isinstance(func, ast.Attribute) and _is_namespace(func.value, tree)
    return bool(name == "setattr" and node.args and ("sys.modules" in unparse_stable(node.args[0]) or _is_this_module(node.args[0], tree)))


class _Star(NamedTuple):
    """The source of one ``from X import *`` as it is written."""

    level: int
    module: "str | None"


def _star_imports(tree: ast.Module) -> "list[_Star]":
    """The source of every module-level ``from X import *``."""
    return [
        _Star(node.level, node.module)
        for node in _module_scope_nodes(tree)
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names)
    ]


def _literal_dunder_all(tree: ast.Module) -> set[str] | None:
    """The names of a module's ``__all__`` when it is one plain list/tuple of string literals; None otherwise (absent, built up with
    ``+=``/``.extend``, or computed), in which case a star import is read as every public name."""
    found: set[str] | None = None
    for node in tree.body:
        if isinstance(node, (ast.AugAssign, ast.AnnAssign)) and getattr(node.target, "id", "") == "__all__":
            if isinstance(node, ast.AugAssign):
                return None
            node_value = node.value
        elif isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "__all__" for t in node.targets):
            node_value = node.value
        else:
            continue
        if isinstance(node_value, (ast.List, ast.Tuple)) and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node_value.elts):
            found = {e.value for e in node_value.elts}  # type: ignore[attr-defined]
        else:
            return None
    return found


class _FileNames(NamedTuple):
    """What the index keeps of one file."""

    dynamic: bool
    names: "set[str]"
    stars: "list[_Star]"
    literal_all: "set[str] | None"


def _file_names(tree: ast.Module) -> _FileNames:
    """It does not ask what the module is called: that hangs on the list of all files, and one new file would have every file read again."""
    return _FileNames(
        _is_dynamic_module(tree),
        set(_module_names(tree)),  # a copy: the memoised set is shared by every reader of this unchanged tree
        _star_imports(tree),
        _literal_dunder_all(tree),
    )


class ModuleIndex:
    """Maps a dotted module name to the set of top-level names it binds, by parsing only."""

    def __init__(self, roots: Sequence[Path], package_roots: Sequence[Path] | None = None) -> None:
        self._names: dict[str, set[str]] = {}
        self._dynamic: set[str] = set()
        self._packages: set[str] = set()
        #: per module: the resolved dotted source of each ``from X import *`` (None when it cannot be resolved), and a literal ``__all__``
        self._star_sources: dict[str, list[str | None]] = {}
        self._literal_all: dict[str, set[str]] = {}
        self._package_roots = [Path(p) for p in (package_roots or roots)]
        self._dotted_names: dict[Path, Optional[str]] = {}
        self.real: dict[Path, Path] = {}  # each file whose dotted name was asked, resolved
        self._resolved_roots: Optional[list[Path]] = None  # resolved once, not once per file and root
        #: ``(path, "line: kind: message")`` for every file under the roots that could not be read or parsed. Its
        #: module is known to exist but its names are not, so imports from it are not judged.
        self.unparsed: list[tuple[Path, str]] = []
        for root in roots:
            for path in iter_files(Path(root), ("*.py",), exclude=DEFAULT_EXCLUDE):
                self._index_file(path)
        self._complete()

    def _complete(self) -> None:
        """What can be told only once every file is in: the names that star imports bring, and the submodules of each package."""
        self._resolve_star_imports()

        # A package's SUBMODULES are importable names too: `from a.b import c` is valid whenever a/b/c.py
        # exists, even though b/__init__.py binds no name `c`. Without this every subpackage facade reads
        # as thousands of undefined names. Parents are registered on the way, which also covers IMPLICIT
        # NAMESPACE packages -- a directory with no __init__.py is importable since 3.3, and treating one
        # as absent reports every module under it as missing.
        for dotted in list(self._names):
            parts = dotted.split(".")
            for depth in range(len(parts) - 1, 0, -1):
                parent = ".".join(parts[:depth])
                self._names.setdefault(parent, set()).add(parts[depth])

    def _index_file(self, path: Path) -> None:
        """Record the names, star imports and literal ``__all__`` of one file under the roots."""
        dotted = self._dotted(path)
        if dotted is None:
            return
        try:
            _, tree = parse_source(path)
        except SourceError as exc:
            self._add_unparsed(path, dotted, f"{(exc.line if exc.line is not None else 1)}: {exc.kind}: {exc.message}")
            return
        self._add(path, dotted, _file_names(tree))

    def _add_unparsed(self, path: Path, dotted: str, detail: str) -> None:
        if path.name == "__init__.py":
            self._packages.add(dotted)
        self.unparsed.append((path, detail))
        self._dynamic.add(dotted)
        self._names.setdefault(dotted, set())

    def _add(self, path: Path, dotted: str, found: "_FileNames") -> None:
        if path.name == "__init__.py":
            self._packages.add(dotted)
        if found.dynamic:
            self._dynamic.add(dotted)
        # A COPY: the submodule pass of :meth:`_complete` adds to it.
        self._names[dotted] = set(found.names)
        if found.stars:
            is_package = path.name == "__init__.py"
            self._star_sources[dotted] = [_resolve_relative(dotted, star, is_package=is_package) for star in found.stars]
        if found.literal_all is not None:
            self._literal_all[dotted] = found.literal_all

    def _exported_by_star(self, dotted: str) -> set[str] | None:
        """What ``from dotted import *`` binds: the literal ``__all__`` when there is one, else every public name; None while the
        module's own surface is still unknown (a dynamic module, or one that star-imports something unresolved)."""
        if dotted in self._dynamic or "*" in self._names.get(dotted, ()):
            return None
        literal = self._literal_all.get(dotted)
        return set(literal) if literal is not None else {n for n in self._names[dotted] if not n.startswith("_")}

    def _resolve_star_imports(self) -> None:
        """Replace each ``*`` marker by the names the star-imported module really exports, chains included.

        A source outside the parsed roots (numpy, a stdlib module) stays unresolved and keeps the marker, so a module that
        re-exports one is still not judged; one fixpoint pass per chain link resolves ``a`` star-importing ``b`` star-importing ``c``.
        """
        pending = {m: list(src) for m, src in self._star_sources.items() if "*" in self._names.get(m, ())}
        for _ in range(len(pending) + 1):
            progressed = False
            for module, sources in list(pending.items()):
                resolved: set[str] = set()
                for source in sources:
                    exported = self._exported_by_star(source) if source is not None and source in self._names else None
                    if exported is None:
                        break
                    resolved |= exported
                else:
                    self._names[module] = (self._names[module] - {"*"}) | resolved
                    del pending[module]
                    progressed = True
            if not progressed:
                break

    def _dotted(self, path: Path) -> str | None:
        """The dotted module name for a file, relative to whichever package root contains it."""
        if path not in self._dotted_names:
            self._dotted_names[path] = self._name_below_a_root(path)
        return self._dotted_names[path]

    def _name_below_a_root(self, path: Path) -> str | None:
        if self._resolved_roots is None:
            self._resolved_roots = [Path(base).resolve() for base in self._package_roots]
        resolved: Optional[Path] = None
        for base in self._resolved_roots:
            if resolved is None:
                resolved = self.real[path] = resolve_cached(path)  # the file is resolved on first use, so a run with no roots makes no call
            quick = _prefix_relative(str(resolved), str(base))
            if quick is None and not resolved.is_relative_to(base):
                continue
            parts = quick.split("/") if quick is not None else list(resolved.relative_to(base).parts)
            if parts[-1] == "__init__.py":
                parts = parts[:-1]
            else:
                parts[-1] = parts[-1][: -len(".py")]
            return ".".join(parts) if parts else None
        return None

    def knows(self, dotted: str) -> bool:
        """True when this module was parsed and can be resolved against."""
        return dotted in self._names

    def is_package(self, dotted: str) -> bool:
        """True when the dotted name is a package (its file is an ``__init__.py``)."""
        return dotted in self._packages

    def is_dynamic(self, dotted: str) -> bool:
        """True when the module builds names at runtime (or could not be parsed), so its full surface is unknown."""
        return dotted in self._dynamic

    def names(self, dotted: str) -> set[str]:
        """Top-level names bound by the module."""
        return self._names.get(dotted, set())


def _assigned_names(target: ast.AST) -> set[str]:
    """Every name an assignment target binds, including tuple/list unpacking.

    `a, b, c = factory(...)` is a common way to publish a family of related callables, and reading only
    bare-Name targets reports every one of them as undefined in the module that imports them.
    """
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        out: set[str] = set()
        for element in target.elts:
            out |= _assigned_names(element)
        return out
    if isinstance(target, ast.Starred):
        return _assigned_names(target.value)
    return set()


def _names_bound_by(node: ast.AST) -> set[str]:
    """Names a SINGLE node binds in the scope it runs in. Shared by the top level and by conditional bodies.

    A version guard or an ImportError fallback binds names exactly as the top level does, so the two were
    originally written twice; one function keeps them from drifting apart.
    """
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, ast.Assign):
        out: set[str] = set()
        for target in node.targets:
            out |= _assigned_names(target)
        return out
    if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr, ast.For, ast.AsyncFor)):
        return _assigned_names(node.target)
    if isinstance(node, ast.withitem) and node.optional_vars is not None:
        return _assigned_names(node.optional_vars)
    if isinstance(node, ast.ExceptHandler) and node.name:
        return {node.name}
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return _import_bound_names(node)
    return _pattern_bound_names(node)


def _pattern_bound_names(node: ast.AST) -> set[str]:
    """Names bound by ``type`` aliases and ``match`` patterns; matched by class name so Python 3.9-3.11 still import this."""
    if type(node).__name__ == "TypeAlias":  # `type X = ...`, Python 3.12+
        return _assigned_names(node.name)  # type: ignore[attr-defined]
    if type(node).__name__ in ("MatchAs", "MatchStar") and getattr(node, "name", None):
        return {node.name}  # type: ignore[attr-defined]
    if type(node).__name__ == "MatchMapping" and getattr(node, "rest", None):
        return {node.rest}  # type: ignore[attr-defined]
    return set()


def _import_bound_names(node: ast.Import | ast.ImportFrom) -> set[str]:
    """Names an ``import`` / ``from ... import`` statement binds."""
    if isinstance(node, ast.Import):
        return {alias.asname or alias.name.split(".")[0] for alias in node.names}
    if isinstance(node, ast.ImportFrom):
        # A star import republishes an unknown set; mark the module unresolvable rather than reporting
        # every consumer of a name it may well provide.
        return {"*" if alias.name == "*" else (alias.asname or alias.name) for alias in node.names}
    return set()


def _module_names(tree: ast.Module) -> set[str]:
    """:func:`_bound_names` of *tree*, collected once per tree. The set is shared, so nobody changes it."""
    return tree_memo(tree, "unresolved_imports._bound_names", lambda: _bound_names(tree))


def _bound_names(tree: ast.Module) -> set[str]:
    """Every top-level name a module binds: module statements, version guards and import fallbacks, ``with``/``for``/
    walrus/``match`` targets and ``type`` aliases at import time, and names a function declares ``global``. Locals of
    a function or class body defined under a guard are NOT module names."""
    out: set[str] = set()
    for node in _module_scope_nodes(tree):
        out |= _names_bound_by(node)
    for node in nodes_of(tree, ast.Global):
        out.update(node.names)  # type: ignore[attr-defined]
    return out


def _resolve_relative(importing: str, node: "ast.ImportFrom | _Import | _Star", *, is_package: bool) -> str | None:
    """The absolute dotted target of a possibly-relative ImportFrom, or None if it escapes the tree.

    `level=1` means "the package this module lives in". For a package's own ``__init__`` that IS the
    package; for a plain module it is the parent, so the module's own leaf has to come off first --
    otherwise `from .post import X` inside `pkg/mod.py` resolves to `pkg.mod.post` and every relative
    import in the tree reads as a missing module.
    """
    if not node.level:
        return node.module
    parts = importing.split(".")
    if not is_package:
        parts = parts[:-1]
    up = node.level - 1
    if up:
        if len(parts) <= up:
            return None
        parts = parts[: len(parts) - up]
    return ".".join([*parts, node.module]) if node.module else ".".join(parts)


def _under_prefix(target: str, prefixes: "tuple[str, ...]") -> bool:
    """*target* is one of *prefixes* or a module below one: ``pkg`` covers ``pkg.a``, never ``pkg_other``."""
    return target in prefixes or target.startswith(_with_a_dot(prefixes))


@functools.lru_cache(maxsize=64)
def _with_a_dot(prefixes: "tuple[str, ...]") -> "tuple[str, ...]":
    return tuple(prefix.rstrip(".") + "." for prefix in prefixes)


class _Import(NamedTuple):
    """One ``from X import Y`` of a scanned file."""

    lineno: int
    level: int
    module: "str | None"
    names: "list[str]"
    guarded: bool  # the surrounding code handles or asserts that it fails
    at_module_scope: bool


def _imports_of(parsed: ParsedFile) -> "list[_Import]":
    imports = cast("list[ast.ImportFrom]", nodes_of(parsed.tree, ast.ImportFrom))
    if not imports:
        return []
    guarded = _guarded_import_ids(parsed.tree)
    return [
        _Import(node.lineno, node.level, node.module, [a.name for a in node.names], id(node) in guarded, _at_module_scope(parsed.tree, node))
        for node in imports
    ]


def _judge_import(path: Path, node: _Import, index: "ModuleIndex", importing: str, prefixes: "tuple[str, ...]") -> str | None:
    """One `from X import Y`, judged. Returns a problem line or None."""
    target = _resolve_relative(importing, node, is_package=index.is_package(importing)) if node.level else node.module
    if not target or not _under_prefix(target, prefixes):
        return None
    if node.guarded:
        return None
    if not index.knows(target):
        # Inside the package but never parsed: `from pkg.does_not_exist import X` is the defect hunted here.
        return f"{path.as_posix()}:{node.lineno}: module '{target}' does not exist"
    if index.is_dynamic(target) or "*" in index.names(target):
        return None
    available = index.names(target)
    missing = [name for name in node.names if name != "*" and name not in available]
    if not missing:
        return None
    scope = "module scope" if node.at_module_scope else "inside a function"
    return f"{path.as_posix()}:{node.lineno}: '{target}' does not define " + ", ".join(f"'{m}'" for m in missing) + f" ({scope})"


def _scan_check(
    scan_roots: Sequence[Path],
    index: ModuleIndex,
    prefixes: "tuple[str, ...]",
    report: "Callable[[list[str], int], Any]",
    *,
    allow_unparsed: bool = False,
) -> FileCheck:
    """The check over the files under *scan_roots*; ``report`` gets the problems and the parsed file count. *index* is complete by the time it is asked."""
    listed = [path for root in scan_roots for path in iter_files(Path(root), ("*.py",), exclude=DEFAULT_EXCLUDE)]
    imports: "LateDict[Path, list[_Import]]" = LateDict()

    def visit(parsed: ParsedFile) -> None:
        imports[resolve_cached(parsed.path)] = _imports_of(parsed)

    def finish(scan: ScanResult) -> Any:
        unparsed = {resolve_cached(problem.path): problem for problem in scan.unparsed}
        problems: list[str] = []
        parsed_count = 0
        seen_unparsed: set[str] = set()
        for path in listed:
            importing = index._dotted(path) or ""
            resolved = index.real.get(path) or resolve_cached(path)
            if resolved in unparsed:
                if allow_unparsed:
                    continue
                problem = unparsed[resolved]
                seen_unparsed.add(str(resolved))
                problems.append(f"{path.as_posix()}:{(problem.line if problem.line is not None else 1)}: {problem.kind}: {problem.message}")
                continue
            parsed_count += 1
            for node in imports[resolved]:
                found = _judge_import(path, node, index, importing, prefixes)
                if found:
                    problems.append(found)
        for path, detail in index.unparsed:
            if not allow_unparsed and str(resolve_cached(path)) not in seen_unparsed:
                problems.append(f"{path.as_posix()}:{detail}")
        return report(problems, parsed_count)

    return FileCheck(listed, visit, finish, min_files=0)


def _find_check(scan_roots: Sequence[Path], index: ModuleIndex, *, resolvable_prefixes: Iterable[str]) -> FileCheck:
    return _scan_check(scan_roots, index, tuple(resolvable_prefixes), lambda problems, _: problems)


def _index_check(index: ModuleIndex, roots: Sequence[Path]) -> FileCheck:
    """The check that fills *index* with the files under *roots*, as its constructor does."""
    listed = [(path, index._dotted(path)) for root in roots for path in iter_files(Path(root), ("*.py",), exclude=DEFAULT_EXCLUDE)]
    found: "LateDict[Path, _FileNames]" = LateDict()

    def visit(parsed: ParsedFile) -> None:
        found[resolve_cached(parsed.path)] = _file_names(parsed.tree)

    def finish(scan: ScanResult) -> None:
        unparsed = {resolve_cached(problem.path): problem for problem in scan.unparsed}
        for path, dotted in listed:
            if dotted is None:
                continue
            resolved = index.real.get(path) or resolve_cached(path)
            if resolved in unparsed:
                problem = unparsed[resolved]
                index._add_unparsed(path, dotted, f"{(problem.line if problem.line is not None else 1)}: {problem.kind}: {problem.message}")
            else:
                index._add(path, dotted, found[resolved])
        index._complete()

    return FileCheck([path for path, dotted in listed if dotted is not None], visit, finish, min_files=0)


@checked_per_file(_find_check)
def find_unresolved_from_imports(
    scan_roots: Sequence[Path],
    index: ModuleIndex,
    *,
    resolvable_prefixes: Iterable[str],
) -> list[str]:
    """Every `from X import Y` under ``scan_roots`` where X is known and does not bind Y.

    Only imports whose target is one of ``resolvable_prefixes`` or below one (dotted boundary) are judged -- a
    third-party target is not in the index and its absence proves nothing. A file under the scan roots or in the
    index that cannot be read or parsed is reported as ``<path>:<line>: unparsable: ...``: its imports, or its
    names, are unknown.
    """
    return run_check(_find_check(scan_roots, index, resolvable_prefixes=resolvable_prefixes))


def _handler_expects_import_failure(handler: ast.ExceptHandler) -> bool:
    return handler.type is None or bool(identifiers_in(handler.type) & (_IMPORT_ERRORS | _BROAD_ERRORS))


def _expected_errors(call: ast.expr, tree: ast.Module) -> "tuple[bool, set[str]]":
    """``(asserted, names)`` of the exceptions that ``pytest.raises``, ``assertRaises`` (*asserted*) or ``contextlib.suppress`` is given, under whatever
    name it was imported. No names for anything else."""
    name = ImportAliases.from_tree(tree).called(call) if isinstance(call, ast.Call) else None
    if not isinstance(call, ast.Call) or not (name in _ASSERTS_FAILURE or name == "suppress"):
        return False, set()
    if name == "suppress":
        return False, {error for arg in call.args for error in identifiers_in(arg)}
    return True, identifiers_in(argument(call, 0, "expected_exception"))


def _with_expects_import_failure(node: "ast.With | ast.AsyncWith", tree: ast.Module) -> bool:
    """``with pytest.raises(ImportError)`` (a tuple too) asserts the failure; ``with suppress(ImportError)`` (or a broad
    exception) tolerates it."""
    for item in node.items:
        asserted, names = _expected_errors(item.context_expr, tree)
        if names & (_IMPORT_ERRORS if asserted else _IMPORT_ERRORS | _BROAD_ERRORS):
            return True
    return False


_GUARD_TYPES: "tuple[type[ast.AST], ...]" = (*TRY_NODES, ast.With, ast.AsyncWith)


def _guard_bodies(node: ast.AST, tree: ast.Module) -> "list[ast.stmt] | None":
    if isinstance(node, TRY_NODES):
        if any(_handler_expects_import_failure(h) for h in node.handlers):  # type: ignore[attr-defined]
            return node.body  # type: ignore[attr-defined, no-any-return]
    elif isinstance(node, (ast.With, ast.AsyncWith)) and _with_expects_import_failure(node, tree):
        return node.body
    return None


def _guarded_import_ids(tree: ast.Module) -> "set[int]":
    """``id()`` of every ImportFrom whose failure the surrounding code handles or asserts, from ONE walk of *tree*.

    :func:`_absence_is_expected` answers the same question for a single import by walking the whole tree, so asking
    it per import is quadratic in the file (measured: 170 s of a 235 s scan of mlframe's src).
    """
    guarded: "set[int]" = set()
    for node in nodes_of(tree, *_GUARD_TYPES):
        bodies = _guard_bodies(node, tree)
        if bodies is not None:
            guarded.update(id(inner) for stmt in bodies for inner in nodes_of(stmt, ast.ImportFrom))
    return guarded


def _absence_is_expected(tree: ast.Module, target: ast.ImportFrom) -> bool:
    """True when the surrounding code already handles, or asserts, that this import fails.

    Legitimate shapes that a naive scan reports as defects:

    * ``try: from x import y`` with an ``ImportError``/``ModuleNotFoundError``/``Exception``/``BaseException`` handler
      (a tuple of them too) -- an optional dependency or an optional frozen baseline snapshot, where absence is the
      documented fallback path. ``with contextlib.suppress(ImportError)`` is the same shape.
    * ``with pytest.raises(ImportError)`` (or a tuple including it) -- a test whose whole point is that the name is
      NOT importable. Reporting that one would be actively wrong: the finding IS the contract.
    """
    for node in _fast_walk(tree):
        bodies = _guard_bodies(node, tree)
        if bodies is not None and any(inner is target for stmt in bodies for inner in _fast_walk(stmt)):
            return True
    return False


def _at_module_scope(tree: ast.Module, target: ast.ImportFrom) -> bool:
    """True when the import is executed at import time rather than when some branch runs."""
    return any(node is target for node in tree.body)


def _assert_check(
    scan_roots: Sequence[Path],
    package_roots: Sequence[Path],
    *,
    resolvable_prefixes: Iterable[str],
    allowlist: Iterable[str] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    import pytest

    index = ModuleIndex([], package_roots)

    def report(found: list[str], parsed_count: int) -> None:
        problems = [p for p in found if not any(a in p for a in allowlist)]
        if parsed_count < min_files:
            pytest.fail(f"only {parsed_count} file(s) parsed under {[str(r) for r in scan_roots]}; expected at least {min_files}. The scan lost its subject.")
        if problems:
            pytest.fail(
                f"{len(problems)} unresolved `from X import Y`:\n  "
                + "\n  ".join(problems)
                + "\n\nA module-scope one is an ImportError at COLLECTION -- with pytest-split every shard collects "
                "the whole tree, so one missing name fails all of them. One inside a function waits for that branch."
            )

    check = _scan_check(scan_roots, index, tuple(resolvable_prefixes), report, allow_unparsed=allow_unparsed)
    check.also = (_index_check(index, package_roots),)
    return check


@checked_per_file(_assert_check)
def assert_all_from_imports_resolve(
    scan_roots: Sequence[Path],
    package_roots: Sequence[Path],
    *,
    resolvable_prefixes: Iterable[str],
    allowlist: Iterable[str] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on any `from X import Y` naming something X does not define, on a file that cannot be parsed, and on fewer
    than ``min_files`` parsed files under ``scan_roots`` (a scan that lost its subject).

    ``allowlist`` entries are matched as substrings of the reported line, for the rare genuinely-dynamic
    target this module's own heuristics cannot see.
    """
    run_check(
        _assert_check(
            scan_roots,
            package_roots,
            resolvable_prefixes=resolvable_prefixes,
            allowlist=allowlist,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
        )
    )
