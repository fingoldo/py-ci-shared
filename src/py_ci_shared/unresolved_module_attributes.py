"""Every attribute read on an imported first-party module (``m.NAME``) must name something that module defines.

``unresolved_imports`` judges ``from X import Y``. The sibling shape ``import X`` followed by ``X.Y`` is invisible to it: a
test did ``import job_details_queries`` and read ``job_details_queries.Q_JOB_PUB_BATCH2`` after another package deleted that
constant, and failed on master for a week. mypy reports it as ``attr-defined``, but those errors usually sit under a
tolerated-error ratchet, so nothing is red when a name disappears.

Module aliases come from ``import a.b``, ``import a.b as x`` and ``from pkg import submodule [as x]`` (when ``submodule`` is a
module file or package that ``pkg`` binds to nothing else), at module scope and inside functions. The target is resolved to a
source file under the scanned roots, the folder that a scanned package is imported from, the ``src`` folder of a root, the
sibling directories and the extra ``resolve_roots`` (a monorepo reaches sibling packages through ``sys.path`` edits, so bare
module names are looked up in each of those directories), then PARSED, never imported. A bare name found in several
directories is defined when ANY candidate defines it.

Not judged, and recorded in the report's ``skipped`` list so "checked and clean" differs from "not checked": a target that
binds a module ``__getattr__``, builds names through ``globals()[...] =``/``exec``/``sys.modules[__name__]``, star-imports
something unresolvable, cannot be parsed or is a namespace package; an alias bound twice in one scope (``try: import m / except
ImportError: m = None``); a submodule whose package binds the same name to something else; and a scanned module that no searched
folder leads to (name its folder in ``resolve_roots``).
Never reported: dunder attributes; a name that the alias's scope asks for (``hasattr(alias, "NAME")``, ``"NAME" in dir(alias)``);
a name that the file gives to the module itself, through any alias (``alias.NAME = ..``, ``vars(alias)["NAME"] = ..``,
``setattr``, and ``monkeypatch.setattr`` with ``raising=False`` or ``patch`` with ``create=True``, also as ``"module.NAME"``; without
these the call itself fails on a name that the module lacks); and a read under ``try/except AttributeError``,
``pytest.raises(AttributeError)``, ``assertRaises`` or ``contextlib.suppress``.
``getattr(alias, "NAME", default)`` is not an attribute read. Only the first level of ``alias.NAME.other`` is checked.

Usage in a consumer's meta test::

    from py_ci_shared.unresolved_module_attributes import assert_no_unresolved_module_attributes

    def test_no_unresolved_module_attributes():
        assert_no_unresolved_module_attributes("realtime_applications", resolve_roots=["production_scrapers"])
"""

from __future__ import annotations

import ast
import logging
import os
from collections.abc import Iterable, Iterator, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, NamedTuple, Optional, Union

from ._core.node_index import parent_map, parent_of
from ._core.packed import LateDict
from ._core import Baseline, Finding, ParsedFile, ScanResult, SourceError, nodes_of, parse_source
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core import walk as shared_walk
from ._core.ast_try import TRY_NODES
from ._core.gate_contract import check_scan
from ._core.shared_helpers import constant_of, text_of
from ._core.source import resolve_cached
from ._patch_calls import patch_calls, replaced_names
from ._phantom_vocabulary import stdlib_names
from .unresolved_imports import _expected_errors, _is_dynamic_module, _literal_dunder_all, _module_names, _module_scope_nodes, _names_bound_by
from ._core.shared_helpers import identifiers_in

logger = logging.getLogger(__name__)

__all__ = [
    "RULE",
    "AttributeReport",
    "SkippedAlias",
    "assert_no_unresolved_module_attributes",
    "find_unresolved_module_attributes",
    "scan_module_attributes",
]

RULE = "unresolved-module-attributes"
PathLike = Union[str, "os.PathLike[str]"]

_SCOPE_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
_SUFFIXES = (".py", ".pyd", ".so")


@dataclass(frozen=True)
class SkippedAlias:
    """An alias whose reads were NOT judged, with why."""

    path: str
    line: int
    alias: str
    module: str
    reason: str

    def render(self) -> str:
        return f"{self.path}:{self.line}: '{self.alias}' ({self.module}) not checked: {self.reason}"


@dataclass
class AttributeReport:
    findings: list[Finding] = field(default_factory=list)
    skipped: list[SkippedAlias] = field(default_factory=list)
    #: attribute reads that were compared against a parsed module
    checked_reads: int = 0
    #: attribute reads on an alias whose module is not first-party (stdlib, third party): nothing to compare against
    external_reads: int = 0


@dataclass(frozen=True)
class _Candidate:
    path: Path
    kind: str  # "module", "package", or one of _NOT_JUDGED


#: Kinds of a candidate whose names stay unknown, with the reason that the report gives.
_NOT_JUDGED = {
    "namespace": "namespace package (may be extended from other directories)",
    "shadowed": "its package binds that name to something else, beside the module {}",
    "elsewhere": "found only below the folder '{}', which is not searched: name it in resolve_roots",
}


