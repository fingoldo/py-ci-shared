"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""
from __future__ import annotations

import ast
from pathlib import Path

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of
from .._core.shared_helpers import head_name, module_statements
from .._patch_calls import Replaced, StandIn, stand_ins
from ._base import walk_tree, Finding, is_test_file, _DEFAULT_EXCLUDE_DIRS, _dotted_module_path, _iter_py_files, _line_text, _read_src_lines, _safe_parse
from ._batched import corpus_index, merge_max_by_key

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


@corpus_index(merge_max_by_key)
def _collect_prod_call_max(root: Path, exclude_dirs: frozenset[str]) -> dict[str, int]:
    """Pass 1: the name to patch for a production call -> max positional args seen at any call that this patch reaches.

    Keyed by the QUALIFIED name (``pkg.mod.build_rows``), not by the bare short name. Keying on the
    short name let an unrelated ``Other.build_rows(self, a, b, c)`` in another class raise the maximum
    for a module-level ``prod.build_rows``, producing exactly the false positive this scanner's docstring
    promises it will not produce. The name is the one that the call looks up: ``pkg.caller.build_rows``
    where ``pkg/caller.py`` says ``from pkg.mod import build_rows``, because a patch of ``pkg.mod.build_rows``
    does not reach that call. A call whose receiver cannot be resolved to a module (any ordinary method
    call) is not recorded at all -- a false negative, the safe failure mode here.
    """
    prod_call_max: dict[str, int] = {}
    for py in _iter_py_files(root, exclude_dirs):
        rel = py.relative_to(root).as_posix()
        if is_test_file(rel):
            continue
        tree = _safe_parse(py)
        if tree is None:
            continue
        own_module = _dotted_module_path(rel)
        aliases = ImportAliases.from_tree(tree, package=_package_of(rel))
        own_names = _names_of_module(tree)
        for node in walk_tree(tree):
            if not isinstance(node, ast.Call):
                continue
            patched_as = _patched_as(node, own_module, own_names, aliases)
            if patched_as is None:
                continue
            n = _call_positional_count(node)
            if n < 0:
                continue
            if n > prod_call_max.get(patched_as, -1):
                prod_call_max[patched_as] = n
    return prod_call_max


def _real_max_for(target: str, prod_call_max: dict[str, int]) -> "int | None":
    """The production maximum for a patch target, matched on a dotted-path SUFFIX.

    The scan root is rarely the import root (``src/pkg/mod.py`` is imported as ``pkg.mod``), so an
    exact match would make the scanner a no-op on an ordinary layout.
    """
    hits = [count for key, count in prod_call_max.items() if key == target or key.endswith("." + target)]
    return max(hits) if hits else None


def _target_of(replaced: Replaced, aliases: ImportAliases) -> str | None:
    """The dotted name that a patch replaces; None for an attribute of a local object."""
    owner = replaced.owner
    if not isinstance(owner, str):
        owner = (aliases.qualified_name(owner) or "") if aliases.is_imported(head_name(owner) or "") else ""
    return f"{owner}.{replaced.name}" if owner else None


def _find_spy_findings_in_test_file(
    tree: ast.Module,
    rel: str,
    src_lines: list[str],
    prod_call_max: dict[str, int],
) -> list[Finding]:
    """Pass 2: the functions of a test file that a patch puts in the place of a production function, flagged when their positional arity has fallen
    behind ``prod_call_max``."""
    findings: dict[tuple[int, str], Finding] = {}
    aliases = ImportAliases.from_tree(tree, package=_package_of(rel), scoped=True)
    for node in nodes_of(tree, ast.Call):
        for replaced, spy in stand_ins(node, tree):
            target = _target_of(replaced, aliases)
            real_max = _real_max_for(target, prod_call_max) if target is not None else None
            if target is None or real_max is None:
                continue
            spy_max = _positional_arity(spy)
            if real_max > spy_max:
                name = "lambda" if isinstance(spy, ast.Lambda) else spy.name
                findings[(spy.lineno, target)] = Finding(
                    check="stale_test_spy_arity",
                    severity="P1",
                    file=rel,
                    line=spy.lineno,
                    snippet=_line_text(src_lines, spy.lineno),
                    detail=(
                        f"spy/recorder '{name}' (patched in for '{target}') accepts at most "
                        f"{spy_max if spy_max != float('inf') else 'unbounded'} positional arg(s), but a real "
                        f"call site for '{_short_name(target)}' passes {real_max} -- the spy's arity has fallen behind the "
                        f"production signature it mocks. Add the missing parameter(s) (with a default) to the spy."
                    ),
                )
    return list(findings.values())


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
    prod_call_max = _collect_prod_call_max(root, exclude_dirs)

    findings: list[Finding] = []
    for py in _iter_py_files(root, exclude_dirs):
        rel = py.relative_to(root).as_posix()
        if not is_test_file(rel):
            continue
        tree = _safe_parse(py)
        if tree is None:
            continue
        src_lines = _read_src_lines(py)
        findings.extend(_find_spy_findings_in_test_file(tree, rel, src_lines, prod_call_max))
    return findings
