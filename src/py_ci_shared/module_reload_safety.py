"""Shared check: no module is reloaded or dropped from ``sys.modules`` without a restore in the same scope.

``importlib.reload(m)``, ``del sys.modules[name]`` and ``sys.modules.pop(name)`` rebind a module's top-level
names. Every file that did ``from m import Cls`` at load keeps the OLD ``Cls``; a lazy import inside a
function gets the NEW one. The two disagree on class identity, which breaks ``isinstance``, class-attribute
caches and idempotent-install markers in unrelated later tests, and shows up as an intermittent failure
far from its cause (mlframe's 2026-05-22 fit-cache incident).

Three repos carried a copy: mlframe and glossum scanned tests with an AST, scope-aware check; autopsia
banned the primitives outright in production code. Both halves are here:

* ``find_unpaired_reloads`` -- in tests, each primitive needs a restore reachable from its OWN function or
  fixture (or an enclosing function): a write-back of a SNAPSHOT (``sys.modules[...] = saved`` /
  ``sys.modules.update(saved)`` / ``mod.__dict__.update(saved)``, where ``saved`` was read from ``sys.modules`` or
  a module ``__dict__``), an ``addfinalizer(...)`` whose callable does one of those, ``patch.dict(sys.modules)``, a requested restoring fixture (from
  the file or a ``conftest.py``, by argument or ``usefixtures``), or an autouse one whose scope covers the site.
  Installing a fake (``sys.modules["m"] = object()``) is not a restore, neither is a ``subprocess.run`` next
  to an in-process reload, and neither is a SECOND reload: it mints a third set of class objects instead of putting the
  originals back, so a model pickled afterwards carries them by value. Whole-file matching was the earlier heuristic and passed a file whose restore sat in
  an unrelated function.
* ``find_reloads_in_code`` -- outside tests there is no fixture to restore anything, so any use is flagged.

A module that owns a mutable singleton (cache, registry, lock) is not repaired by a ``__dict__`` restore,
because importers captured the old object; name such modules in ``singleton_modules`` and an unpaired
site in a file that names one is reported with that warning, since only a subprocess repairs it.
"""

from __future__ import annotations
from ._core.outcome import entries_word

import ast
import re
from ._core.unparse import unparse_stable
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

from ._core import DEFAULT_EXCLUDE, ImportAliases, child_nodes, relative_posix
from ._core.node_index import nodes_of, walk as _fast_walk
from ._core.source import resolve_cached, source_segment, spelled_out
from ._text_ratchet import is_test_path
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = [
    "ReloadSite",
    "assert_no_reloads_in_code",
    "assert_no_unpaired_reloads",
    "find_reloads_in_code",
    "find_unpaired_reloads",
    "reload_primitive",
]

_RELOADERS = frozenset({"importlib.reload", "imp.reload"})
_FuncDef = Union[ast.FunctionDef, ast.AsyncFunctionDef]


@dataclass(frozen=True)
class ReloadSite:
    path: str
    line: int
    primitive: str
    singleton: bool = False
    text: str = ""

    def __str__(self) -> str:
        return f"{self.path}:{self.line} ({self.primitive})" + ("  [reloads a singleton-owning module: needs a subprocess]" if self.singleton else "")


_SOURCE_HINTS = re.compile(r"reload|modules")


def _is_sys_modules(node: ast.AST, aliases: Optional[ImportAliases] = None) -> bool:
    if aliases is not None:
        return "sys.modules" in aliases.qualified_names(node)
    return isinstance(node, ast.Attribute) and node.attr == "modules" and isinstance(node.value, ast.Name) and node.value.id == "sys"


def reload_primitive(node: ast.AST, aliases: Optional[ImportAliases] = None) -> "str | None":
    """The primitive *node* is, if any. With *aliases* (from the node's module), ``from importlib import reload``,
    ``import importlib as il`` and ``import sys as _sys`` are resolved; without, only the literal spellings match."""
    if isinstance(node, ast.Call):
        func = node.func
        if aliases is not None:
            if not _RELOADERS.isdisjoint(aliases.qualified_names(func)):
                return "importlib.reload"
        elif isinstance(func, ast.Attribute) and func.attr == "reload" and isinstance(func.value, ast.Name) and func.value.id == "importlib":
            return "importlib.reload"
        if isinstance(func, ast.Attribute) and func.attr == "pop" and _is_sys_modules(func.value, aliases):
            return "sys.modules.pop"
        if isinstance(func, ast.Attribute) and func.attr == "clear" and not node.args and _is_sys_modules(func.value, aliases):
            return "sys.modules.clear"
        if (
            isinstance(func, ast.Name)
            and func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "reload"
            and (aliases.qualified_name(node.args[0]) if aliases is not None else getattr(node.args[0], "id", None)) in {"importlib", "imp"}
        ):
            return "importlib.reload"  # getattr(importlib, "reload")
    if (
        isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and node.value.value is None
        and any(isinstance(t, ast.Subscript) and _is_sys_modules(t.value, aliases) for t in node.targets)
    ):
        return "sys.modules[...] = None"
    if isinstance(node, ast.Delete) and any(isinstance(t, ast.Subscript) and _is_sys_modules(t.value, aliases) for t in node.targets):
        return "del sys.modules"
    return None