@dataclass
class _ModuleInfo:
    names: "Optional[set[str]]"
    skip_reason: str = ""
    #: the names the module's own code binds, without the submodule files a package directory adds and without the submodules that a package merely imports
    bound: "set[str]" = field(default_factory=set)


@dataclass(frozen=True)
class _Binding:
    """What one binding of a name in one scope is. ``module`` is the dotted target (relative targets: ``level`` leading dots)."""

    module: str
    level: int = 0
    member: str = ""  # set for ``from module import member``: the alias is ``module.member`` when that is a submodule


_IMPORTS = (ast.Import, ast.ImportFrom)
_DECLARATIONS = (ast.Global, ast.Nonlocal)


def _param_names(scope: ast.AST) -> set[str]:
    if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        return set()
    args = scope.args
    names = {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]}
    names.update(a.arg for a in (args.vararg, args.kwarg) if a is not None)
    return names


@dataclass
class _Scope:
    node: ast.AST
    parent: "Optional[_Scope]"
    #: name -> every binding of it in this scope; ``None`` stands for a binding that is not a plain import
    bindings: "dict[str, list[Optional[_Binding]]]" = field(default_factory=dict)
    global_names: set[str] = field(default_factory=set)

    @property
    def is_class(self) -> bool:
        return isinstance(self.node, ast.ClassDef)


def _record_import(scope: _Scope, node: "Union[ast.Import, ast.ImportFrom]") -> None:
    """``import a.b`` binds ``a``, ``import a.b as x`` binds ``x`` to ``a.b``, ``from m import n [as x]`` binds ``x`` to ``m.n`` when that is a module."""
    for alias in node.names:
        if isinstance(node, ast.Import):
            target = alias.name if alias.asname else alias.name.split(".")[0]
            scope.bindings.setdefault(alias.asname or target, []).append(_Binding(target))
        elif alias.name != "*":
            scope.bindings.setdefault(alias.asname or alias.name, []).append(_Binding(node.module or "", node.level, alias.name))


#: What binds a name through an ``ast.Name`` that is stored to
_ASSIGNING = (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr, ast.For, ast.AsyncFor, ast.withitem)
#: What holds the name that it binds itself; ``match`` patterns and ``type X = ...`` are looked up by name for Python 3.9 to 3.11
_NAMING = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.ExceptHandler,
    *(getattr(ast, name) for name in ("MatchAs", "MatchStar", "MatchMapping", "TypeAlias") if hasattr(ast, name)),
)


def _in_header(definition: ast.AST, child: ast.AST) -> bool:
    """Whether *child* of a function, a class or a lambda runs in the scope that the definition is written in: a decorator, a default, an annotation, a base."""
    if isinstance(definition, ast.Lambda):
        return child is definition.args
    if isinstance(definition, ast.ClassDef):
        return any(child is part for part in (*definition.decorator_list, *definition.bases, *definition.keywords))
    return child is definition.args or child is definition.returns or any(child is part for part in definition.decorator_list)  # type: ignore[attr-defined]


class _Scopes:
    """The scopes of a file that bind or read one of the names *wanted* (all names for None), found upwards from the nodes that do: most nodes do neither."""

    def __init__(self, tree: ast.Module, wanted: "Optional[set[str]]") -> None:
        self._parents, self._wanted = parent_map(tree), wanted
        self.root = _Scope(tree, None)
        self._of: "dict[int, _Scope]" = {id(tree): self.root}
        self._places: "dict[int, tuple[_Scope, frozenset[str]]]" = {}
        for node in nodes_of(tree, *_IMPORTS):
            _record_import(self.at(node)[0], node)  # type: ignore[arg-type]
        for declared in nodes_of(tree, *_DECLARATIONS):
            self.at(declared)[0].global_names.update(declared.names)
        stored = wanted is None or any(name.id in wanted and isinstance(name.ctx, ast.Store) for name in nodes_of(tree, ast.Name))  # type: ignore[attr-defined]
        for node in nodes_of(tree, *_NAMING, *(_ASSIGNING if stored else ())):
            for name in _names_bound_by(node):
                if name != "*" and (wanted is None or name in wanted):
                    self.at(node)[0].bindings.setdefault(name, []).append(None)

    def __iter__(self) -> "Iterator[_Scope]":
        return iter(self._of.values())

    def at(self, node: ast.AST) -> "tuple[_Scope, frozenset[str]]":
        """The scope that *node* runs in, with the variables of the comprehensions around it, which shadow names there."""
        parent = self._parents.get(id(node))
        if parent is None:  # a statement of the module, or the module itself
            return self.root, frozenset()
        if isinstance(parent, _SCOPE_TYPES) and not _in_header(parent, node):
            return self._opened_by(parent), frozenset()
        known = self._places.get(id(parent))
        if known is None:
            scope, shadow = self.at(parent)
            if isinstance(parent, _COMPREHENSIONS):
                shadow |= {n.id for g in parent.generators for n in nodes_of(g.target, ast.Name)}
            known = self._places[id(parent)] = scope, shadow
        return known

    def _opened_by(self, definition: ast.AST) -> _Scope:
        scope = self._of.get(id(definition))
        if scope is None:
            scope = _Scope(definition, self.at(definition)[0])
            for name in _param_names(definition):
                if self._wanted is None or name in self._wanted:
                    scope.bindings.setdefault(name, []).append(None)
            self._of[id(definition)] = scope
        return scope


