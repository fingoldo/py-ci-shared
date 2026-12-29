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
from collections.abc import Iterable, Iterator, MutableMapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, NamedTuple, Optional, Union

from ._core.packed import LateDict
from ._core import Baseline, Finding, ParsedFile, ScanResult, SourceError, child_nodes, nodes_of, parse_source
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core import walk as shared_walk
from ._core.ast_try import TRY_NODES
from ._core.gate_contract import check_scan
from ._core.shared_helpers import constant_of, text_of
from ._core.source import resolve_cached
from ._patch_calls import replaced_names
from ._phantom_vocabulary import stdlib_names
from ._core.source import spelled_out
from .unresolved_imports import _expected_errors, _is_dynamic_module, _literal_dunder_all, _module_level_nodes, _module_names, _names_bound_by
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


_ENTERED_IN_PART = frozenset((ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, *_COMPREHENSIONS))


def _own_nodes(scope: ast.AST) -> Iterator["tuple[ast.AST, frozenset[str]]"]:
    """Every node of one scope with the comprehension variables shadowing names at that node. A nested def/class/lambda is yielded
    but not entered, except for its decorators, defaults, annotations and bases, which run in this scope."""
    if isinstance(scope, ast.Lambda):
        stack: "list[tuple[ast.AST, frozenset[str]]]" = [(scope.body, frozenset())]
    else:
        stack = [(n, frozenset()) for n in getattr(scope, "body", [])]
    while stack:
        node, shadow = stack.pop()
        yield node, shadow
        if node.__class__ not in _ENTERED_IN_PART:
            stack.extend([(n, shadow) for n in child_nodes(node)])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            stack.extend((n, shadow) for n in [*node.decorator_list, node.args, *([node.returns] if node.returns else [])])
        elif isinstance(node, ast.ClassDef):
            stack.extend((n, shadow) for n in [*node.decorator_list, *node.bases, *(k.value for k in node.keywords)])
        elif isinstance(node, ast.Lambda):
            stack.append((node.args, shadow))
        elif isinstance(node, _COMPREHENSIONS):
            bound = frozenset(n.id for g in node.generators for n in shared_walk(g.target) if isinstance(n, ast.Name))
            inner = shadow | bound
            children = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            for gen in node.generators:
                children.extend([gen.iter, *gen.ifs])
            stack.extend((n, inner) for n in children)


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
    #: ``_own_nodes(node)`` walked once and shared by the binding pass, the search for nested scopes and the read pass
    own: "list[tuple[ast.AST, frozenset[str]]]" = field(default_factory=list)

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


_BINDING_TYPES = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Assign,
    ast.AnnAssign,
    ast.AugAssign,
    ast.NamedExpr,
    ast.For,
    ast.AsyncFor,
    ast.withitem,
    ast.ExceptHandler,
)
_PATTERN_BINDING_NAMES = frozenset({"TypeAlias", "MatchAs", "MatchStar", "MatchMapping"})  # `type X = ...` and match patterns, matched by name for 3.9 to 3.11
_MAY_BIND: "dict[type, bool]" = {}


def _may_bind(node: ast.AST) -> bool:
    """Whether a node of this type can bind a name at all (`_names_bound_by` answers the rest); the answer is per type, so most nodes cost one dict hit."""
    kind = type(node)
    answer = _MAY_BIND.get(kind)
    if answer is None:
        answer = issubclass(kind, _BINDING_TYPES) or kind.__name__ in _PATTERN_BINDING_NAMES
        _MAY_BIND[kind] = answer
    return answer


def _build_scope(node: ast.AST, parent: "Optional[_Scope]") -> _Scope:
    scope = _Scope(node, parent)
    scope.own = list(_own_nodes(node))
    for name in _param_names(node):
        scope.bindings.setdefault(name, []).append(None)
    for sub, _shadow in scope.own:
        if isinstance(sub, (ast.Import, ast.ImportFrom)):
            _record_import(scope, sub)
        elif isinstance(sub, (ast.Global, ast.Nonlocal)):
            scope.global_names.update(sub.names)
        elif _may_bind(sub):
            for name in _names_bound_by(sub):
                if name != "*":
                    scope.bindings.setdefault(name, []).append(None)
    return scope


def _scopes_of(tree: ast.Module) -> Iterator[_Scope]:
    """Every scope of the file, outermost first."""
    root = _build_scope(tree, None)
    todo = [root]
    while todo:
        scope = todo.pop(0)
        yield scope
        for sub, _shadow in scope.own:
            if isinstance(sub, _SCOPE_TYPES):
                todo.append(_build_scope(sub, scope))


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


def _exact_case_is_file(path: Path) -> bool:
    """True when *path* is a file whose name matches the on-disk spelling exactly (Windows folds case, so `MRMR` would find `mrmr/`)."""
    return path.is_file() and path.name in os.listdir(path.parent)