# ---------------------------------------------------------------------------------------------------------------------
# what counts as a restore


def _mentions_snapshot_source(node: ast.AST, aliases: ImportAliases) -> bool:
    """Does *node* read ``sys.modules`` or a module ``__dict__`` / ``vars(module)``? Such a value is a snapshot."""
    for sub in _fast_walk(node):
        if _is_sys_modules(sub, aliases):
            return True
        if isinstance(sub, ast.Attribute) and sub.attr == "__dict__":
            return True
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "vars" and sub.args:
            return True
    return False


def _bound_names(target: ast.AST) -> Iterator[str]:
    for sub in nodes_of(target, ast.Name):
        if isinstance(sub, ast.Name):
            yield sub.id


def _snapshots(scope: ast.AST, aliases: ImportAliases) -> set[str]:
    """Names bound in *scope* from a ``sys.modules`` or module-``__dict__`` read."""
    out: set[str] = set()
    for sub in nodes_of(scope, ast.Assign, ast.AnnAssign, ast.NamedExpr):
        if isinstance(sub, ast.Assign) and _mentions_snapshot_source(sub.value, aliases):
            for target in sub.targets:
                out.update(_bound_names(target))
        elif isinstance(sub, (ast.AnnAssign, ast.NamedExpr)) and sub.value is not None and _mentions_snapshot_source(sub.value, aliases):
            out.update(_bound_names(sub.target))
    return out


def _uses(node: ast.AST, names: set[str]) -> bool:
    return any(isinstance(sub, ast.Name) and sub.id in names for sub in _fast_walk(node))


class _Restores:
    """Decides whether a scope undoes a reload: snapshot-sourced writes back, finalizers that do, finally reloads."""

    def __init__(self, tree: ast.AST, aliases: ImportAliases) -> None:
        self.aliases = aliases
        self.defs: dict[str, list[_FuncDef]] = {}
        for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.defs.setdefault(node.name, []).append(node)

    def has_restore(self, scope: ast.AST, snapshots: Optional[set[str]] = None, *, depth: int = 0) -> bool:
        snaps = set(snapshots or ()) | _snapshots(scope, self.aliases)
        return any(self._restores_at(sub, snaps, depth) for sub in _fast_walk(scope))

    def _restores_at(self, sub: ast.AST, snaps: set[str], depth: int) -> bool:
        if isinstance(sub, ast.Assign) and any(isinstance(t, ast.Subscript) and _is_sys_modules(t.value, self.aliases) for t in sub.targets):
            return _uses(sub.value, snaps)
        if isinstance(sub, (ast.For, ast.If, ast.While)):  # `if k not in saved: del sys.modules[k]` restores by deleting what the snapshot lacks
            return self._snapshot_guarded_delete(sub, snaps)
        return isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and self._call_restores(sub, sub.func, snaps, depth)

    def _call_restores(self, call: ast.Call, f: ast.Attribute, snaps: set[str], depth: int) -> bool:
        if f.attr == "update" and (_is_sys_modules(f.value, self.aliases) or (isinstance(f.value, ast.Attribute) and f.value.attr == "__dict__")):
            return any(_uses(arg, snaps) for arg in call.args)
        if f.attr == "addfinalizer":
            return bool(call.args) and depth < 3 and self._finalizer_restores(call.args[0], snaps, depth)
        if f.attr == "dict" and self.aliases.qualified_name(f) in ("unittest.mock.patch.dict", "mock.patch.dict"):
            return bool(call.args) and _is_sys_modules(call.args[0], self.aliases)
        return False

    def _snapshot_guarded_delete(self, loop: ast.AST, snaps: set[str]) -> bool:
        """A loop or branch whose test or iterable reads a snapshot and whose body deletes from ``sys.modules``."""
        header = loop.iter if isinstance(loop, ast.For) else loop.test  # type: ignore[attr-defined]
        return _uses(header, snaps) and any(isinstance(d, ast.Delete) and reload_primitive(d, self.aliases) for d in _fast_walk(loop))

    def _finalizer_restores(self, arg: ast.AST, snaps: set[str], depth: int) -> bool:
        if isinstance(arg, ast.Lambda):
            return self.has_restore(arg.body, snaps, depth=depth + 1)
        if isinstance(arg, ast.Name):
            return any(self.has_restore(d, snaps, depth=depth + 1) for d in self.defs.get(arg.id, ()))
        if isinstance(arg, ast.Call):  # functools.partial(sys.modules.update, saved)
            return any(_uses(a, snaps) for a in arg.args) and any(
                isinstance(a, ast.Attribute) and a.attr == "update" and _is_sys_modules(a.value, self.aliases) for a in arg.args
            )
        return False