def _binder(scope: _Scope, name: str, shadow: "frozenset[str]") -> "Optional[_Scope]":
    """The scope whose binding of *name* a read in *scope* sees, or None when a comprehension variable shadows it or nothing binds it."""
    if name in shadow:
        return None
    current: "Optional[_Scope]" = scope
    first = True
    while current is not None:
        if name in current.global_names:
            while current.parent is not None:
                current = current.parent
            return current if name in current.bindings else None
        if (first or not current.is_class) and name in current.bindings:
            return current
        first = False
        current = current.parent
    return None


class _Disk:
    """What the folders of a scan hold. Each is listed once: a repository has tens of thousands of imports and a few hundred folders."""

    def __init__(self) -> None:
        self._folders: "dict[str, dict[str, Optional[bool]]]" = {}

    def entries(self, folder: str) -> "dict[str, Optional[bool]]":
        """Name -> whether it is a folder (None for a broken link), for all that *folder* holds; nothing for one that is not there. The names are spelled as on the disk: Windows folds
        case, so `MRMR` would find `mrmr/`."""
        known = self._folders.get(folder)
        if known is None:
            try:
                with os.scandir(folder) as found:
                    known = {entry.name: True if entry.is_dir() else False if entry.is_file() else None for entry in found}
            except OSError as exc:  # best-effort: most folders that are asked about are not there
                logger.debug("could not list a folder: %s", type(exc).__name__)
                known = {}
            self._folders[folder] = known
        return known

    def is_package(self, folder: "Union[str, Path]") -> bool:
        """Whether *folder* holds an ``__init__.py``."""
        return self.entries(os.fspath(folder)).get("__init__.py") is False

    def is_file(self, path: Path) -> bool:
        folder, name = os.path.split(path)
        return self.entries(folder or os.curdir).get(name) is False


class _ModuleSource(NamedTuple):
    """What the text of a module says about its names, which is all that is kept of it."""

    dynamic: bool
    bound: "set[str]"
    literal_all: "Optional[set[str]]"
    stars: "list[tuple[int, str]]"  # (level, module) of each module-level ``from module import *``
    bindings: "dict[str, list[Optional[_Binding]]]"  # the module scope of a package's ``__init__``; empty for a module
    rebound: "set[str]"  # names that a function of a package's ``__init__`` declares ``global``


def _module_source(tree: ast.Module, *, is_init: bool) -> _ModuleSource:
    dynamic = _is_dynamic_module(tree) or _swaps_module_class(tree)
    literal = _literal_dunder_all(tree)
    stars = [
        (node.level, node.module or "") for node in _module_scope_nodes(tree) if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names)
    ]
    return _ModuleSource(
        dynamic,
        (_module_names(tree) - {"*"}) | (literal or set()),
        literal,
        stars,
        _Scopes(tree, None).root.bindings if is_init else {},
        {name for node in nodes_of(tree, ast.Global) for name in node.names} if is_init else set(),  # type: ignore[attr-defined]
    )


