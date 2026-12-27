"""A monkeypatch of a name that its module only re-exports changes nothing: the code under test keeps its own binding.

``from mod import NAME`` copies the object into the importing module at import time. A test that patches ``mod.NAME``
replaces the attribute on ``mod``, and every reader that bound the name itself still sees the original. The test passes,
because the code under test never saw the fake, and the assertion it wrote either held by accident or was never checked.

Flagged: a ``monkeypatch.setattr(X, "NAME", ...)``, a ``unittest.mock.patch.object(X, "NAME", ...)`` or a
``patch("pkg.mod.NAME")`` in a test, where ``X`` is a first-party module (``pkg.mod``) and, in that module, ``NAME`` is
inert: it is bound ONLY by import statements (no ``def``, ``class``, assignment, ``for``/``with`` target, ``global``
rebinding or star import at module level), no function body of the module reads it as a bare name, and no function body
in any scanned package module reads it as an attribute of the module object (``mod.NAME``, ``getattr(mod, "NAME")``).

Example, the defect::

    # config_base.py        LIMIT = 100
    # reexport.py           from config_base import LIMIT      <- LIMIT is only imported here
    # service.py            from reexport import LIMIT         <- service keeps its own copy
    #                       def cap(n): return min(n, LIMIT)
    # test_service.py       monkeypatch.setattr(reexport, "LIMIT", 5)   <- reported: changes nothing

The nearest correct code is ``service.py`` reading ``reexport.LIMIT`` at call time (``import reexport`` and
``min(n, reexport.LIMIT)``), which makes ``reexport.LIMIT`` a live patch target and is not reported. Patching
``service.LIMIT`` (the name where it is read) is the other correct form.

Conservative by design: a name the module also rebinds, reads or exposes dynamically (``globals()``, ``vars()``) is live,
so a doubt errs toward silence, never toward a false finding. A patch target that is not a first-party module, or a name
the module does not bind at all, is judged only by the rule below.

Flagged too: a patch with the error switched off (``raising=False``, ``create=True``) of a name that the module does not have at all, which a module split
leaves behind: the call creates the attribute, nothing reads it, and the test runs against the real thing. Silent when the module can have the name by a way this
scan does not see (star import, ``globals()``, ``__getattr__``, ``setattr``, a submodule, a function that reads it as a global) or the test file spells the name
elsewhere.

A route that must stay as it is (a re-export kept for a third party that reads it) is accepted through the baseline,
which can only shrink: ``assert_patch_target_read_at_call(test_paths, package_roots, baseline_path=...)``.

A patch whose reader resolves the name through an accessor this static scan cannot follow (a parent-module bridge such as
``_get_live("NAME")``) is excused in place: put ``# audit-exempt: patch_target_read_at_call -- <reason>`` on the line of the
``monkeypatch`` call (the reason must be at least 20 characters). A marker without one, or naming another check, does not suppress.

Usage::

    from py_ci_shared.patch_target_read_at_call import assert_patch_target_read_at_call

    def test_no_inert_patches():
        assert_patch_target_read_at_call(["tests"], ["src"])
"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

from ._core import Baseline, Finding, ImportAliases, ParsedFile, ScanResult, child_nodes
from ._core import walk as shared_walk
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.packed import PackedFacts, pack
from ._core.shared_helpers import argument, text_of
from ._core.shared_helpers import head_name as _head
from ._core.source import spelled_out

__all__ = ["RULE", "assert_patch_target_read_at_call", "find_inert_patches"]

RULE = "patch-target-read-at-call"
MARKER_CHECK = "patch_target_read_at_call"  # the id an ``audit-exempt`` marker names: that marker's check id allows letters, digits and underscores only

_MOCK_PATCH = "unittest.mock.patch"
_MOCK_PATCH_OBJECT = "unittest.mock.patch.object"
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_DYNAMIC_NAMESPACE_CALLS = frozenset({"globals", "vars"})
_MATCH_BINDERS = tuple(getattr(ast, n) for n in ("MatchAs", "MatchStar") if hasattr(ast, n))  # 3.10+ only


@dataclass(frozen=True)
class _Module:
    name: str
    tree: ast.Module
    aliases: ImportAliases


@dataclass
class _Facts:
    """What one first-party module says about its own module-level names and how its functions reach them."""

    module_bindings: dict[str, tuple[bool, bool]] = field(default_factory=dict)  # name -> (bound by import, bound otherwise)
    star_import: bool = False
    global_names: set[str] = field(default_factory=set)
    function_loads: set[str] = field(default_factory=set)  # bare names read in a function body
    function_attrs: set[str] = field(default_factory=set)  # attribute names read in a function body
    function_qualified: set[str] = field(default_factory=set)  # dotted targets read in a function body (``pkg.mod.NAME``)
    dynamic_namespace: bool = False  # globals()/vars() in a function body: any name may be read
    called: set[str] = field(default_factory=set)  # bare names called anywhere in the module
    reads_as_global: set[str] = field(default_factory=set)  # names a function reads and does not bind itself: a local ``import time`` hides the module's name


def _module_name(rel: str) -> str:
    """``pkg/sub/mod.py`` -> ``pkg.sub.mod``; ``pkg/sub/__init__.py`` -> ``pkg.sub``."""
    parts = rel[: -len(".py")].split("/") if rel.endswith(".py") else rel.split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(p for p in parts if p)


def _is_package_init(rel: str) -> bool:
    return rel.endswith("__init__.py")


def _module_scope(tree: ast.Module) -> Iterator[ast.AST]:
    """Every node that executes at module scope: function, class and lambda bodies are other scopes and are not entered."""
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(child_nodes(node))


def _names_bound(node: ast.AST) -> tuple[list[str], bool, list[str]]:
    """``(import-bound names, star import, other-bound names)`` for one module-scope node."""
    if isinstance(node, ast.Import):
        return [a.asname or a.name.split(".", 1)[0] for a in node.names], False, []
    if isinstance(node, ast.ImportFrom):
        if any(a.name == "*" for a in node.names):
            return [], True, []
        return [a.asname or a.name for a in node.names], False, []
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [], False, [node.name]
    if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
        return [], False, [node.id]
    if isinstance(node, ast.ExceptHandler) and node.name:
        return [], False, [node.name]
    if isinstance(node, _MATCH_BINDERS) and node.name:
        return [], False, [node.name]
    return [], False, []


def _record_module_scope(facts: _Facts, tree: ast.Module) -> None:
    for node in _module_scope(tree):
        by_import, star, otherwise = _names_bound(node)
        facts.star_import = facts.star_import or star
        for name in by_import:
            _, other = facts.module_bindings.get(name, (False, False))
            facts.module_bindings[name] = (True, other)
        for name in otherwise:
            imported, _ = facts.module_bindings.get(name, (False, False))
            facts.module_bindings[name] = (imported, True)


def _record_getattr(facts: _Facts, module: _Module, node: ast.Call) -> None:
    target = module.aliases.qualified_name(node.args[0])
    attr = text_of(node.args[1], module.tree)
    if attr is not None:
        facts.function_attrs.add(attr)  # `getattr(sys.modules.get(pkg), NAME)`: a read through any object
        if target is not None:
            facts.function_qualified.add(f"{target}.{attr}")


def _record_function_reads(facts: _Facts, module: _Module, func: ast.AST) -> None:
    loaded: set[str] = set()
    bound: set[str] = set()
    for node in shared_walk(func):
        if isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Load):
                bound.add(node.id)
                continue
            loaded.add(node.id)
            facts.function_loads.add(node.id)
            facts.dynamic_namespace = facts.dynamic_namespace or node.id in _DYNAMIC_NAMESPACE_CALLS
        elif isinstance(node, ast.Attribute):
            facts.function_attrs.add(node.attr)
            qualified = module.aliases.qualified_name(node)
            if qualified is not None:
                facts.function_qualified.add(qualified)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2:
            _record_getattr(facts, module, node)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound.update(a.asname or a.name.split(".", 1)[0] for a in node.names)
            if isinstance(node, ast.ImportFrom):
                # A function-local `from X import NAME` reads the module's NAME at call time.
                facts.function_attrs.update(alias.name for alias in node.names)
    facts.reads_as_global.update(loaded - bound)


def _facts_of(module: _Module) -> _Facts:
    facts = _Facts()
    _record_module_scope(facts, module.tree)
    for node in shared_walk(module.tree):
        if isinstance(node, ast.Global):
            facts.global_names.update(node.names)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            facts.called.add(node.func.id)
        elif isinstance(node, _FUNCTIONS):
            _record_function_reads(facts, module, node)
    return facts


@dataclass
class _Reads:
    """The attribute reads of every first-party module together: what may be read through a module object."""

    attrs: set[str] = field(default_factory=set)
    qualified: set[str] = field(default_factory=set)


def _is_inert(name: str, owner: str, facts: _Facts, reads: _Reads) -> bool:
    """True when patching ``owner.name`` reaches no code: bound only by import here, and never read through the module object."""
    if facts.star_import or facts.dynamic_namespace:
        return False
    by_import, otherwise = facts.module_bindings.get(name, (False, False))
    if not by_import or otherwise:
        return False
    if name in facts.global_names or name in facts.function_loads:
        return False
    # An attribute read anywhere in the package may be read through the module object (`_pkg().NAME` in a helper module).
    return name not in reads.attrs and f"{owner}.{name}" not in reads.qualified


def _is_missing(name: str, owner: str, facts: _Facts, modules: Mapping[str, _Facts]) -> bool:
    """True when the module has no *name* by any way this scan can see."""
    if facts.star_import or facts.dynamic_namespace or name in facts.module_bindings or name in facts.global_names or name.startswith("__"):
        return False
    if f"{owner}.{name}" in modules or "__getattr__" in facts.module_bindings:
        return False
    return not facts.called & {"globals", "vars", "setattr"} and name not in facts.reads_as_global


def _is_silenced(call: ast.Call) -> bool:
    """``raising=False`` or ``create=True``: a name that is not there is made instead of reported."""
    wanted = {"raising": False, "create": True}
    return any(kw.arg in wanted and isinstance(kw.value, ast.Constant) and kw.value.value is wanted[kw.arg] for kw in call.keywords)


def _texts(tree: ast.AST) -> "Counter[str]":
    return Counter(node.value for node in shared_walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str))


def _is_monkeypatch(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == "monkeypatch") or (isinstance(node, ast.Attribute) and node.attr == "monkeypatch")


def _module_expr(node: ast.AST, aliases: ImportAliases) -> Optional[str]:
    """The dotted module a patch target expression names, when its head name is an import (``mod``, ``pkg.mod``)."""
    head = _head(node)
    if head is None or not aliases.is_imported(head):
        return None
    return aliases.qualified_name(node)


def _split_dotted(text: str) -> Optional[tuple[str, str]]:
    module, dot, name = text.rpartition(".")
    return (module, name) if dot and module and name else None


def _patch_target(call: ast.Call, aliases: ImportAliases, tree: ast.Module) -> Optional[tuple[str, str]]:
    """``(module, NAME)`` for a patch call that names a module attribute, or ``None`` for any other call."""
    func = call.func
    on_monkeypatch = isinstance(func, ast.Attribute) and func.attr == "setattr" and _is_monkeypatch(func.value)
    qualified = _MOCK_PATCH_OBJECT if on_monkeypatch else aliases.qualified_name(func)
    if qualified not in (_MOCK_PATCH_OBJECT, _MOCK_PATCH):
        return None
    target, attribute = argument(call, 0, "target"), argument(call, 1, "attribute", "name")
    name = text_of(attribute, tree) if qualified == _MOCK_PATCH_OBJECT else None
    if name is not None and target is not None:
        module = _module_expr(target, aliases)
        if module is not None:
            return module, name
    if qualified == _MOCK_PATCH_OBJECT and not on_monkeypatch:
        return None
    dotted = text_of(target, tree)  # monkeypatch.setattr("pkg.mod.NAME", stub), mock.patch("pkg.mod.NAME")
    return _split_dotted(dotted) if dotted is not None else None


def _root_check(root: Union[str, Path], modules: "PackedFacts[_Facts]", *, allow_unparsed: bool, use_git: Optional[bool]) -> FileCheck:
    """One package root: the facts of each of its modules, added to *modules* under its dotted name (the first root and file to claim a name keeps it)."""
    root_path = Path(root)
    # A root that is itself a package (holds __init__.py) names its modules under its own name: ``dashboard/data.py`` is
    # ``dashboard.data``, the name the code imports it by. A plain source root (``src``) names them from its contents.
    prefix = root_path.name if (root_path / "__init__.py").is_file() else ""
    seen: dict[Path, tuple[str, bytes]] = {}

    def visit(parsed: ParsedFile) -> None:
        name = ".".join(p for p in (prefix, _module_name(parsed.rel)) if p)
        if not name:
            return
        package = name if _is_package_init(parsed.rel) else name.rpartition(".")[0]
        seen[parsed.path] = name, pack(_facts_of(_Module(name, parsed.tree, ImportAliases.from_tree(parsed.tree, package=package or None))))

    def finish(scan: ScanResult) -> None:
        scan.assert_ok(allow_unparsed=allow_unparsed)
        for one in scan.files:
            if one.path in seen:
                modules.add(*seen.pop(one.path))

    return FileCheck(root_path, visit, finish, use_git=use_git, keep_files=True)


@dataclass(frozen=True)
class _Patch:
    """One patch call of a test file that names a module attribute."""

    path: str
    line: int
    module: str
    name: str
    silenced: bool  # raising=False or create=True
    spelled_elsewhere: bool  # the test file has the name as a text outside the patch (only looked up for a silenced one)
    exempt: bool


def _patches_in(parsed: ParsedFile) -> list[_Patch]:
    from .code_audit import is_line_exempt

    if "patch" not in spelled_out(parsed.source):
        return []  # a patch call is `monkeypatch.setattr` or `unittest.mock.patch[.object]`: each spells "patch", whatever alias it came through

    out: list[_Patch] = []
    aliases = ImportAliases.from_tree(parsed.tree)
    src_lines = parsed.lines
    texts: "Optional[Counter[str]]" = None
    for node in shared_walk(parsed.tree):
        if not isinstance(node, ast.Call):
            continue
        target = _patch_target(node, aliases, parsed.tree)
        if target is None:
            continue
        module_name, name = target
        silenced = _is_silenced(node)
        elsewhere = False
        if silenced:
            texts = _texts(parsed.tree) if texts is None else texts
            elsewhere = texts[name] > _texts(node)[name]
        # a reasoned in-place exemption: the reader resolves the name through an accessor this static scan cannot follow
        exempt = is_line_exempt(src_lines, node.lineno, MARKER_CHECK)
        out.append(_Patch(parsed.rel, node.lineno, module_name, name, silenced, elsewhere, exempt))
    return out


def _judge(patches: Iterable[_Patch], modules: Mapping[str, _Facts]) -> list[Finding]:
    reads = _Reads()
    for facts in modules.values():
        reads.attrs |= facts.function_attrs
        reads.qualified |= facts.function_qualified
    out: list[Finding] = []
    for patch in patches:
        module_name, name = patch.module, patch.name
        owner = modules.get(module_name)
        if owner is None:
            continue
        missing = patch.silenced and _is_missing(name, module_name, owner, modules) and not patch.spelled_elsewhere
        if (not missing and not _is_inert(name, module_name, owner, reads)) or patch.exempt:
            continue
        if missing:
            message = f"patch of {module_name}.{name} creates a name that nothing reads: {module_name} has no {name!r}; patch the module where the code now is, and drop raising=False/create=True"
            out.append(Finding(patch.path, patch.line, RULE, message))
            continue
        out.append(
            Finding(
                patch.path,
                patch.line,
                RULE,
                f"patch of {module_name}.{name} changes nothing: {name!r} is only imported into {module_name}, and no function "
                f"reads it through the module; the code under test keeps its own binding. Patch the name where it is read, or "
                f"have the code read {module_name}.{name} at call time",
            )
        )
    return sorted(out, key=lambda f: (f.path, f.line))


def _find_check(
    test_paths: Iterable[Union[str, Path]],
    package_roots: Iterable[Union[str, Path]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    modules: "PackedFacts[_Facts]" = PackedFacts()
    roots = [_root_check(root, modules, allow_unparsed=allow_unparsed, use_git=use_git) for root in package_roots]
    patches: dict[Path, list[_Patch]] = {}

    def visit(parsed: ParsedFile) -> None:
        patches[parsed.path] = _patches_in(parsed)

    def finish(scan: ScanResult) -> list[Finding]:
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return _judge((patch for one in scan.files for patch in patches.get(one.path, ())), modules)

    return FileCheck(list(test_paths), visit, finish, min_files=min_files, use_git=use_git, keep_files=True, also=roots)


def _assert_check(
    test_paths: Iterable[Union[str, Path]],
    package_roots: Iterable[Union[str, Path]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    grow: Optional[bool] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: list[Finding]) -> None:
        guidance = "patch the name where the code under test reads it, or read it as module.NAME at call time"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="patch_target_read_at_call", refresh_command="PY_CI_SHARED_REFRESH=patch_target_read_at_call")
            baseline.enforce(found, refresh=refresh, grow=grow, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} patch-target-read-at-call finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(test_paths, package_roots, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_find_check)
def find_inert_patches(
    test_paths: Iterable[Union[str, Path]],
    package_roots: Iterable[Union[str, Path]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every inert patch in the tests under *test_paths*, sorted by path and line.

    *package_roots* are the directories whose modules are first-party; a module's dotted name is its path relative to its
    root. Raises ``EmptyScanError`` when fewer than *min_files* test files parsed, and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*) in the tests or the packages: a gate that cannot read the code must
    not pass it.
    """
    return run_check(_find_check(test_paths, package_roots, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


@checked_per_file(_assert_check)
def assert_patch_target_read_at_call(
    test_paths: Iterable[Union[str, Path]],
    package_roots: Iterable[Union[str, Path]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    grow: Optional[bool] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any inert patch, or with *baseline_path* on any inert patch the baseline does not accept."""
    run_check(
        _assert_check(
            test_paths,
            package_roots,
            baseline_path=baseline_path,
            refresh=refresh,
            grow=grow,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