def _exact_case_is_dir(path: Path) -> bool:
    """True when *path* is a directory whose name matches the on-disk spelling exactly."""
    return path.is_dir() and path.name in os.listdir(path.parent)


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
        (node.level, node.module or "")
        for node in _module_level_nodes(tree.body)
        if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names)
    ]
    return _ModuleSource(
        dynamic,
        (_module_names(tree) - {"*"}) | (literal or set()),
        literal,
        stars,
        _build_scope(tree, None).bindings if is_init else {},
        {name for node in nodes_of(tree, ast.Global) for name in node.names} if is_init else set(),  # type: ignore[attr-defined]
    )


class _Resolver:
    """Finds first-party source files for dotted names and caches what each defines, by parsing only."""

    def __init__(self) -> None:
        #: resolved path -> what was read of it, or the kind of the error that stopped the reading. The files of the pass are here before anything is asked.
        self.sources: "MutableMapping[Path, Union[_ModuleSource, str]]" = LateDict()
        self._infos: dict[Path, _ModuleInfo] = {}
        self._active: set[Path] = set()
        # Filled by _alias_candidates. Keyed on the importing directory, which fixes the search directories for one scan.
        self.alias_memo: dict[tuple, tuple[str, list[_Candidate]]] = {}
        #: top-level name of every scanned module or package -> the folder it is imported from
        self.scanned: dict[str, Path] = {}

    @staticmethod
    def candidates_in(dirs: Iterable[Path], dotted: str) -> list[_Candidate]:
        out: list[_Candidate] = []
        seen: set[Path] = set()
        parts = dotted.split(".") if dotted else []
        for base in dirs:
            target = base.joinpath(*parts) if parts else base
            found: Optional[_Candidate] = None
            if _exact_case_is_dir(target) and _exact_case_is_file(target / "__init__.py"):
                found = _Candidate(target / "__init__.py", "package")
            elif parts and _exact_case_is_file(target.with_name(target.name + ".py")):
                found = _Candidate(target.with_name(target.name + ".py"), "module")
            elif parts and _exact_case_is_dir(target) and any(target.glob("*.py")):
                found = _Candidate(target, "namespace")
            if found is not None:
                key = found.path.resolve()
                if key not in seen:
                    seen.add(key)
                    out.append(found)
        return out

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
        key = cand.path.resolve()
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
        key = path.resolve()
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
        submodules = _submodule_names(cand.path.parent)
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
            if not module and not found[0].path.is_file():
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
    for node in _module_level_nodes(tree.body):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Attribute) and t.attr == "__class__" for t in node.targets):
            return True
    return False


def _submodule_names(package_dir: Path) -> set[str]:
    out: set[str] = set()
    try:
        entries = list(package_dir.iterdir())
    except OSError as exc:
        logger.debug("could not list package directory: %s", type(exc).__name__)
        return out
    for entry in entries:
        if entry.is_dir():
            out.add(entry.name)
        elif entry.name.endswith(_SUFFIXES):
            out.add(entry.name.split(".")[0])
    out.discard("__init__")
    return out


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


def _given_names(tree: ast.Module) -> "Iterator[tuple[Union[ast.expr, str], str]]":
    """``(module, name)`` for each name that the file gives to a module or takes from it: the module as it is written there, or its dotted name from the text of
    ``patch("pkg.helpers.NAME", create=True)``."""
    for node in shared_walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            yield node.value, node.attr
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
            module, key = _listed_module(node.value), constant_of(node.slice, tree)
            if module is not None and key is not None:
                yield module, str(key.value)
        elif isinstance(node, ast.Call):
            yield from ((replaced.owner, replaced.name) for replaced in replaced_names(node, tree) if replaced.creates)


_SCOPE_NODES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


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
    if not any(_asked_for(node, tree) for node in nodes_of(tree, ast.Call, ast.Compare)):
        return out
    stack: "list[tuple[ast.AST, tuple[int, ...]]]" = [(tree, ())]
    while stack:
        node, scopes = stack.pop()
        if isinstance(node, _SCOPE_NODES):
            scopes = (*scopes, id(node))
        asked = _asked_for(node, tree)
        if asked is not None:
            for scope_id in scopes:
                out.setdefault(scope_id, {}).setdefault(asked[0], set()).add(asked[1])
        for child in child_nodes(node):
            stack.append((child, scopes))
    return out


