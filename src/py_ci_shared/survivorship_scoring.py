"""A metric scored only on the rows where the prediction happened to be finite.

``rmse(y[finite], pred[finite])`` answers a question nobody asked: how good the model is where it produced a number at
all. The rows it dropped are the ones it failed on, and the deployed predictor has no such option - it fills them, or it
falls back. A gate written this way under-rejects exactly the collapse it exists to catch: one shipped instance scored a
spec on the 60% of its holdout it could invert and let it through, while the same spec carried the fill error on the rest.

The check flags a metric call whose arguments are both indexed, on their first axis, by a mask derived from
``isfinite(<prediction>)`` (a chosen column ``Y[:, best]`` and a count ``y[:n]`` are no masks), unless
the enclosing function does something about the dropped rows: fills them before scoring (a name containing ``fill``),
or reports the dropped fraction as part of its verdict (a name containing ``dropped_frac``, ``finite_frac`` or
``coverage_frac``). Counting the finite rows to reject below a floor is not a remedy: the survivors are still scored alone.

Usage from a repository's meta tests::

    from py_ci_shared.survivorship_scoring import assert_no_survivorship_scoring

    def test_metrics_are_not_scored_on_survivors_only():
        assert_no_survivorship_scoring(files=SRC_FILES, repo_root=REPO_ROOT, allowed={})
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from ._core.node_index import nodes_of
from ._core import ImportAliases, ParsedFile
from ._core.node_index import walk as _fast_walk
from ._core.shared_helpers import ASSIGNMENTS, assigned, target_parts
from ._core.unparse import unparse_stable
from ._core.perfile import FileCheck, checked_per_file, listed_check, run_check
from ._core import ScanResult

__all__ = ["SurvivorshipScore", "DEFAULT_METRIC_NAMES", "find_survivorship_scoring", "assert_no_survivorship_scoring"]

DEFAULT_METRIC_NAMES: frozenset[str] = frozenset(
    {
        "rmse",
        "mae",
        "mse",
        "r2",
        "r2_score",
        "mape",
        "smape",
        "logloss",
        "brier",
        "mean_squared_error",
        "mean_absolute_error",
        "root_mean_squared_error",
        "mean_absolute_percentage_error",
    }
)
# Filling the dropped rows before scoring is a remedy; so is reporting the fraction that was dropped as part of the
# verdict. Merely counting the finite rows to reject a spec below a floor is not: the survivors are still scored alone.
_REMEDY_MARKERS: tuple[str, ...] = ("fill", "dropped_frac", "dropped_fraction", "finite_frac", "coverage_frac")


class SurvivorshipScore:
    """One metric call scored on survivors: where it is, which metric, and the mask it was indexed by."""

    __slots__ = ("function", "lineno", "mask", "metric", "path")

    def __init__(self, path: str, function: str, lineno: int, metric: str, mask: str) -> None:
        self.path = path
        self.function = function
        self.lineno = lineno
        self.metric = metric
        self.mask = mask

    def __repr__(self) -> str:
        return f"{self.path}:{self.lineno} {self.metric}(... [{self.mask}]) in {self.function}()"


#: What makes a mask, or the row numbers it selects, of its first argument, and the methods that leave a mask one.
_OF_A_MASK = frozenset({"logical_and", "logical_or", "logical_xor", "logical_not", "flatnonzero", "nonzero", "where", "asarray", "array", "ravel", "squeeze"})
_KEEPS_A_MASK = frozenset({"astype", "copy", "to_numpy", "ravel", "flatten", "squeeze", "reshape", "nonzero"})
_OVER_AN_AXIS = frozenset({"all", "any"})


def _operands(node: ast.AST, aliases: ImportAliases) -> "list[ast.expr]":
    """The parts that make *node* a mask when one of them is: ``a & b``, ``~a``, ``np.logical_and(a, b)``, ``np.isfinite(X).all(axis=1)``. A count
    (``a.sum()``),
    a position (``np.argmin(...)``) and a choice of values (``np.where(a, x, y)``) have none."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.BitAnd, ast.BitOr, ast.BitXor)):
        return [node.left, node.right]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Invert, ast.Not)):
        return [node.operand]
    if isinstance(node, ast.Compare):
        return [node.left, *node.comparators]
    if isinstance(node, ast.Subscript):  # `np.where(a)[0]`, `mask[:n]`; `rows[mask]` is no mask by its index
        return [node.value]
    if not isinstance(node, ast.Call):
        return []
    has_axis = any(keyword.arg == "axis" for keyword in node.keywords)
    if isinstance(node.func, ast.Attribute) and (node.func.attr in _KEEPS_A_MASK or (node.func.attr in _OVER_AN_AXIS and (has_axis or len(node.args) == 1))):
        if not aliases.is_called(node, _OF_A_MASK) or not node.args:
            return [node.func.value, *node.args[:1]]
    if aliases.is_called(node, "where") and len(node.args) != 1:
        return []
    return node.args if aliases.is_called(node, _OF_A_MASK) else []