# ---------------------------------------------------------------------------------------------------------------------
# fixtures


def _fixture_flags(func: _FuncDef, aliases: Optional[ImportAliases] = None) -> "tuple[bool, bool]":
    is_fixture = is_autouse = False
    for dec in func.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        qualified = aliases.qualified_name(target) if aliases is not None else None
        if qualified in ("pytest.fixture", "pytest_asyncio.fixture") or (
            (isinstance(target, ast.Attribute) and target.attr == "fixture") or (isinstance(target, ast.Name) and target.id == "fixture")
        ):
            is_fixture = True
        if isinstance(dec, ast.Call) and any(kw.arg == "autouse" and isinstance(kw.value, ast.Constant) and kw.value.value for kw in dec.keywords):
            is_autouse = True
    return is_fixture, is_autouse


def _usefixtures(decorators: "list[ast.expr]", aliases: ImportAliases) -> set[str]:
    out: set[str] = set()
    for dec in decorators:
        for sub in nodes_of(dec, ast.Call):
            if isinstance(sub, ast.Call) and (aliases.qualified_name(sub) or "").endswith("mark.usefixtures"):
                out.update(a.value for a in sub.args if isinstance(a, ast.Constant) and isinstance(a.value, str))
    return out


@dataclass
class _FixtureScope:
    """Restoring fixtures visible from one file: by name (requestable) and autouse (applied without a request)."""

    restoring: set[str]
    autouse: bool


def _conftest_fixtures(parsed_by_path: "dict[Path, tuple[ast.Module, ImportAliases]]") -> "dict[Path, _FixtureScope]":
    """Per conftest directory: its restoring fixture names, and whether one of them is autouse."""
    out: dict[Path, _FixtureScope] = {}
    for path, (tree, aliases) in parsed_by_path.items():
        if path.name != "conftest.py":
            continue
        restores = _Restores(tree, aliases)
        scope = _FixtureScope(set(), False)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                is_fixture, is_autouse = _fixture_flags(node, aliases)
                if is_fixture and restores.has_restore(node):
                    scope.restoring.add(node.name)
                    scope.autouse = scope.autouse or is_autouse
        out[resolve_cached(path.parent)] = scope
    return out


def _parents(tree: ast.AST) -> "dict[ast.AST, ast.AST]":
    parents: dict[ast.AST, ast.AST] = {}
    for node in _fast_walk(tree):
        for child in child_nodes(node):
            parents[child] = node
    return parents


def _chain(node: ast.AST, parents: "dict[ast.AST, ast.AST]") -> "list[ast.AST]":
    """Enclosing functions and classes of *node*, innermost first."""
    out: list[ast.AST] = []
    cur = parents.get(node)
    while cur is not None:
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append(cur)
        cur = parents.get(cur)
    return out


def _restoring_fixtures_in(body: "list[ast.stmt]", restores: _Restores, aliases: ImportAliases) -> "tuple[set[str], bool]":
    names: set[str] = set()
    autouse = False
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            is_fixture, is_autouse = _fixture_flags(node, aliases)
            if is_fixture and restores.has_restore(node):
                names.add(node.name)
                autouse = autouse or is_autouse
    return names, autouse


def _unparsed_site(problem: object) -> ReloadSite:
    return ReloadSite(getattr(problem, "rel"), getattr(problem, "line"), f"{getattr(problem, 'kind')}: {getattr(problem, 'message')}")


