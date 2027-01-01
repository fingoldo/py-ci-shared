"""A module-level dict that functions mutate is shared state, and every mutation of it needs a lock.

A library that can be fitted from several threads (joblib ``backend="threading"``) races on its module-level registries and caches: lost updates, or a double close of a cached resource. Three rules,
all of them coarse on purpose (a reviewable signal, not a race detector):

* ``dict-module-without-lock``: a module has a module-level dict that some function mutates and never constructs a ``Lock``/``RLock``.
* ``dict-mutation-without-lock``: the module does construct one, and a function mutates the dict without any ``with`` block: locked elsewhere, unlocked here, which greps as lock-aware.
* ``dict-mutation-from-another-module``: a function mutates a dict imported from another module of the corpus (directly or through a re-export) without any ``with`` block.

A dict counts whatever its name, and a mutation through a local alias (``c = _REGISTRY; c[k] = v``) is followed. A constant table nobody mutates is not a finding. Any ``with`` block counts, not the
right lock; a helper that mutates under its caller's lock is a false positive to baseline with the caller named.

This is wider than ``module_cache_thread_safety``, which judges non-atomic writes to cache-named dicts only.

Usage in a consumer's meta test::

    from py_ci_shared.module_dict_locking import assert_module_dict_locking

    def test_module_dicts_are_locked():
        assert_module_dict_locking("src/mypkg", baseline_path="the consumer's own baseline file")
"""

from __future__ import annotations

import ast
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

from ._core.packed import LateDict
from ._core.node_index import nodes_of
from ._core.scopes import functions_around
from ._core import Baseline, Finding, ImportAliases
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._core.shared_helpers import assigned, stored_targets

__all__ = [
    "RULES",
    "RULE_CROSS_MODULE",
    "RULE_NO_LOCK",
    "RULE_UNLOCKED",
    "assert_module_dict_locking",
    "find_module_dict_locking",
]

RULE_NO_LOCK = "dict-module-without-lock"
RULE_UNLOCKED = "dict-mutation-without-lock"
RULE_CROSS_MODULE = "dict-mutation-from-another-module"
RULES = (RULE_NO_LOCK, RULE_UNLOCKED, RULE_CROSS_MODULE)
_MUTATING_METHODS = frozenset({"pop", "clear", "setdefault", "update", "popitem", "move_to_end"})
_DICT_MAKERS = frozenset({"dict", "OrderedDict", "defaultdict"})


def _called_name(node: ast.Call, aliases: ImportAliases) -> str:
    """The last part of the called name, as its module spells it."""
    return (aliases.qualified_name(node.func) or str(getattr(node.func, "attr", ""))).rpartition(".")[2]


def _module_dicts(tree: ast.Module, aliases: ImportAliases) -> "dict[str, int]":
    """``{name: line}`` of every top-level binding of a fresh dict-like value."""
    out: "dict[str, int]" = {}
    for node in tree.body:
        for target, value in assigned(node) if isinstance(node, (ast.Assign, ast.AnnAssign)) else ():
            fresh = isinstance(value, ast.Dict) or (isinstance(value, ast.Call) and _called_name(value, aliases) in _DICT_MAKERS)
            if fresh and isinstance(target, ast.Name):
                out.setdefault(target.id, node.lineno)
    return out


def _written_containers(scope: ast.AST) -> "list[tuple[ast.AST, ast.expr]]":
    """``(node, expression)`` for each expression in *scope* whose container the node writes into: a subscript target, or the object of a mutating method call."""
    out: "list[tuple[ast.AST, ast.expr]]" = [
        (call, call.func.value) for call in nodes_of(scope, ast.Call) if isinstance(call.func, ast.Attribute) and call.func.attr in _MUTATING_METHODS
    ]
    for node in nodes_of(scope, ast.Assign, ast.Delete, ast.AugAssign):
        targets = node.targets if isinstance(node, ast.Delete) else stored_targets(node)
        out.extend((node, target) for target in targets if isinstance(target, ast.Subscript))
    return out