def _is_finite_mask(node: ast.expr, masks: set[str], aliases: ImportAliases) -> bool:
    """Whether *node* is itself a mask over the rows, made from ``isfinite(...)`` or from one of *masks*."""
    todo: "list[ast.expr]" = [node]
    while todo:
        part = todo.pop()
        if (isinstance(part, ast.Call) and aliases.is_called(part, "isfinite")) or (isinstance(part, ast.Name) and part.id in masks):
            return True
        todo.extend(_operands(part, aliases))
    return False


def _finite_masks(func: ast.AST, aliases: ImportAliases) -> set[str]:
    """Names bound to a mask derived from ``isfinite(...)`` inside ``func``, following ``&`` and ``~``."""
    pairs = [pair for node in nodes_of(func, *ASSIGNMENTS) if isinstance(node, ASSIGNMENTS) for pair in assigned(node)]
    stored = [(name.id, value) for target, value in pairs for name in target_parts(target) if isinstance(name, ast.Name)]  # `(rows,) = np.nonzero(keep)`
    grown = [node for node in nodes_of(func, ast.AugAssign) if isinstance(node, ast.AugAssign) and isinstance(node.op, (ast.BitAnd, ast.BitOr))]
    stored += [(node.target.id, node.value) for node in grown if isinstance(node.target, ast.Name)]  # `keep &= np.isfinite(pred)`
    masks: set[str] = set()
    while True:
        more = {name for name, value in stored if name not in masks and _is_finite_mask(value, masks, aliases)}
        if not more:
            return masks
        masks |= more


def _masked_arg(node: ast.expr, masks: set[str], aliases: ImportAliases) -> str | None:
    """The index when ``node`` is ``<something>[<mask>]``, the mask a name or written in place (``y[np.isfinite(pred)]``), else None.

    Of several indexes the first one chooses the rows: ``Y[:, best]`` scores all of them."""
    if not isinstance(node, ast.Subscript):
        return None
    rows = node.slice.elts[0] if isinstance(node.slice, ast.Tuple) and node.slice.elts else node.slice
    return unparse_stable(node.slice) if _is_finite_mask(rows, masks, aliases) else None


def _has_remedy(func: ast.AST) -> bool:
    """True when the function fills the dropped rows or reports how many there were. A docstring that says so is no evidence."""
    prose = {id(node.value) for node in nodes_of(func, ast.Expr) if isinstance(node, ast.Expr)}
    for node in _fast_walk(func):
        name = None
        if isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            name = node.value
        if name and any(marker in name.lower() for marker in _REMEDY_MARKERS):
            return True
    return False


def _scores_a_part(call: ast.Call) -> bool:
    """Whether the first two arguments of *call* are indexed, ``metric(y[...], pred[...])``: a masked argument is (:func:`_masked_arg`)."""
    return len(call.args) >= 2 and isinstance(call.args[0], ast.Subscript) and isinstance(call.args[1], ast.Subscript)


