"""Module-level mutable state that production code writes and no test ever resets or replaces.

WHY. A module-level ``_CACHE = {}`` that a function fills is process-lifetime state. The first test that exercises that function leaves entries behind and the
next test sees them: the suite passes in one order and fails in another, or passes alone and fails in the batch. Every such name needs a test-side reset
(``mod._CACHE.clear()``, ``monkeypatch.setattr(mod, "_CACHE", {})``, an autouse fixture) -- and a name NO test file mentions at all certainly has none.

WHAT IT REPORTS. A module-level name bound to a mutable container (a ``{}``/``[]``/``{...}``/``[...]`` literal, a comprehension, or ``dict()``, ``list()``,
``set()``, ``defaultdict()``, ``OrderedDict()``, ``deque()``, ``Counter()``) that a FUNCTION of the same module mutates (``name[k] = v``, ``del name[k]``,
``name.append/add/update/extend/setdefault/pop/clear/...``, ``name += ...``, or ``global name`` followed by a rebinding), and whose name appears in no file of
*tests_root* -- neither as an attribute (``mod.NAME``), a string (``monkeypatch.setattr(mod, "NAME", ...)``) nor an imported name. A name that tests mention is
taken to be handled: whether the mention really resets it is for review; this gate finds the state nobody even looked at.

NOT REPORTED. Names never mutated from a function (a constant table built at import), and mutations at module level (they run once, at import).

Usage in a consumer's meta test::

    from py_ci_shared.module_state_test_reset import assert_module_state_test_reset

    def test_module_state_has_a_test_side_reset():
        assert_module_state_test_reset(ROOT, ROOT / "tests", baseline_path=HERE / "_module_state_baseline.json")
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional, Union

from ._core.scopes import functions_around
from ._core.node_index import nodes_of
from ._core import DEFAULT_EXCLUDE, Baseline, Finding
from ._core.shared_helpers import assigned_names, stored_targets
from ._core.vocabulary import CONTAINER_CONSTRUCTORS, MAPPING_MUTATORS
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = ["RULE", "assert_module_state_test_reset", "find_module_state_test_reset"]

RULE = "module-state-no-test-reset"

_CONTAINER_CALLS = CONTAINER_CONSTRUCTORS
_MUTATORS = MAPPING_MUTATORS | {"append", "add", "extend", "setdefault", "remove", "discard", "insert", "appendleft", "popleft", "clear"}
_NOT_PRODUCTION = frozenset({"tests", "test", "testing", "scripts", "probes", "benchmarks", "examples", "docs", "migrations"})


def _is_mutable_container(value: ast.expr | None) -> bool:
    """Whether *value* builds an empty-or-not mutable container."""
    if isinstance(value, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)):
        return True
    if isinstance(value, ast.Call):
        func = value.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
        return name in _CONTAINER_CALLS
    return False


def _module_containers(tree: ast.Module) -> dict[str, int]:
    """Module-level names bound to a mutable container, with the line of the binding."""
    out: dict[str, int] = {}
    for stmt in tree.body:
        for name, value in assigned_names(stmt):
            if _is_mutable_container(value):
                out.setdefault(name, stmt.lineno)
    return out


def _written_names(node: ast.AST, declared_global: set[str]) -> list[str]:
    """The names *node* writes to: ``name[k] = v``, ``del name[k]``, a rebinding of a ``global`` name, or a mutator call such as ``name.append(x)``."""
    if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):
        targets = node.targets if isinstance(node, ast.Delete) else stored_targets(node)
        out = []
        for t in targets:
            if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name):
                out.append(t.value.id)
            elif isinstance(t, ast.Name) and t.id in declared_global:
                out.append(t.id)
        return out
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _MUTATORS and isinstance(node.func.value, ast.Name):
        return [node.func.value.id]
    return []


_WRITING = (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete, ast.Call)


def _mutated_in_functions(tree: ast.Module, names: Iterable[str]) -> set[str]:
    """The *names* that some function in the module writes to."""
    wanted = set(names)
    hit: set[str] = set()
    rebound = {name for node in nodes_of(tree, ast.Global) for name in node.names if name in wanted}
    writing = [node for node in nodes_of(tree, *_WRITING) if not wanted.isdisjoint(_written_names(node, rebound))]
    for func in functions_around(tree, writing):
        declared_global = {name for node in nodes_of(func, ast.Global) if isinstance(node, ast.Global) for name in node.names}
        for node in nodes_of(func, *_WRITING):
            hit.update(name for name in _written_names(node, declared_global) if name in wanted)
    return hit


def _names_tests_mention_check(tests_root: Union[str, Path], seen: set[str], scans: "list[ScanResult]", *, use_git: Optional[bool]) -> FileCheck:
    """Collects into *seen* every attribute name, string constant and imported name in the test files."""

    def visit(parsed: ParsedFile) -> None:
        seen.update({node.attr for node in nodes_of(parsed.tree, ast.Attribute)})
        seen.update({node.id for node in nodes_of(parsed.tree, ast.Name)})
        seen.update({node.value for node in nodes_of(parsed.tree, ast.Constant) if isinstance(node.value, str) and node.value.isidentifier()})
        seen.update({node.name.split(".")[-1] for node in nodes_of(parsed.tree, ast.alias)})

    return FileCheck(tests_root, visit, scans.append, min_files=1, exclude=DEFAULT_EXCLUDE - {"tests", "test"}, use_git=use_git)


def _find_check(
    root: Union[str, Path],
    tests_root: Union[str, Path],
    *,
    exclude: Iterable[str] = _NOT_PRODUCTION,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    mentioned: set[str] = set()
    tests_scans: "list[ScanResult]" = []
    # per file: (rel, container -> line, containers written from a function); which of them a test mentions is known once every test file has been read
    written: "list[tuple[str, dict[str, int], set[str]]]" = []

    def visit(parsed: ParsedFile) -> None:
        containers = _module_containers(parsed.tree)
        if containers:
            written.append((parsed.rel, containers, _mutated_in_functions(parsed.tree, containers)))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        tests_scans[0].assert_ok(allow_unparsed=True)
        out = [
            Finding(rel, containers[name], RULE, f"module-level `{name}` is mutated by a function and no test mentions it, so nothing resets it between tests")
            for rel, containers, mutated in written
            for name in sorted(mutated - mentioned)
        ]
        return sorted(out, key=lambda f: (f.path, f.line))

    tests = _names_tests_mention_check(tests_root, mentioned, tests_scans, use_git=use_git)
    exclude = DEFAULT_EXCLUDE | frozenset(exclude)
    return FileCheck(root, visit, finish, min_files=min_files, exclude=exclude, use_git=use_git, also=(tests,))


def find_module_state_test_reset(
    root: Union[str, Path],
    tests_root: Union[str, Path],
    *,
    exclude: Iterable[str] = _NOT_PRODUCTION,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every module-level mutable container a function writes and no file under *tests_root* mentions, sorted by path and line.

    *root* is the production tree; directories named in *exclude* are skipped. Raises ``EmptyScanError`` when fewer than *min_files* production files parsed and
    ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*). The tests directory must hold at least one parsable file.
    """
    return run_check(_find_check(root, tests_root, exclude=exclude, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


def _assert_check(
    root: Union[str, Path],
    tests_root: Union[str, Path],
    *,
    exclude: Iterable[str] = _NOT_PRODUCTION,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "add a test-side reset (a fixture that clears it, or monkeypatch.setattr(module, NAME, ...)), or baseline it with the reason it is safe"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="module_state_test_reset", refresh_command="PY_CI_SHARED_REFRESH=module_state_test_reset")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} module-state-no-test-reset finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, tests_root, exclude=exclude, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_module_state_test_reset(
    root: Union[str, Path],
    tests_root: Union[str, Path],
    *,
    exclude: Iterable[str] = _NOT_PRODUCTION,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(
        _assert_check(
            root, tests_root, exclude=exclude, baseline_path=baseline_path, refresh=refresh, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git
        )
    )