def _container_name(node: ast.expr) -> Optional[str]:
    """``d`` for ``d``, ``d[k]`` and ``d[k][j]``; None for the container of an object (``self.d[k]``)."""
    while isinstance(node, ast.Subscript):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _writes_into(tree: ast.Module, names: "set[str]") -> "Iterator[ast.AST]":
    """The nodes that write into a container of one of *names*, or of a name that is given one of those somewhere in the file."""
    pairs = [pair for node in nodes_of(tree, ast.Assign) if isinstance(node.value, ast.Name) for pair in assigned(node)]
    known = names | {target.id for target, value in pairs if isinstance(target, ast.Name) and isinstance(value, ast.Name) and value.id in names}
    for node, container in _written_containers(tree):
        if _container_name(container) in known:
            yield node


def _mutated(func: ast.AST, names: "set[str]") -> "set[str]":
    """The *names* mutated inside *func* (nested functions included), directly or through a local alias."""
    aliases: "dict[str, str]" = {}
    for node in nodes_of(func, ast.Assign):
        if isinstance(node.value, ast.Name) and node.value.id in names:
            aliases.update({t.id: node.value.id for t in node.targets if isinstance(t, ast.Name)})
    hit: "set[str]" = set()
    for _node, target in _written_containers(func):
        name = _container_name(target)
        if name is not None and aliases.get(name, name) in names:
            hit.add(aliases.get(name, name))
    return hit


def _qualname(package: str, rel: str) -> str:
    parts = [package, *rel[: -len(".py")].split("/")]
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _source_module(node: ast.ImportFrom, qualname: str, is_package: bool) -> str:
    if not node.level:
        return node.module or ""
    base = qualname.split(".")
    if not is_package:
        base = base[:-1]
    if node.level > 1:
        base = base[: len(base) - (node.level - 1)]
    return ".".join(base + ([node.module] if node.module else []))


@dataclass
class _Module:
    """What one file contributes: no tree or node is kept."""

    dicts: "dict[str, int]"
    imports: "list[tuple[bool, str, list[tuple[str, str]]]]"  # (top level, source module, [(name, local name)])
    unlocked_functions: "list[tuple[int, str, list[str]]]" = field(default_factory=list)  # functions without `with` mutating an imported name
    own_findings: "list[Finding]" = field(default_factory=list)


def _facts(parsed: ParsedFile, package: str) -> _Module:
    tree, aliases = parsed.tree, ImportAliases.from_tree(parsed.tree)
    qual, is_package = _qualname(package, parsed.rel), parsed.rel.endswith("__init__.py")
    top = {id(node) for node in tree.body}
    imports = [
        (id(node) in top, _source_module(node, qual, is_package), [(a.name, a.asname or a.name) for a in node.names]) for node in nodes_of(tree, ast.ImportFrom)
    ]
    module = _Module(_module_dicts(tree, aliases), imports)
    # Only a function that writes into some container is looked at closer; most write into none.
    imported = {local for _top, _src, names in imports for _name, local in names}
    names = set(module.dicts)
    functions = functions_around(tree, _writes_into(tree, names | imported)) if names or imported else []
    mutations = [(fn, _mutated(fn, names)) for fn in functions] if names else []
    with_block: "dict[int, bool]" = {}

    def has_with(fn: ast.AST) -> bool:
        if id(fn) not in with_block:
            with_block[id(fn)] = bool(nodes_of(fn, ast.With, ast.AsyncWith))
        return with_block[id(fn)]

    shared = {name for _fn, hit in mutations for name in hit}
    locked_module = bool(shared) and any(_called_name(call, aliases) in ("Lock", "RLock") for call in nodes_of(tree, ast.Call))
    if shared and not locked_module:
        module.own_findings.extend(
            Finding(parsed.rel, module.dicts[name], RULE_NO_LOCK, f"module-level dict `{name}` is mutated by a function and the module constructs no Lock/RLock") for name in sorted(shared)
        )
    elif shared:
        module.own_findings.extend(
            Finding(parsed.rel, fn.lineno, RULE_UNLOCKED, f"`{fn.name}` mutates the module-level dict `{name}` without any `with` block, in a module that has a lock")
            for fn, hit in mutations
            if hit and not has_with(fn)
            for name in sorted(hit)
        )
    if imported:
        for fn in functions:
            hit = _mutated(fn, imported)
            if hit and not has_with(fn):
                module.unlocked_functions.append((fn.lineno, fn.name, sorted(hit)))
    return module