class _Resolver:
    """Finds first-party source files for dotted names and caches what each defines, by parsing only."""

    def __init__(self) -> None:
        #: resolved path -> what was read of it, or the kind of the error that stopped the reading. The files of the pass are here before anything is asked.
        self.sources: "MutableMapping[Path, Union[_ModuleSource, str]]" = LateDict()
        self._infos: dict[Path, _ModuleInfo] = {}
        self._active: set[Path] = set()
        #: importing directory, which fixes the search directories for one scan -> (level, module, member) of an import -> what `_alias_candidates` found
        self.alias_memo: "dict[Path, dict[tuple[int, str, str], tuple[str, list[_Candidate]]]]" = {}
        #: top-level name of every scanned module or package -> the folder it is imported from
        self.scanned: dict[str, Path] = {}
        self.disk = _Disk()
        #: folder -> dotted name -> what it is there; asked for every import of every file
        self._below: "dict[Path, dict[str, Optional[_Candidate]]]" = {}

    def candidates_in(self, dirs: Iterable[Path], dotted: str) -> list[_Candidate]:
        out: list[_Candidate] = []
        seen: set[Path] = set()
        for base in dirs:
            below = self._below.setdefault(base, {})
            if dotted not in below:
                below[dotted] = self._candidate(base, dotted.split(".") if dotted else [])
            found = below[dotted]
            if found is not None:
                key = resolve_cached(found.path)
                if key not in seen:
                    seen.add(key)
                    out.append(found)
        return out

    def _candidate(self, base: Path, parts: "list[str]") -> Optional[_Candidate]:
        """What an import of *parts* finds in the folder *base*."""
        # Texts, not Path objects, until something is found: this is asked for every import of every file, and most are not there.
        target = os.path.join(base, *parts)
        beside = self.disk.entries(os.path.join(base, *parts[:-1])) if parts else {}
        is_dir = not parts or beside.get(parts[-1]) is True
        inside = self.disk.entries(target) if is_dir else {}
        if inside.get("__init__.py") is False:
            return _Candidate(Path(target, "__init__.py"), "package")
        if parts and beside.get(f"{parts[-1]}.py") is False:
            return _Candidate(Path(f"{target}.py"), "module")
        if parts and any(name.endswith(".py") for name in inside):
            return _Candidate(Path(target), "namespace")
        return None

    def out_of_reach(self, dotted: str, dirs: Sequence[Path]) -> list[_Candidate]:
        """For a module that was not found: the scanned one of that name which no folder in *dirs* leads to, as a candidate that is not judged."""
        top = dotted.partition(".")[0]
        folder = self.scanned.get(top)
        if folder is None or folder in dirs or top in stdlib_names() or not self.candidates_in([folder], dotted):
            return []
        return [_Candidate(folder, "elsewhere")]

    def info(self, cand: _Candidate, dirs: Sequence[Path]) -> _ModuleInfo:
        if cand.kind in _NOT_JUDGED:
            return _ModuleInfo(None, _NOT_JUDGED[cand.kind].format(cand.path.name))
        key = resolve_cached(cand.path)
        cached = self._infos.get(key)
        if cached is not None:
            return cached
        if key in self._active:
            return _ModuleInfo(None, "circular star import")
        self._active.add(key)
        try:
            result = self._compute(cand, dirs)
        finally:
            self._active.discard(key)
        self._infos[key] = result
        return result

    def _source(self, path: Path) -> "Union[_ModuleSource, str]":
        """A module of the pass, or one outside the scanned roots, which is read here, once."""
        key = resolve_cached(path)
        if key not in self.sources:
            try:
                _, tree = parse_source(path)
                self.sources[key] = _module_source(tree, is_init=path.name == "__init__.py")
            except SourceError as exc:  # best-effort: the reason is stored in place of the module and reported as the finding
                logger.debug("target could not be parsed: %s", type(exc).__name__)
                self.sources[key] = str(exc.kind)
        return self.sources[key]

    def _compute(self, cand: _Candidate, dirs: Sequence[Path]) -> _ModuleInfo:
        source = self._source(cand.path)
        if isinstance(source, str):
            return _ModuleInfo(None, f"target cannot be parsed ({source})")
        if source.dynamic:
            return _ModuleInfo(None, "target builds names dynamically (module __getattr__, __class__ swap, globals()[...], exec or a write to sys.modules)")
        bound = set(source.bound)
        starred: set[str] = set()
        for level, module in source.stars:
            star = self._star_names(cand, level, module, dirs)
            if star is None:
                return _ModuleInfo(None, f"target star-imports an unresolvable or dynamic module ({'.' * level}{module})")
            starred |= star
        bound |= starred
        if cand.kind != "package":
            return _ModuleInfo(bound, bound=bound)
        submodules = _submodule_names(self.disk.entries(str(cand.path.parent)))
        return _ModuleInfo(bound | submodules, bound=bound - self._only_imported(cand.path.parent, source, (bound & submodules) - starred, dirs))

    def _only_imported(self, package: Path, source: _ModuleSource, names: "set[str]", dirs: Sequence[Path]) -> "set[str]":
        """Those of *names* that a package's ``__init__`` binds to nothing but its own submodule: ``from . import helpers``, ``import pkg.helpers as helpers``,
        or a mere entry in ``__all__``."""

        def is_the_submodule(binding: "Optional[_Binding]", name: str) -> bool:
            if binding is None:
                return False
            dotted = ".".join(part for part in (binding.module, binding.member) if part)
            return self.candidates_in([_climb(package, binding.level)] if binding.level else dirs, dotted) == self.candidates_in([package], name) != []

        return {name for name in names - source.rebound if all(is_the_submodule(binding, name) for binding in source.bindings.get(name, ()))}

    def _star_names(self, importer: _Candidate, level: int, module: str, dirs: Sequence[Path]) -> "Optional[set[str]]":
        if level:
            base = _climb(importer.path.parent, level)
            found = self.candidates_in([base], module) if module else [_Candidate(base / "__init__.py", "package")]
            if not module and not self.disk.is_file(found[0].path):
                return None
        else:
            found = self.candidates_in(dirs, module)
        if not found:
            return None
        out: set[str] = set()
        for cand in found:
            info = self.info(cand, dirs)
            if info.names is None:
                return None
            read = self._source(cand.path)
            literal = None if isinstance(read, str) else read.literal_all
            out |= literal if literal is not None else {n for n in info.names if not n.startswith("_")}
        return out


def _climb(folder: Path, level: int) -> Path:
    """The folder that a relative import with *level* dots starts from, in a file of *folder*."""
    for _ in range(level - 1):
        folder = folder.parent
    return folder