def _alias_candidates(binding: _Binding, file: Path, dirs: Sequence[Path], resolver: _Resolver) -> "tuple[str, list[_Candidate]]":
    """``(dotted display name, candidate sources)`` of the module an import binding names; no candidates for a non-first-party or non-module target.

    Within one scan the search directories are a function of the importing directory, so the answer is memoised per (binding, directory).
    """
    memo_key = (binding.level, binding.module, binding.member, file.parent)
    cached = resolver.alias_memo.get(memo_key)
    if cached is None:
        cached = _alias_candidates_uncached(binding, file, dirs, resolver)
        resolver.alias_memo[memo_key] = cached
    return cached


def _alias_candidates_uncached(binding: _Binding, file: Path, dirs: Sequence[Path], resolver: _Resolver) -> "tuple[str, list[_Candidate]]":
    prefix = "." * binding.level
    bases = [_climb(file.parent, binding.level)] if binding.level else _search_folders(binding, file, dirs, resolver)
    if not binding.member:
        return prefix + binding.module, resolver.candidates_in(bases, binding.module) or resolver.out_of_reach(binding.module, dirs)
    dotted = f"{binding.module}.{binding.member}" if binding.module else binding.member
    # `from pkg import name`: a name the package binds wins over a same-named submodule file.
    holders = (
        resolver.candidates_in(bases, binding.module)
        if binding.module
        else [_Candidate(b / "__init__.py", "package") for b in bases if (b / "__init__.py").is_file()]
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
    own = [] if (file.parent / "__init__.py").is_file() else [file.parent]
    if own and resolver.candidates_in(own, binding.module):
        return own
    if binding.module.partition(".")[0] in stdlib_names():  # `import io` is the standard library's, whatever a scanned package calls its modules
        return [folder for folder in dirs if not (folder / "__init__.py").is_file()]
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


def _bindings_of(scopes: "list[_Scope]", written: "Union[ast.expr, str]") -> "Iterator[_Binding]":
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
    scopes = list(_scopes_of(tree))
    found: "list[tuple[ast.Attribute, Optional[_Binding], _Scope]]" = []
    for scope in scopes:
        for node, shadow in scope.own:
            if not (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load) and isinstance(node.value, ast.Name)) or node.attr.startswith("__"):
                continue
            owner = _binder(scope, node.value.id, shadow)
            if owner is None:
                continue
            binding, rebound = _single_binding(owner.bindings[node.value.id])
            if binding is not None or rebound:
                found.append((node, binding, owner))
    if not found:
        return _FileReads([], [])
    # What the file does on purpose: looked for only where the text can hold it.
    text = spelled_out(parsed.source)
    guarded = _guarded_ids(tree) if "AttributeError" in text else set()
    asked = _asked_by_scope(tree) if any(word in text for word in ("hasattr", "dir", "vars", "__dict__")) else {}
    reads = [
        _Read(node.lineno, node.value.id, node.attr, binding, id(node) in guarded, node.attr in asked.get(id(owner.node), {}).get(node.value.id, ()))  # type: ignore[attr-defined]
        for node, binding, owner in found
    ]
    names = {read.attr for read in reads}
    given = [(attr, getattr(module, "id", ""), list(_bindings_of(scopes, module))) for module, attr in _given_names(tree) if attr in names]
    return _FileReads(reads, given)


class _File:
    """One file while it is judged."""

    def __init__(self, found: _FileReads, rel: str, path: Path, dirs: Sequence[Path], resolver: _Resolver, report: AttributeReport) -> None:
        self.found, self.rel, self.path, self.dirs, self.resolver, self.report = found, rel, path, dirs, resolver, report
        self.skipped: "set[tuple[str, str, str]]" = set()

    def candidates(self, binding: _Binding) -> "tuple[str, list[_Candidate]]":
        return _alias_candidates(binding, self.path, self.dirs, self.resolver)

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
                init_files[directory] = (directory / "__init__.py").is_file()
            return init_files[directory]

        scan_dirs = [Path(r) for r in root_list if Path(r).is_dir()]
        # Behind the roots themselves, so that a module found below one of them is named in a message as before.
        scan_dirs += [folder for root in scan_dirs for folder in (_anchor(resolve_cached(root) / "__init__.py", is_package), root / "src") if folder.is_dir()]
        anchors = [_anchor(resolve_cached(parsed.path), is_package) for parsed in scan.files]
        for parsed, anchor in zip(scan.files, anchors):
            resolver.scanned.setdefault(resolve_cached(parsed.path).relative_to(anchor).parts[0].removesuffix(".py"), anchor)
        for parsed, anchor in zip(scan.files, anchors):
            resolved = resolve_cached(parsed.path)
            # A file inside a package is never a bare-name source for its own directory: `import io` in mlframe/training/ means the stdlib module.
            pkg_dirs = [] if is_package(resolved.parent) else [parsed.path.parent]
            _scan_file(_File(reads[resolved], parsed.rel, resolved, _dedupe([anchor, *pkg_dirs, *extra, *scan_dirs]), resolver, report))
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