def _reexported_dicts(modules: "Mapping[str, _Module]", package: str, index: "dict[str, set[str]]") -> "dict[str, dict[str, str]]":
    """Per module, the dicts of other modules it imports at its top level: local name -> ``module:name``."""
    reexports: "dict[str, dict[str, str]]" = {}
    for rel, module in modules.items():
        for is_top, source, names in module.imports:
            found = {local: f"{source}:{name}" for name, local in names if is_top and name in index.get(source, ())}
            if found:
                reexports.setdefault(_qualname(package, rel), {}).update(found)
    return reexports


def _cross_module(modules: "Mapping[str, _Module]", package: str) -> "list[Finding]":
    index = {_qualname(package, rel): set(m.dicts) for rel, m in modules.items()}
    reexports = _reexported_dicts(modules, package, index)
    out: "list[Finding]" = []
    for rel, module in modules.items():
        origin: "dict[str, str]" = {}
        for _top, source, names in module.imports:
            forwarded = reexports.get(source, {})
            for name, local in names:
                if name in index.get(source, ()):
                    origin[local] = f"{source}:{name}"
                elif name in forwarded:
                    origin[local] = forwarded[name]
        out.extend(
            Finding(rel, line, RULE_CROSS_MODULE, f"`{fn}` mutates `{origin[local]}`, another module's dict, without any `with` block")
            for line, fn, hit in module.unlocked_functions
            for local in hit
            if local in origin
        )
    return out


def _find_check(
    root: Union[str, Path],
    *,
    package_name: Optional[str] = None,
    exclude_parts: "Collection[str]" = (),
    rules: "Collection[str]" = RULES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    unknown = set(rules) - set(RULES)
    if unknown:
        raise ValueError(f"unknown rule(s) {sorted(unknown)}; known: {list(RULES)}")
    package = package_name or Path(root).resolve().name
    skipped, wanted = frozenset(exclude_parts), frozenset(rules)
    modules: "LateDict[str, _Module]" = LateDict()

    def visit(parsed: ParsedFile) -> None:
        if not skipped & set(parsed.rel.split("/")):
            modules[parsed.rel] = _facts(parsed, package)

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        found = [f for m in modules.values() for f in m.own_findings] + _cross_module(modules, package)
        return sorted((f for f in found if f.rule in wanted), key=lambda f: (f.path, f.line, f.rule, f.message))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_module_dict_locking(
    root: Union[str, Path],
    *,
    package_name: Optional[str] = None,
    exclude_parts: "Collection[str]" = (),
    rules: "Collection[str]" = RULES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every unlocked mutation of a module-level dict under *root*, sorted by path and line.

    *package_name* is the import name of *root* (default: its directory name), used to resolve imports between modules. *exclude_parts* are path components to skip. Raises ``EmptyScanError`` when
    fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*).
    """
    found: "list[Finding]" = run_check(
        _find_check(
            root, package_name=package_name, exclude_parts=exclude_parts, rules=rules, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git
        )
    )
    return found


def _assert_check(
    root: Union[str, Path],
    *,
    package_name: Optional[str] = None,
    exclude_parts: "Collection[str]" = (),
    rules: "Collection[str]" = RULES,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: "list[Finding]") -> None:
        guidance = "take the lock that guards the dict (add one in its home module if there is none) across the whole get-or-compute-or-evict sequence"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="module_dict_locking", refresh_command="PY_CI_SHARED_REFRESH=module_dict_locking")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} unlocked module-dict mutation(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    check = _find_check(
        root, package_name=package_name, exclude_parts=exclude_parts, rules=rules, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git
    )
    return check.then(report)


@checked_per_file(_assert_check)
def assert_module_dict_locking(
    root: Union[str, Path],
    *,
    package_name: Optional[str] = None,
    exclude_parts: "Collection[str]" = (),
    rules: "Collection[str]" = RULES,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any unlocked mutation, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(
        _assert_check(
            root,
            package_name=package_name,
            exclude_parts=exclude_parts,
            rules=rules,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