def _swaps_module_class(tree: ast.Module) -> bool:
    """``sys.modules[__name__].__class__ = Sub`` gives the module a class-level ``__getattr__``/properties, so its names are not all in the parse."""
    for node in _module_scope_nodes(tree):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Attribute) and t.attr == "__class__" for t in node.targets):
            return True
    return False


def _submodule_names(entries: "Mapping[str, Optional[bool]]") -> set[str]:
    """What can be imported from a package whose folder holds *entries*, see :meth:`_Disk.entries`."""
    names = {name if is_dir else name.split(".")[0] for name, is_dir in entries.items() if is_dir or name.endswith(_SUFFIXES)}
    return names - {"__init__"}


def _anchor(path: Path, is_package: "Optional[Callable[[Path], bool]]" = None) -> Path:
    """The directory pytest's default import mode puts on ``sys.path`` for *path*: the first ancestor with no ``__init__.py``.

    *is_package* answers "does this directory hold an ``__init__.py``" (a scan passes a per-directory memo: the files of one package share their ancestors)."""
    has_init = is_package or (lambda directory: (directory / "__init__.py").is_file())
    current = path.parent
    while has_init(current) and current.parent != current:
        current = current.parent
    return current


def _guarded_ids(tree: ast.Module) -> "set[int]":
    """The nodes whose ``AttributeError`` is expected: under ``try``/``except AttributeError``, in a block of ``pytest.raises``, ``assertRaises`` or
    ``contextlib.suppress``, or in the function that one of them is given."""
    expected: "list[ast.AST]" = []
    for attempt in nodes_of(tree, *TRY_NODES):
        if any("AttributeError" in identifiers_in(handler.type) for handler in attempt.handlers):
            expected.extend(attempt.body)
    for block in nodes_of(tree, ast.With, ast.AsyncWith):
        if any("AttributeError" in _expected_errors(item.context_expr, tree)[1] for item in block.items):
            expected.extend(block.body)
    expected.extend(node for node in nodes_of(tree, ast.Call) if "AttributeError" in _expected_errors(node, tree)[1])  # type: ignore[arg-type]
    return {id(inner) for top in expected for inner in shared_walk(top)}


def _listed_module(node: ast.expr) -> "Optional[ast.expr]":
    """``m`` for ``dir(m)``, ``vars(m)`` and ``m.__dict__``, which list or hold the names of *m*."""
    if isinstance(node, ast.Attribute) and node.attr == "__dict__":
        return node.value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("dir", "vars") and len(node.args) == 1:
        return node.args[0]
    return None


def _given_names(tree: ast.Module, wanted: "set[str]") -> "Iterator[tuple[Union[ast.expr, str], str]]":
    """``(module, name)`` for each of the names *wanted* that the file gives to a module or takes from it: the module as it is written there, or its dotted name from the text of
    ``patch("pkg.helpers.NAME", create=True)``."""
    for attribute in nodes_of(tree, ast.Attribute):
        if attribute.attr in wanted and isinstance(attribute.ctx, (ast.Store, ast.Del)):
            yield attribute.value, attribute.attr
    for item in nodes_of(tree, ast.Subscript):
        module = _listed_module(item.value) if isinstance(item.ctx, (ast.Store, ast.Del)) else None
        key = constant_of(item.slice, tree) if module is not None else None
        if module is not None and key is not None and str(key.value) in wanted:
            yield module, str(key.value)
    for call in patch_calls(tree):
        yield from ((replaced.owner, replaced.name) for replaced in replaced_names(call, tree) if replaced.creates and replaced.name in wanted)


_SCOPE_NODES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


#: a file without one of these words asks no module for a name
_ASKS = frozenset({"hasattr", "dir", "vars", "__dict__"})


def _asked_for(node: ast.AST, tree: ast.Module) -> "Optional[tuple[str, str]]":
    """``(alias, name)`` for a question whether the module has the name: ``hasattr(m, "X")``, ``"X" in dir(m)``, ``"X" in vars(m)``, ``"X" in m.__dict__``."""
    module: "Optional[ast.expr]" = None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "hasattr" and len(node.args) == 2:
        module, name = node.args
    elif isinstance(node, ast.Compare) and isinstance(node.ops[0], (ast.In, ast.NotIn)):
        module, name = _listed_module(node.comparators[0]), node.left
    if not isinstance(module, ast.Name):
        return None
    text = text_of(name, tree)
    return None if text is None else (module.id, text)


def _asked_by_scope(tree: ast.Module) -> "dict[int, dict[str, set[str]]]":
    """``id(scope node) -> alias -> names`` that :func:`_asked_for` finds anywhere inside that scope's subtree.

    One pass over the file: each question is recorded under every scope that encloses it, so a scope's answer does not need its own walk.
    """
    out: dict[int, dict[str, set[str]]] = {}
    for node in nodes_of(tree, ast.Call, ast.Compare):
        asked = _asked_for(node, tree)
        around: "Optional[ast.AST]" = node if asked is not None else None
        while asked is not None and around is not None:
            if isinstance(around, _SCOPE_NODES):
                out.setdefault(id(around), {}).setdefault(asked[0], set()).add(asked[1])
            around = parent_of(tree, around)
    return out