def _find(parsed: Iterable[ParsedFile], metric_names: Sequence[str] | frozenset[str]) -> list[SurvivorshipScore]:
    metrics = frozenset(metric_names)
    out: list[SurvivorshipScore] = []
    for f in parsed:
        tree, rel, aliases = f.tree, f.rel, ImportAliases.from_tree(f.tree)
        scored = {id(node) for node in nodes_of(tree, ast.Call) if _scores_a_part(node) and aliases.is_called(node, metrics)}
        if not scored:
            continue  # asked first: the masks and the remedies of a function matter only when it scores a part of its rows
        for func in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
            calls = [node for node in nodes_of(func, ast.Call) if isinstance(node, ast.Call) and id(node) in scored]
            if not calls or _has_remedy(func):
                continue
            masks = _finite_masks(func, aliases)
            for node in calls:
                first, second = _masked_arg(node.args[0], masks, aliases), _masked_arg(node.args[1], masks, aliases)
                if first is not None and second is not None:
                    out.append(SurvivorshipScore(rel, func.name, node.lineno, aliases.called(node) or "?", first))
    return sorted(out, key=lambda s: (s.path, s.lineno))


def _find_check(
    files: Iterable[Path], repo_root: Path, metric_names: Sequence[str] | frozenset[str] = DEFAULT_METRIC_NAMES, *, allow_unparsed: bool = False
) -> FileCheck:
    def report(found: "list[SurvivorshipScore]", scan: ScanResult) -> "list[SurvivorshipScore]":
        if not allow_unparsed:
            scan.check_unparsed()
        return sorted(found, key=lambda s: (s.path, s.lineno))

    return listed_check([Path(p) for p in files], lambda parsed: _find([parsed], metric_names), report, min_files=1, rel_root=repo_root)


@checked_per_file(_find_check)
def find_survivorship_scoring(
    files: Iterable[Path], repo_root: Path, metric_names: Sequence[str] | frozenset[str] = DEFAULT_METRIC_NAMES, *, allow_unparsed: bool = False
) -> list[SurvivorshipScore]:
    """Every metric call whose arguments are both indexed by a finite-mask, in a function that neither fills nor reports.

    A file outside *repo_root* is keyed by its absolute path. A file that cannot be read or parsed raises
    ``UnparsedFilesError`` (an ``AssertionError``) unless *allow_unparsed*.
    """
    return run_check(_find_check(files, repo_root, metric_names, allow_unparsed=allow_unparsed))


def _assert_check(
    files: Iterable[Path],
    repo_root: Path,
    allowed: Mapping[str, str] | None = None,
    min_files: int = 1,
    metric_names: Sequence[str] | frozenset[str] = DEFAULT_METRIC_NAMES,
    allow_unparsed: bool = False,
) -> FileCheck:
    def report(unsorted: "list[SurvivorshipScore]", scan: ScanResult) -> None:
        found = sorted(unsorted, key=lambda s: (s.path, s.lineno))
        try:
            scan.check_floor()
        except AssertionError as exc:
            raise AssertionError(f"the scan lost its subject: {exc}") from exc
        if not allow_unparsed:
            scan.check_unparsed()
        accepted = dict(allowed or {})
        empty = sorted(k for k, v in accepted.items() if not str(v).strip())
        if empty:
            raise AssertionError(f"allowed sites need a reason: {empty}")
        keys = {f"{s.path}::{s.function}" for s in found}
        bad = [s for s in found if f"{s.path}::{s.function}" not in accepted]
        stale = sorted(set(accepted) - keys)
        msgs = []
        if bad:
            msgs.append(
                "metrics scored only on the rows where the prediction was finite (the dropped rows are the failures, "
                "and the deployed predictor fills them instead): " + "; ".join(map(repr, bad))
            )
        if stale:
            msgs.append(f"allowed sites that no longer score survivors: {stale}")
        if msgs:
            raise AssertionError("\n".join(msgs))

    return listed_check([Path(p) for p in files], lambda parsed: _find([parsed], metric_names), report, min_files=min_files, rel_root=repo_root)


@checked_per_file(_assert_check)
def assert_no_survivorship_scoring(
    files: Iterable[Path],
    repo_root: Path,
    allowed: Mapping[str, str] | None = None,
    min_files: int = 1,
    metric_names: Sequence[str] | frozenset[str] = DEFAULT_METRIC_NAMES,
    allow_unparsed: bool = False,
) -> None:
    """Fail on a metric scored only where the prediction was finite.

    ``allowed`` maps ``path::function`` to the reason that site scores survivors on purpose; an empty reason is rejected,
    and an entry with nothing left to excuse must be removed.
    """
    run_check(_assert_check(files, repo_root, allowed, min_files, metric_names, allow_unparsed))
