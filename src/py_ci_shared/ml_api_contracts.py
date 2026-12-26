"""Three small regression guards for ML API contract slips mlframe already fixed by hand.

Zero (or two) hits on mlframe today, so these are preventive; opt in per repo.

1. ``best-iteration-count``: an XGBoost/CatBoost ``best_iteration`` is a 0-based INDEX of the best round. Used as a
   tree count (``n_estimators = model.best_iteration``, ``iterations=m.get_best_iteration()``) the refit has one tree
   too few (mlframe a8c1982bc, 695b44fba). LightGBM's ``best_iteration_`` is already a count and is not matched.
   A ``+ 1`` (any arithmetic) makes the value a different expression and is accepted.
2. ``argmax-vs-raw-label``: ``proba.argmax(axis=1) == y_true`` compares a COLUMN position with a raw label; it is
   only right when labels are ``0..K-1`` in sorted order (mlframe 29f4c905a). Reported when the code of the function
   never uses ``classes``, ``searchsorted``, ``unique`` or ``label`` (mapping vocabulary). A comment, a docstring and
   the compared name itself (``labels``) are no mapping.
3. ``init-rewrites-param``: in an ``__init__`` of a class deriving ``BaseEstimator`` (or an sklearn mixin),
   ``self.p = <anything but the bare parameter p>`` breaks the ``get_params``/``clone`` round trip.

Suppress any rule with ``# ml-api-ok: <reason>`` on the reported line.

Usage in a consumer's meta test::

    from py_ci_shared.ml_api_contracts import assert_ml_api_contracts

    def test_ml_api_contracts():
        assert_ml_api_contracts("src")
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Baseline, Finding, nodes_of
from ._core import walk as shared_walk
from ._core.markers import has_marker
from ._core.source import code_text, spelled_out
from ._core.shared_helpers import ASSIGNMENTS, assigned, assigned_names
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = ["RULES", "SUPPRESSION", "assert_ml_api_contracts", "find_ml_api_contracts"]

RULES = ("best-iteration-count", "argmax-vs-raw-label", "init-rewrites-param")
SUPPRESSION = "# ml-api-ok:"

_COUNT_NAME = re.compile(r"estimators|iterations|rounds|trees|n_iter", re.IGNORECASE)
_LABEL_NAME = re.compile(r"^(y|y_true|y_test|y_val|y_valid|target|targets|labels?|true_labels?|y_actual)$")
_MAPPING_WORDS = re.compile(r"classes|searchsorted|unique|label", re.IGNORECASE)
_ESTIMATOR_BASES = frozenset({"BaseEstimator", "TransformerMixin", "ClassifierMixin", "RegressorMixin", "ClusterMixin"})
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _is_best_iteration(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr == "best_iteration"
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get_best_iteration"


def _is_argmax_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (isinstance(func, ast.Attribute) and func.attr == "argmax") or (isinstance(func, ast.Name) and func.id == "argmax")


def _best_iteration_findings(tree: ast.Module, rel: str) -> list[Finding]:
    out: list[Finding] = []
    for node in nodes_of(tree, ast.Call, *ASSIGNMENTS):
        pairs = [(kw.arg, kw.value) for kw in node.keywords if kw.arg] if isinstance(node, ast.Call) else assigned_names(node)
        for name, value in pairs:
            if _COUNT_NAME.search(name) and _is_best_iteration(value):
                line = getattr(node, "lineno", 0)
                out.append(Finding(rel, line, RULES[0], f"'{name}' takes best_iteration, a 0-based index, as a count: use best_iteration + 1"))
    return out


def _argmax_comparisons(func: ast.AST) -> Iterator[tuple[ast.Compare, str]]:
    """``(comparison, compared name)`` of every ``<...>.argmax(...) == <labels>`` in *func*, either way round."""
    for cmp_ in (n for n in shared_walk(func) if isinstance(n, ast.Compare)):
        if len(cmp_.ops) != 1 or not isinstance(cmp_.ops[0], (ast.Eq, ast.NotEq)):
            continue
        sides = (cmp_.left, cmp_.comparators[0])
        for a, b in (sides, sides[::-1]):
            if _is_argmax_call(a) and isinstance(b, ast.Name) and _LABEL_NAME.match(b.id):
                yield cmp_, b.id


def _maps_classes(code: str, compared: str) -> bool:
    """Whether *code* maps between class positions and labels; the compared name itself is no evidence of it."""
    return bool(_MAPPING_WORDS.search(re.sub(rf"(?<![\w.]){compared}\b", "", code)))


def _argmax_findings(tree: ast.Module, rel: str, source: str) -> list[Finding]:
    out: list[Finding] = []
    for func in (n for n in shared_walk(tree) if isinstance(n, _FUNCTIONS)):
        for cmp_, compared in _argmax_comparisons(func):
            if not _maps_classes(code_text(source, *func.body), compared):
                message = f"argmax column position compared with raw labels '{compared}' in '{func.name}' with no class mapping: map through classes_ first"
                out.append(Finding(rel, cmp_.lineno, RULES[1], message))
    return out


def _class_bases(cls: ast.ClassDef) -> set[str]:
    return {b.id if isinstance(b, ast.Name) else b.attr for b in cls.bases if isinstance(b, (ast.Name, ast.Attribute))}


def _rewrites(init: ast.FunctionDef) -> Iterator[tuple[int, str]]:
    """``(line, parameter)`` of every assignment to ``self.<parameter>`` of anything but the bare parameter, also of a parameter that got another value above."""
    params = {a.arg for a in (*init.args.args, *init.args.kwonlyargs)} - {"self"}
    rebound: "dict[str, int]" = {}
    for name in nodes_of(init, ast.Name):
        if isinstance(name.ctx, ast.Store) and name.id in params:
            rebound[name.id] = min(name.lineno, rebound.get(name.id, name.lineno))
    for node in nodes_of(init, *ASSIGNMENTS):
        for t, value in assigned(node):
            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self" and t.attr in params:
                line = getattr(node, "lineno", 0)
                if not (isinstance(value, ast.Name) and value.id == t.attr) or rebound.get(t.attr, line) < line:
                    yield getattr(node, "lineno", 0), t.attr


def _init_findings(tree: ast.Module, rel: str) -> list[Finding]:
    out: list[Finding] = []
    for cls in (n for n in shared_walk(tree) if isinstance(n, ast.ClassDef) and _class_bases(n) & _ESTIMATOR_BASES):
        for init in (n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"):
            out.extend(
                Finding(rel, line, RULES[2], f"{cls.name}.__init__ rewrites its parameter '{attr}': get_params/clone no longer round-trip")
                for line, attr in _rewrites(init)
            )
    return out


def _findings_in(tree: ast.Module, rel: str, source: str, lines: list[str]) -> list[Finding]:
    # Each rule needs a word only its own findings spell (an attribute or call named so, a class naming one of the estimator bases): a rule whose word the file lacks is not run.
    text = spelled_out(source)
    found = _best_iteration_findings(tree, rel) if "best_iteration" in text else []
    if "argmax" in text:
        found += _argmax_findings(tree, rel, source)
    if any(base in text for base in _ESTIMATOR_BASES):
        found += _init_findings(tree, rel)
    return [f for f in found if not has_marker(lines, SUPPRESSION, f.line)]


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    out: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        out.extend(_findings_in(parsed.tree, parsed.rel, parsed.source, parsed.lines))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(set(out), key=lambda f: (f.path, f.line, f.rule))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_ml_api_contracts(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


def _assert_check(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "use best_iteration + 1 as a count; map argmax through classes_; keep __init__ parameters as given; or `# ml-api-ok: <reason>`"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="ml_api_contracts", refresh_command="PY_CI_SHARED_REFRESH=ml_api_contracts")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} ml-api-contracts finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_ml_api_contracts(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(_assert_check(root, baseline_path=baseline_path, refresh=refresh, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