def _alias_candidates(binding: _Binding, file: Path, dirs: Sequence[Path], resolver: _Resolver) -> "tuple[str, list[_Candidate]]":
    """``(dotted display name, candidate sources)`` of the module an import binding names; no candidates for a non-first-party or non-module target."""
    prefix = "." * binding.level
    bases = [_climb(file.parent, binding.level)] if binding.level else _search_folders(binding, file, dirs, resolver)
    if not binding.member:
        return prefix + binding.module, resolver.candidates_in(bases, binding.module) or resolver.out_of_reach(binding.module, dirs)
    dotted = f"{binding.module}.{binding.member}" if binding.module else binding.member
    # `from pkg import name`: a name the package binds wins over a same-named submodule file.
    holders = (
        resolver.candidates_in(bases, binding.module)
        if binding.module
        else [_Candidate(b / "__init__.py", "package") for b in bases if resolver.disk.is_package(b)]
    )
    for holder in holders:
        info = resolver.info(holder, dirs)
        if info.names is not None and binding.member in info.bound:
            beside = resolver.candidates_in([holder.path.parent], binding.member) if holder.kind == "package" else []
            return prefix + dotted, [_Candidate(found.path, "shadowed") for found in beside]
    found = resolver.candidates_in(bases, dotted)
    return prefix + dotted, found if found or holders or binding.level else resolver.out_of_reach(binding.module, dirs)


def _search_folders(binding: _Binding, file: Path, dirs: Sequence[Path], resolver: _Resolver) -> "list[Path]":
    """Where a module that is imported by its absolute name is looked for."""
    # A bare name the importer's own (non-package) directory defines is that module, not a same-named sibling's.
    own = [] if resolver.disk.is_package(file.parent) else [file.parent]
    if own and resolver.candidates_in(own, binding.module):
        return own
    if binding.module.partition(".")[0] in stdlib_names():  # `import io` is the standard library's, whatever a scanned package calls its modules
        return [folder for folder in dirs if not resolver.disk.is_package(folder)]
    return list(dirs)


def _single_binding(bindings: "list[Optional[_Binding]]") -> "tuple[Optional[_Binding], bool]":
    """``(the one module a name is bound to, whether it was bound to something else too)``; no binding when it is not purely one import target."""
    imports = {b for b in bindings if b is not None}
    if len(imports) == 1 and None not in bindings:
        return next(iter(imports)), False
    return None, bool(imports)


class _Read(NamedTuple):
    """One ``alias.NAME`` read of a file, with what the file itself says about that name."""

    line: int
    alias: str
    attr: str
    binding: "Optional[_Binding]"  # None: the alias is rebound in its scope
    guarded: bool  # its AttributeError is expected
    asked: bool  # the scope asks whether the module has the name


class _FileReads(NamedTuple):
    reads: "list[_Read]"
    #: ``(name, what the module is written as, what that can be)`` for each name that the file gives to a module, of the names that it also reads
    given: "list[tuple[str, str, list[_Binding]]]"


def _bindings_of(scopes: "Iterable[_Scope]", written: "Union[ast.expr, str]") -> "Iterator[_Binding]":
    """What a dotted text, a name of this file or a chain below one can be."""
    chain: "list[str]" = []
    while isinstance(written, ast.Attribute):
        chain.insert(0, written.attr)
        written = written.value
    if isinstance(written, str):
        yield _Binding(written)
    for scope in scopes if isinstance(written, ast.Name) else ():
        for binding in scope.bindings.get(written.id, ()):  # type: ignore[union-attr]
            if binding is not None:
                parts = [part for part in (binding.module, binding.member, *chain) if part]
                yield _Binding(".".join(parts[:-1]), binding.level, parts[-1]) if chain else binding


def _file_reads(parsed: ParsedFile) -> _FileReads:
    tree = parsed.tree
    imported = {(alias.asname or alias.name).partition(".")[0] for node in nodes_of(tree, *_IMPORTS) for alias in node.names}  # type: ignore[attr-defined]
    read = [node for node in nodes_of(tree, ast.Attribute) if isinstance(node.value, ast.Name) and node.value.id in imported]  # type: ignore[attr-defined]
    read = [node for node in read if isinstance(node.ctx, ast.Load) and not node.attr.startswith("__")]  # type: ignore[attr-defined]
    if not read:
        return _FileReads([], [])
    scopes = _Scopes(tree, imported)
    found: "list[tuple[ast.Attribute, Optional[_Binding], _Scope]]" = []
    for node in read:
        scope, shadow = scopes.at(node)
        owner = _binder(scope, node.value.id, shadow)  # type: ignore[attr-defined]
        if owner is None:
            continue
        binding, rebound = _single_binding(owner.bindings[node.value.id])  # type: ignore[attr-defined]
        if binding is not None or rebound:
            found.append((node, binding, owner))  # type: ignore[arg-type]
    if not found:
        return _FileReads([], [])
    # What the file does on purpose: looked for only where the text can hold it.
    guarded = _guarded_ids(tree) if "AttributeError" in parsed.words else set()
    asked = {} if _ASKS.isdisjoint(parsed.words) else _asked_by_scope(tree)
    reads = [
        _Read(node.lineno, node.value.id, node.attr, binding, id(node) in guarded, node.attr in asked.get(id(owner.node), {}).get(node.value.id, ()))  # type: ignore[attr-defined]
        for node, binding, owner in found
    ]
    names = {read.attr for read in reads}
    given = [(attr, getattr(module, "id", ""), list(_bindings_of(scopes, module))) for module, attr in _given_names(tree, names)]
    return _FileReads(reads, given)


