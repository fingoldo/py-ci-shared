"""estimator_mixin_order: a scikit-learn mixin listed after ``BaseEstimator`` in a class statement.

``BaseEstimator.__sklearn_tags__`` is terminal in the MRO, so a mixin placed after it is never reached. Under
scikit-learn >= 1.6 ``is_classifier``/``is_regressor`` then answer False with no error, and ``GridSearchCV`` and
``cross_val_score`` silently pick the wrong splitter and scorer.

Rule: in ``class C(...)``, every mixin named in ``MIXINS`` precedes ``BaseEstimator`` in the base list. Bases are
resolved through ``ImportAliases``, so ``from sklearn.base import X`` and ``import sklearn.base as sb`` both count.
By default only direct bases are read. ``transitive=True`` also counts a base that reaches ``BaseEstimator`` through classes of the scanned
corpus (``class Mine(MyBase, ClassifierMixin)`` where ``MyBase(BaseEstimator)``); classes and mixins are then matched by their last name. A waiver is ``# mixin-order-ok: <reason>`` on the ``class`` line.

Usage in a consumer's meta test::

    from py_ci_shared.estimator_mixin_order import assert_estimator_mixin_order

    def test_estimator_mixin_order():
        assert_estimator_mixin_order("src")
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Union
from collections.abc import Iterable

from ._core import nodes_of
from ._core.aliases import ImportAliases
from ._core.findings import Finding
from ._core.markers import has_marker, own_lines
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._core.source import text_lines

__all__ = ["BASE", "MIXINS", "find_estimator_mixin_order", "assert_estimator_mixin_order"]

RULE = "estimator_mixin_order"
BASE = "sklearn.base.BaseEstimator"
MIXINS = frozenset(
    "sklearn.base." + name
    for name in (
        "ClassifierMixin",
        "RegressorMixin",
        "TransformerMixin",
        "ClusterMixin",
        "OutlierMixin",
        "DensityMixin",
        "BiclusterMixin",
        "MultiOutputMixin",
        "MetaEstimatorMixin",
        "OneToOneFeatureMixin",
        "ClassNamePrefixFeaturesOutMixin",
        "SelectorMixin",
    )
)
_WAIVER = "mixin-order-ok"


_Class = tuple  # (rel, line, name, qualified base names, waived)


def _classes_of(parsed: ParsedFile) -> "list[_Class]":
    aliases = ImportAliases.from_tree(parsed.tree)
    lines = text_lines(parsed.source)
    out: "list[_Class]" = []
    for node in nodes_of(parsed.tree, ast.ClassDef):
        written = [aliases.qualified_name(b) or getattr(b, "attr", getattr(b, "id", None)) for b in node.bases]
        out.append((parsed.rel, node.lineno, node.name, written, has_marker(lines, _WAIVER, *own_lines(node))))
    return out


def _last(name: "str | None") -> str:
    return (name or "").rsplit(".", 1)[-1]


def _reaches_base(name: str, graph: "dict[str, set[str]]", seen: "set[str]") -> bool:
    if name == _last(BASE):
        return True
    if name in seen:
        return False
    seen.add(name)
    return any(_reaches_base(base, graph, seen) for base in graph.get(name, ()))


def _order_findings(classes: "list[_Class]", transitive: bool) -> list[Finding]:
    graph: "dict[str, set[str]]" = {}
    if transitive:
        for _rel, _line, name, bases, _waived in classes:
            graph.setdefault(name, set()).update(_last(b) for b in bases if b)
    mixins = {_last(m) for m in MIXINS}
    out: list[Finding] = []
    for rel, line, name, bases, waived in classes:
        if transitive:
            estimators = [i for i, b in enumerate(bases) if b and _last(b) not in mixins and _reaches_base(_last(b), graph, set())]
            bad = [b for i, b in enumerate(bases) if _last(b) in mixins and estimators and i > estimators[0]]
        else:
            base_at = bases.index(BASE) if BASE in bases else len(bases)
            bad = [b for i, b in enumerate(bases) if b in MIXINS and i > base_at]
        if bad and not waived:
            after = "BaseEstimator (or a base that inherits it)" if transitive else "BaseEstimator"
            out.append(Finding(rel, line, RULE, f"class {name} lists {_last(bad[0])} after {after}; put every sklearn mixin before BaseEstimator"))
    return out


def _find_check(
    files_or_root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    transitive: bool = False,
) -> FileCheck:
    classes: "list[_Class]" = []

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.check_floor()
        found = _order_findings(classes, transitive)
        return found if allow_unparsed else found + scan.unparsed_findings()

    return FileCheck(files_or_root, lambda parsed: classes.extend(_classes_of(parsed)), finish, min_files=min_files)


def find_estimator_mixin_order(
    files_or_root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    transitive: bool = False,
) -> list[Finding]:
    """Findings for every class whose sklearn mixin follows ``BaseEstimator``. Unparsed files are findings unless allowed."""
    found: list[Finding] = run_check(_find_check(files_or_root, min_files=min_files, allow_unparsed=allow_unparsed, transitive=transitive))
    return found


def _assert_check(
    files_or_root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    transitive: bool = False,
) -> FileCheck:
    def report(findings: "list[Finding]") -> None:
        if findings:
            raise AssertionError(
                f"{RULE}: {len(findings)} finding(s); accept a class with `# mixin-order-ok: <reason>`:\n" + "\n".join(f.render() for f in findings)
            )

    return _find_check(files_or_root, min_files=min_files, allow_unparsed=allow_unparsed, transitive=transitive).then(report)


@checked_per_file(_assert_check)
def assert_estimator_mixin_order(
    files_or_root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    transitive: bool = False,
) -> None:
    """Raise ``AssertionError`` naming the gate when any class has a mixin after ``BaseEstimator``."""
    run_check(_assert_check(files_or_root, min_files=min_files, allow_unparsed=allow_unparsed, transitive=transitive))