def _dir_fixtures(path: Path, root: Path, conftests: "dict[Path, _FixtureScope]") -> "tuple[set[str], bool]":
    """Restoring fixtures visible from the conftest files between *path*'s directory and *root*, and whether one is autouse."""
    visible: set[str] = set()
    dir_autouse = False
    here = resolve_cached(path).parent
    while True:
        scope = conftests.get(here)
        if scope is not None:
            visible |= scope.restoring
            dir_autouse = dir_autouse or scope.autouse
        if here == root or here.parent == here:
            break
        here = here.parent
    return visible, dir_autouse


def _pytestmark_fixtures(tree: ast.Module, aliases: ImportAliases) -> set[str]:
    uses: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in statement.targets):
            uses |= _usefixtures([statement.value], aliases)
    return uses


@dataclass
class _FileContext:
    """What can restore a reload in one test file, gathered once per file."""

    tree: ast.Module
    aliases: ImportAliases
    restores: _Restores
    parents: "dict[ast.AST, ast.AST]"
    visible: set[str]
    module_autouse: bool
    module_uses: set[str]


def _file_context(tree: ast.Module, aliases: ImportAliases) -> _FileContext:
    restores = _Restores(tree, aliases)
    module_names, module_autouse = _restoring_fixtures_in(tree.body, restores, aliases)
    return _FileContext(tree, aliases, restores, _parents(tree), module_names, module_autouse, _pytestmark_fixtures(tree, aliases))


def _unpaired_in_file(node: ast.AST, ctx: _FileContext) -> "Optional[set[str]]":
    """``None`` when the file itself restores after the reload at *node*; else the fixtures the site requests, one of which a ``conftest.py`` may define."""
    chain = _chain(node, ctx.parents)
    functions = [c for c in chain if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef))]
    classes = [c for c in chain if isinstance(c, ast.ClassDef)]
    requested = set(ctx.module_uses)
    class_autouse = False
    class_visible: set[str] = set()
    for cls in classes:
        requested |= _usefixtures(cls.decorator_list, ctx.aliases)
        names, autouse = _restoring_fixtures_in(cls.body, ctx.restores, ctx.aliases)
        class_visible |= names
        class_autouse = class_autouse or autouse
    for func in functions:
        requested |= {a.arg for a in func.args.args + func.args.kwonlyargs}
        requested |= _usefixtures(func.decorator_list, ctx.aliases)
    snapshots: set[str] = set()
    for func in reversed(functions):
        snapshots |= _snapshots(func, ctx.aliases)
    paired = (
        ctx.module_autouse
        or class_autouse
        or bool(requested & (ctx.visible | class_visible))
        or any(ctx.restores.has_restore(func, snapshots) for func in functions)
    )
    return None if paired else requested


def _unpaired_sites(parsed: ParsedFile, singletons: "tuple[str, ...]") -> "Iterator[tuple[Path, set[str], ReloadSite]]":
    """The reload sites *parsed* does not pair itself, each with the fixtures its test requests."""
    text = spelled_out(parsed.source)
    if not _SOURCE_HINTS.search(text):
        return  # every primitive spells `reload` or `modules`, whatever the alias
    aliases = ImportAliases.from_tree(parsed.tree, scoped=True)
    sites = [(node, prim) for node in _fast_walk(parsed.tree) for prim in [reload_primitive(node, aliases)] if prim is not None]
    if not sites:
        return
    ctx = _file_context(parsed.tree, aliases)
    singleton = any(m in text for m in singletons)
    for node, prim in sites:
        requested = _unpaired_in_file(node, ctx)
        if requested is not None:
            yield parsed.path, requested, ReloadSite(parsed.rel, getattr(node, "lineno", 0), prim, singleton, _statement_text(parsed.source, node))


def _find_check(
    tests_dir: Path,
    *,
    stub_only_files: Iterable[str] = (),
    singleton_modules: Iterable[str] = (),
    min_files: int = 0,
    allow_unparsed: bool = False,
) -> FileCheck:
    exempt = frozenset(stub_only_files)
    singletons = tuple(singleton_modules)
    conftests: "dict[Path, _FixtureScope]" = {}
    # sites the file does not pair itself, with the fixtures they request: a conftest above, read at any point of the walk, can still pair them
    pending: "list[tuple[Path, set[str], ReloadSite]]" = []

    def visit(parsed: ParsedFile) -> None:
        rel = parsed.rel
        is_conftest = parsed.path.name == "conftest.py"
        if is_conftest:
            conftests.update(_conftest_fixtures({parsed.path: (parsed.tree, ImportAliases.from_tree(parsed.tree, scoped=True))}))
        if rel in exempt:
            return
        pending.extend(_unpaired_sites(parsed, singletons))

    def finish(scan: ScanResult) -> "list[ReloadSite]":
        if min_files:
            scan.check_floor()
        root = tests_dir.resolve()
        out: list[ReloadSite] = [_unparsed_site(p) for p in (() if allow_unparsed else scan.unparsed) if p.rel not in exempt]
        for path, requested, site in pending:
            visible, dir_autouse = _dir_fixtures(path, root, conftests)
            if not (dir_autouse or requested & visible):
                out.append(site)
        return out

    return FileCheck(tests_dir, visit, finish, min_files=min_files, exclude=DEFAULT_EXCLUDE)


