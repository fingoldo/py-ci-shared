"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of
from .._core.shared_helpers import head_name, module_statements
from .._patch_calls import StandIn, patch_calls, patched_name, stand_ins
from ._base import _rel, Finding, is_test_file, _DEFAULT_EXCLUDE_DIRS, _dotted_module_path, each_py_file, _line_text, _read_src_lines, _safe_parse

__all__ = ["scan_stale_test_spy_arity"]


def _positional_arity(func_node: StandIn) -> float:
    """Max number of positional args this function can accept (``inf`` if it has ``*args``)."""
    a = func_node.args
    if a.vararg is not None:
        return float("inf")
    return len(a.posonlyargs) + len(a.args)


def _call_positional_count(call: ast.Call) -> int:
    """Number of plain positional args in a call (a ``*expr`` unpack counts as unbounded, so
    treat it as arity-satisfying and skip -- can't statically know its length)."""
    if any(isinstance(a, ast.Starred) for a in call.args):
        return -1  # sentinel: unknown, caller should skip this call site
    return len(call.args)


def _short_name(target: str) -> str:
    """Last dotted component of a patch-target string, e.g. ``'job_details_shared.build_job_pub_rows'`` -> ``'build_job_pub_rows'``."""
    return target.rsplit(".", 1)[-1]


def _package_of(rel: str) -> str:
    """The package that the relative imports of the file *rel* start from."""
    own_module = _dotted_module_path(rel)
    return own_module if rel.endswith("__init__.py") else own_module.rpartition(".")[0]


def _names_of_module(tree: ast.Module) -> set[str]:
    """The functions that the module defines or imports while it loads. A bare call of one looks it up in the module, so a patch has to name the module."""
    names: set[str] = set()
    for stmt in module_statements(tree.body):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(stmt.name)
        elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
            names.update(ImportAliases.from_tree(stmt).mapping)
    return names


def _patched_as(node: ast.Call, own_module: str, own_names: set[str], aliases: ImportAliases) -> str | None:
    """The dotted name that a test patches to reach the call *node*, or None when the source does not tell."""
    # A bare call names something defined in (or imported into) THIS module.
    if isinstance(node.func, ast.Name) and node.func.id in own_names:
        return f"{own_module}.{node.func.id}"
    return aliases.qualified_name(node) if aliases.is_imported(head_name(node.func) or "") else None


def _add_prod_calls(tree: ast.Module, rel: str, calls: "dict[str, dict[str, int]]") -> None:
    """Add the calls of one production file to *calls*: last name -> name to patch -> max positional args seen at any call that this patch reaches.

    Keyed by the QUALIFIED name (``pkg.mod.build_rows``), not by the bare short name. Keying on the
    short name let an unrelated ``Other.build_rows(self, a, b, c)`` in another class raise the maximum
    for a module-level ``prod.build_rows``, producing exactly the false positive this scanner's docstring
    promises it will not produce. The name is the one that the call looks up: ``pkg.caller.build_rows``
    where ``pkg/caller.py`` says ``from pkg.mod import build_rows``, because a patch of ``pkg.mod.build_rows``
    does not reach that call. A call whose receiver cannot be resolved to a module (any ordinary method
    call) is not recorded at all -- a false negative, the safe failure mode here.
    """
    own_module = _dotted_module_path(rel)
    aliases = ImportAliases.from_tree(tree, package=_package_of(rel))
    own_names = _names_of_module(tree)
    for node in nodes_of(tree, ast.Call):
        patched_as = _patched_as(node, own_module, own_names, aliases)
        if patched_as is not None:
            most = calls.setdefault(_short_name(patched_as), {})
            most[patched_as] = max(most.get(patched_as, -1), _call_positional_count(node))


def _real_max_for(target: str, calls: "dict[str, dict[str, int]]") -> "int | None":
    """The production maximum for a patch target, matched on a dotted-path SUFFIX; None when no call with a known number of arguments reaches it.

    The scan root is rarely the import root (``src/pkg/mod.py`` is imported as ``pkg.mod``), so an
    exact match would make the scanner a no-op on an ordinary layout.
    """
    hits = [count for key, count in calls.get(_short_name(target), {}).items() if count >= 0 and (key == target or key.endswith("." + target))]
    return max(hits, default=None)


