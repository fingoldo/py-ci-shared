"""Runtime writes to a module-level registry: an entry added after import is missing in every other process.

A registry filled at import time is rebuilt by every interpreter that imports the module. An entry added later, from inside
a function (a transform discovered at fit time, a plugin registered on first use), exists only in the process that ran that
function: a pickled object that names it fails to load anywhere else. The shipped instance was a composite model whose
auto-discovered chain transform was registered during discovery and raised ``UnknownTransformError`` in a new interpreter.

The check flags every function-scope write to a module-level dict whose name contains ``REGISTRY`` (``X[k] = v``,
``X.setdefault``, ``X.update``, ``X.pop``, ``del X[k]``, also through ``mod.X`` or an import alias), except inside

* a registration helper applied as a decorator, or called in a module-scope statement, somewhere in the scanned files
  (it runs at import), and any function nested in one (a decorator factory's inner ``deco``). The helper is matched
  to the module it is imported from, and a call under ``if __name__ == "__main__":`` does not count (it never runs at
  import), or
* a writer the caller lists in ``replay_writers`` with the reason it is replayed on load (reachable from ``__setstate__``
  or a loader), which is the fix for a genuine runtime registration.

Usage from a repository's meta tests::

    from py_ci_shared.runtime_registry_mutation import assert_writes_have_replay

    def test_runtime_registry_writes_have_a_replay():
        assert_writes_have_replay(files=..., repo_root=REPO_ROOT, replay_writers={"reregister_x": "called from __setstate__"})
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union

from ._core.node_index import nodes_of
from ._core import ImportAliases, ParsedFile, ScanResult, child_nodes
from ._core.node_index import walk as _fast_walk
from ._core.perfile import FileCheck, checked_per_file, listed_check, run_check
from ._core.source import spelled_out
from ._core.shared_helpers import assigned_names, is_main_guard
from ._core.vocabulary import MAPPING_CONSTRUCTORS, MAPPING_MUTATORS

__all__ = ["RegistryWrite", "find_runtime_registry_writes", "assert_writes_have_replay"]

_MUTATORS = MAPPING_MUTATORS | {"setdefault", "clear", "__setitem__", "__delitem__"}
_DICT_FACTORIES = MAPPING_CONSTRUCTORS | {"Counter", "ChainMap"}
_FunctionNode = Union[ast.FunctionDef, ast.AsyncFunctionDef]


class RegistryWrite:
    """One function-scope write: where, which registry, and inside which function."""

    __slots__ = ("function", "lineno", "path", "registry")

    def __init__(self, path: str, function: str, lineno: int, registry: str) -> None:
        self.path = path
        self.function = function
        self.lineno = lineno
        self.registry = registry

    def __repr__(self) -> str:
        return f"{self.path}:{self.lineno} {self.function}() writes {self.registry}"


def _module_level_statements(body: Iterable[ast.stmt]) -> Iterator[ast.stmt]:
    """Module-scope statements, descending into ``if``/``try``/``with``/``for``/``while`` blocks but not into defs."""
    for node in body:
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in ("body", "orelse", "finalbody"):
            yield from _module_level_statements(getattr(node, field, None) or [])
        for handler in getattr(node, "handlers", None) or []:
            yield from _module_level_statements(handler.body)


def _is_dict_value(value: ast.expr, aliases: ImportAliases) -> bool:
    if isinstance(value, (ast.Dict, ast.DictComp)):
        return True
    if isinstance(value, ast.Call):
        names = {getattr(value.func, "attr", None) or getattr(value.func, "id", None)}
        qualified = aliases.qualified_name(value)
        if qualified:
            names.add(qualified.rsplit(".", 1)[-1])
        return bool(names & _DICT_FACTORIES)
    return False


def _module_registries(tree: ast.Module) -> set[str]:
    """Names bound at module scope (including inside a module-level ``if``/``try``) to a dict (literal, comprehension,
    ``dict``/``OrderedDict``/``defaultdict``/... however imported) whose name contains ``REGISTRY``."""
    aliases = ImportAliases.from_tree(tree)
    names: set[str] = set()
    for node in _module_level_statements(tree.body):
        names.update(name for name, value in assigned_names(node) if "REGISTRY" in name.upper() and _is_dict_value(value, aliases))
    return names


def _callee_name(node: ast.expr) -> str | None:
    """The called or referenced name of a decorator / call target (``f``, ``mod.f``, ``f(...)``)."""
    target = node.func if isinstance(node, ast.Call) else node
    return target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)


def _module_path(rel: str) -> list[str]:
    parts = [p for p in rel.split("/") if p]
    if parts:
        parts[-1] = parts[-1].rsplit(".", 1)[0]
        if parts[-1] == "__init__":
            parts.pop()
    return parts


class _Helper:
    """A callable run at import: its bare name, and the module it resolves to (``None`` when it is not an import)."""

    __slots__ = ("method", "module", "name", "rel")

    def __init__(self, name: str, module: Optional[list[str]], rel: str, method: bool) -> None:
        self.name, self.module, self.rel, self.method = name, module, rel, method


def _helper_of(node: ast.expr, aliases: ImportAliases, rel: str) -> Optional[_Helper]:
    target = node.func if isinstance(node, ast.Call) else node
    name = _callee_name(target)
    if not name:
        return None
    head: ast.expr = target
    while isinstance(head, ast.Attribute):
        head = head.value
    if isinstance(target, ast.Name) and target.id not in aliases:
        return _Helper(name, None, rel, method=False)  # a function of this same module
    if isinstance(head, ast.Name) and head.id in aliases:
        qualified = aliases.qualified_name(target) or name
        module = [p for p in qualified.lstrip(".").split(".")[:-1] if p]
        return _Helper(name, module, rel, method=False)
    return _Helper(name, None, rel, method=True)  # `obj.register(...)` on a module-level object: a method


def _import_time_helpers(trees: Iterable[Union[ast.Module, tuple[str, ast.Module]]]) -> list[_Helper]:
    """Callables used as decorators on module-scope definitions, or called in a module-scope statement (a
    ``__main__`` guard excluded): they run at import."""
    out: list[_Helper] = []
    for item in trees:
        rel, tree = item if isinstance(item, tuple) else ("", item)
        aliases = ImportAliases.from_tree(tree)
        main_bodies: set[int] = set()
        for node in _module_level_statements(tree.body):
            if is_main_guard(node):
                main_bodies.update(id(n) for n in _fast_walk(node))
                continue
            if id(node) in main_bodies:
                continue
            out.extend(_statement_helpers(node, aliases, rel))
    return out


def _statement_helpers(node: ast.AST, aliases: ImportAliases, rel: str) -> list[_Helper]:
    """Helpers one module-scope statement runs at import: its decorators, and the calls in an expression/assignment."""
    found: list[Optional[_Helper]] = [_helper_of(deco, aliases, rel) for deco in getattr(node, "decorator_list", ())]
    if isinstance(node, (ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign)):
        found.extend(_helper_of(sub, aliases, rel) for sub in _fast_walk(node) if isinstance(sub, ast.Call))
    return [h for h in found if h]


def _runs_at_import(func: "Union[_FunctionNode, _FunctionFacts]", rel: str, in_class: bool, helpers: list[_Helper]) -> bool:
    mine = _module_path(rel)
    for h in helpers:
        if h.name != func.name:
            continue
        if h.method:
            if in_class:
                return True
            continue
        if h.module is None:
            if h.rel == rel and not in_class:
                return True
            continue
        k = min(len(h.module), len(mine))
        if not in_class and k and h.module[-k:] == mine[-k:]:
            return True
    return False


def _registry_names(node: ast.expr, registries: set[str], local_aliases: Mapping[str, str]) -> Optional[str]:
    """The registry *node* refers to: ``_REGISTRY``, an import alias of it, or ``mod._REGISTRY``."""
    if isinstance(node, ast.Name):
        if node.id in registries:
            return node.id
        return local_aliases.get(node.id)
    if isinstance(node, ast.Attribute) and node.attr in registries:
        return node.attr
    return None


def _writes_in(
    func: ast.AST, registries: set[str], local_aliases: Optional[Mapping[str, str]] = None, name_of: "Callable[..., Any]" = _registry_names
) -> "list[tuple[int, Any]]":
    """``(line, name_of(written object))`` for every write inside ``func`` (not in nested defs) whose object *name_of* recognises; by default the registry."""
    aliases = local_aliases or {}
    hits: list[tuple[int, Any]] = []
    stack = list(child_nodes(func))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(child_nodes(node))
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
            reg = name_of(node.value, registries, aliases)
            if reg:
                hits.append((node.lineno, reg))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _MUTATORS:
            reg = name_of(node.func.value, registries, aliases)
            if reg:
                hits.append((node.lineno, reg))
    return hits


def _import_aliases_of(tree: ast.Module, registries: set[str]) -> dict[str, str]:
    """``{"REG": "_REGISTRY"}`` for ``from x import _REGISTRY as REG``."""
    out: dict[str, str] = {}
    for node in nodes_of(tree, ast.ImportFrom):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in registries and alias.asname:
                    out[alias.asname] = alias.name
    return out


def _functions(tree: ast.Module) -> Iterator[tuple[_FunctionNode, bool, list[_FunctionNode]]]:
    """``(function, defined_in_a_class, enclosing functions outermost first)`` for every function in *tree*."""

    # An explicit stack in source order, not recursion: a deep expression in a generated module must not reach the recursion limit.
    pending: list[tuple[ast.AST, bool, list[_FunctionNode]]] = [(child, False, []) for child in reversed(child_nodes(tree))]
    while pending:
        child, in_class, outer = pending.pop()
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield child, in_class, outer
            inner_in_class, inner_outer = False, [*outer, child]
        elif isinstance(child, ast.ClassDef):
            inner_in_class, inner_outer = True, outer
        else:
            inner_in_class, inner_outer = in_class, outer
        pending.extend((grandchild, inner_in_class, inner_outer) for grandchild in reversed(child_nodes(child)))


def _called_names(func: _FunctionNode) -> set[str]:
    """Bare names of the functions *func* calls."""
    return {n.func.id for n in _fast_walk(func) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}


def _candidate_name(node: ast.expr, _registries: set[str], local_aliases: Mapping[str, str]) -> "Optional[tuple[Optional[str], Optional[str]]]":
    """What *node* refers to if the corpus turns out to have a registry by that name: ``(its own name, the name it was imported as)``."""
    if isinstance(node, ast.Name):
        direct = node.id if "REGISTRY" in node.id.upper() else None
        aliased = local_aliases.get(node.id)
        return (direct, aliased) if direct or aliased else None
    if isinstance(node, ast.Attribute) and "REGISTRY" in node.attr.upper():
        return node.attr, None
    return None


class _RegistryLike(set):
    """The names a registry could have; which of them are registries is known once every file has been read."""

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and "REGISTRY" in name.upper()


@dataclass(frozen=True)
class _FunctionFacts:
    name: str
    in_class: bool
    outer: "tuple[int, ...]"  # indices of the enclosing functions of the same file
    called: "set[str]"
    writes: "list[tuple[int, tuple[Optional[str], Optional[str]]]]"  # (line, (own name, imported name))


@dataclass(frozen=True)
class _FileFacts:
    rel: str
    registries: "set[str]"
    helpers: "list[_Helper]"
    functions: "list[_FunctionFacts]"


def _file_facts(parsed: ParsedFile) -> _FileFacts:
    tree = parsed.tree
    helpers = _import_time_helpers([(parsed.rel, tree)])  # of every file: an import-time caller need not mention a registry
    # A write names the registry (or an alias bound by an import that names it): a file that never spells one has neither a registry nor a write.
    if "REGISTRY" not in spelled_out(parsed.source).upper():
        return _FileFacts(parsed.rel, set(), helpers, [])
    aliases = _import_aliases_of(tree, _RegistryLike())
    functions = list(_functions(tree))
    position = {id(func): number for number, (func, _, _) in enumerate(functions)}
    facts = [
        _FunctionFacts(
            func.name,
            in_class,
            tuple(position[id(o)] for o in outer),
            _called_names(func),
            _writes_in(func, set(), aliases, name_of=_candidate_name),
        )
        for func, in_class, outer in functions
    ]
    return _FileFacts(parsed.rel, _module_registries(tree), helpers, facts)


def _run_at_import(f: _FileFacts, helpers_by_name: "dict[str, list[_Helper]]") -> "set[int]":
    """The positions of the functions of *f* that run while a module is imported."""
    functions = f.functions
    # A decorator factory's inner function runs when the (import-time) factory applies it, and so does a function of
    # this module that such code calls (``deco`` calls ``_record``): both are exempt, transitively.
    exempt = {n for n, func in enumerate(functions) if _runs_at_import(func, f.rel, func.in_class, helpers_by_name.get(func.name, []))}
    changed = True
    while changed:
        changed = False
        called = set().union(*(functions[n].called for n in exempt))
        for n, func in enumerate(functions):
            if n not in exempt and (any(o in exempt for o in func.outer) or (not func.in_class and func.name in called)):
                exempt.add(n)
                changed = True
    return exempt


def _writes(files: "list[_FileFacts]") -> list[RegistryWrite]:
    # A registry is usually written through an import (``from .registry import _REGISTRY``), so every module-level
    # ``*REGISTRY*`` dict defined anywhere in the scanned files counts in every file.
    registries: set[str] = set().union(*(f.registries for f in files)) if files else set()
    writes: list[RegistryWrite] = []
    if not registries:
        return writes
    helpers_by_name: dict[str, list[_Helper]] = {}
    for one in files:
        for helper in one.helpers:
            helpers_by_name.setdefault(helper.name, []).append(helper)
    for f in files:
        functions = f.functions
        exempt = _run_at_import(f, helpers_by_name)
        for n, func in enumerate(functions):
            if n in exempt:
                continue
            for line, (own, imported) in func.writes:
                registry = own if own in registries else imported if imported in registries else None
                if registry is not None:
                    writes.append(RegistryWrite(f.rel, func.name, line, registry))
    return sorted(writes, key=lambda w: (w.path, w.lineno))


def _facts_check(files: Iterable[Path], repo_root: Path, report: "Callable[[list[Any], ScanResult], Any]", min_files: int) -> FileCheck:
    return listed_check([Path(p) for p in files], lambda parsed: [_file_facts(parsed)], report, min_files=min_files, rel_root=repo_root)


def _find_check(files: Iterable[Path], repo_root: Path, *, allow_unparsed: bool = False) -> FileCheck:
    def report(facts: "list[_FileFacts]", scan: ScanResult) -> "list[RegistryWrite]":
        if not allow_unparsed:
            scan.check_unparsed()
        return _writes(facts)

    return _facts_check(files, repo_root, report, 1)


def _assert_check(files: Iterable[Path], repo_root: Path, replay_writers: Mapping[str, str], min_files: int = 1, allow_unparsed: bool = False) -> FileCheck:
    def report(facts: "list[_FileFacts]", scan: ScanResult) -> None:
        try:
            scan.check_floor()
        except AssertionError as exc:
            raise AssertionError(f"the scan lost its subject: {exc}") from exc
        if not allow_unparsed:
            scan.check_unparsed()
        empty = sorted(k for k, v in replay_writers.items() if not str(v).strip())
        if empty:
            raise AssertionError(f"replay writers need a reason: {empty}")
        writes = _writes(facts)
        bad = [w for w in writes if w.function not in replay_writers]
        stale = sorted(set(replay_writers) - {w.function for w in writes})
        msgs = []
        if bad:
            msgs.append(
                "runtime writes to a module registry with no load-time replay (the entry will be missing in any other "
                "process that loads an object naming it): " + "; ".join(map(repr, bad))
            )
        if stale:
            msgs.append(f"listed replay writers that no longer write a registry: {stale}")
        if msgs:
            raise AssertionError("\n".join(msgs))

    return _facts_check(files, repo_root, report, min_files)


@checked_per_file(_find_check)
def find_runtime_registry_writes(files: Iterable[Path], repo_root: Path, *, allow_unparsed: bool = False) -> list[RegistryWrite]:
    """Every function-scope write to a module-level ``*REGISTRY*`` dict (defined in any scanned file), outside
    import-time helpers and the functions nested in them. A file outside *repo_root* is keyed by its absolute path.
    Raises ``UnparsedFilesError`` (an ``AssertionError``) when a file cannot be parsed, unless *allow_unparsed*."""
    return run_check(_find_check(files, repo_root, allow_unparsed=allow_unparsed))


@checked_per_file(_assert_check)
def assert_writes_have_replay(
    files: Iterable[Path], repo_root: Path, replay_writers: Mapping[str, str], min_files: int = 1, allow_unparsed: bool = False
) -> None:
    """Fail on a runtime registry write whose function is neither an import-time helper nor a listed replay writer.

    ``replay_writers`` maps a function name to the reason its registrations are replayed on load; an empty reason is
    rejected, and a listed writer that no longer writes anything must be removed. Fewer than *min_files* PARSED files
    fails; a file that cannot be parsed fails too, unless *allow_unparsed*.
    """
    run_check(_assert_check(files, repo_root, replay_writers, min_files, allow_unparsed))