def find_unpaired_reloads(
    tests_dir: Path,
    *,
    stub_only_files: Iterable[str] = (),
    singleton_modules: Iterable[str] = (),
    min_files: int = 0,
    allow_unparsed: bool = False,
) -> list[ReloadSite]:
    """Reload sites under *tests_dir* with no restore reachable from their own scope (paths relative to it).

    A site is paired when an enclosing function (any level) restores from a snapshot, requests a restoring fixture
    (argument or ``usefixtures``, defined in the file or a ``conftest.py`` above it), or runs under a restoring
    autouse fixture whose scope covers it (module, its class, or a conftest directory). ``stub_only_files`` exempts
    files that reload only stub modules of their own; ``singleton_modules`` marks sites in a file that names one of
    those modules. A file that cannot be parsed is returned as a site whose primitive says so. A missing
    *tests_dir* raises :class:`py_ci_shared._core.CorpusError`.
    """
    return run_check(
        _find_check(tests_dir, stub_only_files=stub_only_files, singleton_modules=singleton_modules, min_files=min_files, allow_unparsed=allow_unparsed)
    )


def _statement_text(source: str, node: ast.AST) -> str:
    return " ".join((source_segment(source, node) or unparse_stable(node)).split())


def find_reloads_in_code(roots: Iterable[Path], repo_root: Path, *, allowed: Iterable["tuple[str, Union[int, str]]"] = ()) -> list[ReloadSite]:
    """Every primitive under production *roots* (no fixture can restore there), minus an explicit allowlist.

    *allowed* entries are ``(repo-relative path, statement text)`` -- the primitive's source, whitespace-collapsed,
    which survives edits above it -- or the older ``(path, line)``. A missing root raises
    :class:`py_ci_shared._core.CorpusError`; an unparsable file is returned as a site whose primitive says so. Use
    :func:`assert_no_reloads_in_code` to also fail on allowlist entries that match nothing.
    """
    return _reloads_in_code(roots, repo_root, allowed=allowed)[0]


def _reloads_check(roots: Iterable[Path], repo_root: Path, *, allowed: Iterable["tuple[str, Union[int, str]]"] = (), allow_unparsed: bool = False) -> FileCheck:
    """The check whose ``finish`` returns ``(sites, parsed file count)``; each root is a corpus of its own."""
    ok = frozenset(tuple(entry) for entry in allowed)
    parts: "list[tuple[list[ReloadSite], list[str], list[ScanResult]]]" = []

    def corpus(root: Path) -> FileCheck:
        sites: list[ReloadSite] = []
        judged: list[str] = []
        scans: "list[ScanResult]" = []
        parts.append((sites, judged, scans))

        def visit(parsed: ParsedFile) -> None:
            rel = relative_posix(parsed.path, repo_root)
            if is_test_path(rel):  # a test module reloading its own stubs is judged by find_unpaired_reloads, not as production code
                return
            judged.append(rel)
            if not _SOURCE_HINTS.search(spelled_out(parsed.source)):
                return  # every primitive spells `reload` or `modules`, whatever the alias (the test-side scan below already relies on it)
            aliases = ImportAliases.from_tree(parsed.tree, scoped=True)
            for node in nodes_of(parsed.tree, ast.Call, ast.Assign, ast.Delete):  # the only node types a primitive is
                prim = reload_primitive(node, aliases)
                if prim is None:
                    continue
                line = getattr(node, "lineno", 0)
                text = _statement_text(parsed.source, node)
                if (rel, line) not in ok and (rel, text) not in ok:
                    sites.append(ReloadSite(rel, line, prim, text=text))

        return FileCheck(Path(root), visit, scans.append, rel_root=Path(repo_root), min_files=0, exclude=DEFAULT_EXCLUDE)

    def finish(_scan: ScanResult) -> "tuple[list[ReloadSite], int]":
        out: list[ReloadSite] = []
        for sites, _judged, scans in parts:
            unparsed = () if allow_unparsed else scans[0].unparsed
            out.extend(s for s in (_unparsed_site(p) for p in unparsed) if (s.path, s.line) not in ok and not is_test_path(s.path))
            out.extend(sites)
        return out, sum(len(judged) for _sites, judged, _scans in parts)

    corpora = [corpus(root) for root in roots]
    # the check itself reads nothing: every root is a corpus beside it
    return FileCheck([], lambda parsed: None, finish, min_files=0, also=tuple(corpora))