class _Spy(NamedTuple):
    """A function of a test file that a patch puts in the place of *target*."""

    target: str
    name: str
    accepts: float  # positional arguments
    file: str
    line: int
    snippet: str


def _spies_in(tree: ast.Module, rel: str, py: Path) -> "Iterator[_Spy]":
    aliases = ImportAliases.from_tree(tree, package=_package_of(rel), scoped=True)
    for node in patch_calls(tree):
        for replaced, spy in stand_ins(node, tree):
            target = patched_name(replaced, aliases)
            if target is not None:
                name = "lambda" if isinstance(spy, ast.Lambda) else spy.name
                yield _Spy(target, name, _positional_arity(spy), rel, spy.lineno, _line_text(_read_src_lines(py), spy.lineno))


def scan_stale_test_spy_arity(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find test "spy"/"recorder" functions that a patch puts in the place of a production function
    and whose own positional-arg arity has fallen behind the calls that reach them.

    A production function's signature growing a new parameter (with a default, so real callers
    stay backward compatible) is safe for every caller EXCEPT a test's own hand-written spy that
    mirrors the old signature to record call args -- ``MagicMock`` tolerates any arity, but a
    plain ``def spy(a, b, c): ...`` raises ``TypeError: takes N positional arguments but M were
    given`` the moment production code actually passes the new argument. This is the exact class
    of failure that bit ``build_job_pub_rows`` gaining a ``client_memo`` parameter mid-audit
    (2026-07-21 full-audit gap-pass, production_scrapers): 3 test recorder functions across 2
    files broke because their fixed-arity ``def`` no longer matched the calls production code
    actually made.

    Algorithm: (1) for every name that a production (non-test) call looks up, find the MAX number
    of positional args passed there; (2) for every ``def`` or ``lambda`` of a test file that a
    ``patch(...)``, ``patch.object(...)`` or ``monkeypatch.setattr(...)`` puts in the place of such a
    name (as the new value or as ``side_effect=``), compute its own max acceptable positional-arg
    count; the spy is the ``def`` that the name means where the patch stands; (3) flag when the real
    call sites exceed what the spy can accept. Best-effort, name-based matching (no cross-module
    import resolution); false negatives are the safe failure mode here, not false positives.

    *root* has to hold the production code: over the tests alone there is no call to compare with. A
    repository that scans its tests on their own uses the gate ``stub_signature_parity``, which looks
    the replaced function up in the project around the tests and compares every parameter.

    Severity: P1 (this test then silently accepts a smaller call signature than production
    actually uses -- if the recorder asserts on captured args, it does so incorrectly or not at
    all for the missing ones; if production is patched with it in a real test run, that test run
    raises TypeError the instant the new positional value is passed, which is confusing to debug
    days after the signature change that caused it).
    """
    calls_of_files: "list[dict[str, dict[str, int]]]" = []
    spies: list[_Spy] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        rel = _rel(py, root)
        if is_test_file(rel):
            spies.extend(_spies_in(tree, rel, py))
        else:
            here: "dict[str, dict[str, int]]" = {}
            _add_prod_calls(tree, rel, here)
            if here:
                calls_of_files.append(here)

    each_py_file(root, exclude_dirs, visit)
    calls: "dict[str, dict[str, int]]" = {}
    for here in calls_of_files:
        for short, counts in here.items():
            most = calls.setdefault(short, {})
            for name, count in counts.items():
                most[name] = max(most.get(name, -1), count)

    findings: dict[tuple[str, int, str], Finding] = {}
    for spy in spies:
        real_max = _real_max_for(spy.target, calls)
        if real_max is None or real_max <= spy.accepts:
            continue
        findings[(spy.file, spy.line, spy.target)] = Finding(
            check="stale_test_spy_arity",
            severity="P1",
            file=spy.file,
            line=spy.line,
            snippet=spy.snippet,
            detail=(
                f"spy/recorder '{spy.name}' (patched in for '{spy.target}') accepts at most "
                f"{spy.accepts} positional arg(s), but a real "
                f"call site for '{_short_name(spy.target)}' passes {real_max} -- the spy's arity has fallen behind the "
                f"production signature it mocks. Add the missing parameter(s) (with a default) to the spy."
            ),
        )
    return list(findings.values())