class _File:
    """One file while it is judged."""

    def __init__(self, found: _FileReads, rel: str, path: Path, dirs: Sequence[Path], resolver: _Resolver, report: AttributeReport) -> None:
        self.found, self.rel, self.path, self.dirs, self.resolver, self.report = found, rel, path, dirs, resolver, report
        self.skipped: "set[tuple[str, str, str]]" = set()
        # Within one scan the search directories are a function of the importing directory, so the answers are kept per directory.
        self.known = resolver.alias_memo.setdefault(path.parent, {})

    def candidates(self, binding: _Binding) -> "tuple[str, list[_Candidate]]":
        key = (binding.level, binding.module, binding.member)
        known = self.known.get(key)
        if known is None:
            known = self.known[key] = _alias_candidates(binding, self.path, self.dirs, self.resolver)
        return known

    def on_purpose(self, read: _Read, modules: "Iterable[_Candidate]" = ()) -> bool:
        """Whether this file expects that the name is missing, asks for it, or gives it to the module (one of *modules*) itself."""
        if read.guarded or read.asked:
            return True
        paths = {found.path for found in modules}
        for attr, written_as, bindings in self.found.given:
            if attr == read.attr and (written_as == read.alias or any(paths & {c.path for c in self.candidates(b)[1]} for b in bindings)):
                return True
        return False

    def skip(self, line: int, alias: str, module: str, reason: str) -> None:
        if (alias, module, reason) not in self.skipped:
            self.skipped.add((alias, module, reason))
            self.report.skipped.append(SkippedAlias(self.rel, line, alias, module, reason))

    def judge(self, read: _Read, binding: _Binding) -> None:
        """Compare one ``alias.NAME`` read with the names its module defines."""
        name = read.alias
        dotted, cands = self.candidates(binding)
        if not cands:
            self.report.external_reads += 1
            return
        infos = [self.resolver.info(cand, self.dirs) for cand in cands]
        reasons = [info.skip_reason for info in infos if info.names is None]
        if not reasons:
            self.report.checked_reads += 1
            if any(read.attr in (info.names or ()) for info in infos):
                return
        if self.on_purpose(read, cands):
            return
        if reasons:
            self.skip(read.line, name, dotted, reasons[0])
            return
        where = ", ".join(sorted({_display(cand.path, self.dirs) for cand in cands}))
        message = f"'{name}.{read.attr}': module '{dotted}' ({where}) does not define '{read.attr}'"
        self.report.findings.append(Finding(self.rel, read.line, RULE, message))


def _scan_file(file: _File) -> None:
    for read in file.found.reads:
        if read.binding is not None:
            file.judge(read, read.binding)
        elif not file.on_purpose(read):
            file.skip(read.line, read.alias, "?", "alias rebound in the same scope")


def _display(path: Path, dirs: Sequence[Path]) -> str:
    """A target path relative to the first search directory that holds it, so a message is the same on every machine."""
    resolved = resolve_cached(path)
    for base in dirs:
        base_resolved = resolve_cached(base)
        if base_resolved in resolved.parents:
            return resolved.relative_to(base_resolved).as_posix()
    return path.name