def _reloads_in_code(
    roots: Iterable[Path], repo_root: Path, *, allowed: Iterable["tuple[str, Union[int, str]]"] = (), allow_unparsed: bool = False
) -> "tuple[list[ReloadSite], int]":
    """``(sites, parsed file count)`` for :func:`find_reloads_in_code`."""
    return run_check(_reloads_check(roots, repo_root, allowed=allowed, allow_unparsed=allow_unparsed))


def _assert_code_check(
    roots: Iterable[Path],
    repo_root: Path,
    *,
    allowed: Iterable["tuple[str, Union[int, str]]"] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    import pytest

    entries = [tuple(entry) for entry in allowed]  # a TOML entry arrives as a list, which is not hashable
    roots = list(roots)

    def report(result: "tuple[list[ReloadSite], int]") -> None:
        unexcused, parsed_count = result
        present = {(s.path, s.line) for s in unexcused} | {(s.path, s.text) for s in unexcused}
        sites = [s for s in unexcused if (s.path, s.line) not in set(entries) and (s.path, s.text) not in set(entries)]
        stale = [entry for entry in entries if entry not in present]
        problems: list[str] = []
        if parsed_count < min_files:
            problems.append(f"only {parsed_count} file(s) parsed under {[str(r) for r in roots]}; expected at least {min_files}. The scan lost its subject.")
        if sites:
            problems.append(f"{len(sites)} module reload/unload site(s) in production code:\n  " + "\n  ".join(f"{s}  {s.text}" for s in sites))
        if stale:
            problems.append(f"{len(stale)} allowlist {entries_word(len(stale))} that match no site (remove them):\n  " + "\n  ".join(map(str, stale)))
        if problems:
            pytest.fail("\n".join(problems), pytrace=False)

    return _reloads_check(roots, repo_root, allowed=(), allow_unparsed=allow_unparsed).then(report)


@checked_per_file(_assert_code_check)
def assert_no_reloads_in_code(
    roots: Iterable[Path],
    repo_root: Path,
    *,
    allowed: Iterable["tuple[str, Union[int, str]]"] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on any primitive under *roots* the allowlist does not name, on an allowlist entry that names nothing, and on
    fewer than *min_files* parsed files (a scan that lost its subject)."""
    run_check(_assert_code_check(roots, repo_root, allowed=allowed, min_files=min_files, allow_unparsed=allow_unparsed))


def _assert_check(
    tests_dir: Path,
    *,
    stub_only_files: Iterable[str] = (),
    singleton_modules: Iterable[str] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    import pytest

    exempt = list(stub_only_files)
    stale = [rel for rel in exempt if not (tests_dir / rel).exists()]
    if stale:
        pytest.fail(f"stub-only allowlist entries that no longer exist (an exemption for nothing): {stale}")

    def report(sites: "list[ReloadSite]") -> None:
        if sites:
            pytest.fail(
                f"{len(sites)} reload site(s) with no snapshot/restore in their own function or fixture. Restore in the same "
                "function (finally / addfinalizer), a requested fixture or an autouse one, or isolate it in a subprocess:\n  "
                + "\n  ".join(str(s) for s in sites[:30])
            )

    check = _find_check(tests_dir, stub_only_files=exempt, singleton_modules=singleton_modules, min_files=min_files, allow_unparsed=allow_unparsed)
    return check.then(report)


@checked_per_file(_assert_check)
def assert_no_unpaired_reloads(
    tests_dir: Path,
    *,
    stub_only_files: Iterable[str] = (),
    singleton_modules: Iterable[str] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on an unpaired reload site, an unparsable test file, a stale exemption, or fewer than *min_files* parsed files."""
    run_check(
        _assert_check(tests_dir, stub_only_files=stub_only_files, singleton_modules=singleton_modules, min_files=min_files, allow_unparsed=allow_unparsed)
    )