def _dedupe(paths: Iterable[Path]) -> list[Path]:
    out: list[Path] = []
    seen: set[Path] = set()
    for p in paths:
        key = resolve_cached(p)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _report_check(
    roots: "Union[PathLike, Sequence[PathLike]]",
    *,
    resolve_roots: "Iterable[PathLike]" = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    root_list = [roots] if isinstance(roots, (str, os.PathLike)) else list(roots)
    extra = [Path(r) for r in resolve_roots]
    for missing in (p for p in extra if not p.is_dir()):
        raise FileNotFoundError(f"resolve_roots entry is not a directory: {missing}")
    resolver = _Resolver()
    reads: "LateDict[Path, _FileReads]" = LateDict()

    def visit(parsed: ParsedFile) -> None:
        key = resolve_cached(parsed.path)
        resolver.sources[key] = _module_source(parsed.tree, is_init=parsed.path.name == "__init__.py")
        reads[key] = _file_reads(parsed)

    def finish(scan: ScanResult) -> AttributeReport:
        check_scan(scan, min_files=min_files, allow_unparsed=allow_unparsed)
        for problem in scan.unparsed:
            resolver.sources[resolve_cached(problem.path)] = str(problem.kind)
        report = AttributeReport()
        init_files: dict[Path, bool] = {}

        def is_package(directory: Path) -> bool:
            if directory not in init_files:
                init_files[directory] = resolver.disk.is_package(directory)
            return init_files[directory]

        scan_dirs = [Path(r) for r in root_list if Path(r).is_dir()]
        # Behind the roots themselves, so that a module found below one of them is named in a message as before.
        scan_dirs += [folder for root in scan_dirs for folder in (_anchor(resolve_cached(root) / "__init__.py", is_package), root / "src") if folder.is_dir()]
        places = [resolve_cached(parsed.path) for parsed in scan.files]
        above = {place.parent: place for place in places}  # the files of one folder hang from the same one
        anchor_of = {folder: _anchor(place, is_package) for folder, place in above.items()}
        anchors = [anchor_of[place.parent] for place in places]
        for place, anchor in zip(places, anchors):
            resolver.scanned.setdefault(place.parts[len(anchor.parts)].removesuffix(".py"), anchor)
        searched: "dict[tuple[Path, Optional[Path]], list[Path]]" = {}  # the files of one folder look in the same places
        for parsed, resolved, anchor in zip(scan.files, places, anchors):
            # A file inside a package is never a bare-name source for its own directory: `import io` in mlframe/training/ means the stdlib module.
            own = None if is_package(resolved.parent) else parsed.path.parent
            if (anchor, own) not in searched:
                searched[anchor, own] = _dedupe([anchor, *([] if own is None else [own]), *extra, *scan_dirs])
            _scan_file(_File(reads[resolved], parsed.rel, resolved, searched[anchor, own], resolver, report))
        report.findings.sort(key=lambda f: (f.path, f.line))
        return report

    return FileCheck(root_list if len(root_list) != 1 else root_list[0], visit, finish, min_files=min_files, use_git=use_git, keep_files=True)


def _find_check(
    roots: "Union[PathLike, Sequence[PathLike]]",
    *,
    resolve_roots: "Iterable[PathLike]" = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    check = _report_check(roots, resolve_roots=resolve_roots, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    return check.then(lambda report: report.findings)


@checked_per_file(_report_check)
def scan_module_attributes(
    roots: "Union[PathLike, Sequence[PathLike]]",
    *,
    resolve_roots: "Iterable[PathLike]" = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> AttributeReport:
    """Findings, skipped aliases and counters for every Python file under *roots*.

    *resolve_roots* are the directories where a bare module name is found (the ones a test puts on ``sys.path``); the scanned
    roots, the folder that a root is imported from when it is a package, the ``src`` below a root and each file's own import
    directory are always searched. Raises ``EmptyScanError`` below *min_files* parsed files and ``UnparsedFilesError`` for a file
    that cannot be parsed (unless *allow_unparsed*).
    """
    return run_check(_report_check(roots, resolve_roots=resolve_roots, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


@checked_per_file(_find_check)
def find_unresolved_module_attributes(
    roots: "Union[PathLike, Sequence[PathLike]]",
    *,
    resolve_roots: "Iterable[PathLike]" = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every finding under *roots*, sorted by path and line (see :func:`scan_module_attributes` for the skipped aliases)."""
    return run_check(_find_check(roots, resolve_roots=resolve_roots, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


def _assert_check(
    roots: "Union[PathLike, Sequence[PathLike]]",
    *,
    resolve_roots: "Iterable[PathLike]" = (),
    baseline_path: Optional[PathLike] = None,
    refresh: bool = False,
    grow: Optional[bool] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    skipped_report: "Optional[list[SkippedAlias]]" = None,
) -> FileCheck:
    def judge(report: AttributeReport) -> None:
        if skipped_report is not None:
            skipped_report.extend(report.skipped)
        found = report.findings
        guidance = "the module no longer defines that name: restore it, or update the reader (a deleted constant fails only the code that reads it)"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="unresolved_module_attributes", refresh_command="PY_CI_SHARED_REFRESH=unresolved_module_attributes")
            baseline.enforce(found, refresh=refresh, grow=grow, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} unresolved-module-attributes finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _report_check(roots, resolve_roots=resolve_roots, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(judge)


@checked_per_file(_assert_check)
def assert_no_unresolved_module_attributes(
    roots: "Union[PathLike, Sequence[PathLike]]",
    *,
    resolve_roots: "Iterable[PathLike]" = (),
    baseline_path: Optional[PathLike] = None,
    refresh: bool = False,
    grow: Optional[bool] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    skipped_report: "Optional[list[SkippedAlias]]" = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept.

    Pass a list as *skipped_report* to receive the aliases that could not be judged.
    """
    run_check(
        _assert_check(
            roots,
            resolve_roots=resolve_roots,
            baseline_path=baseline_path,
            refresh=refresh,
            grow=grow,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
            skipped_report=skipped_report,
        )
    )
