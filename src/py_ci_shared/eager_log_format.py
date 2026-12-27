"""A ``logger.debug`` / ``logger.info`` call must not format its message before the call.

``logger.info(f"processed {n} rows")`` builds the string at every call site even when the level is disabled, which is measurable in a hot path, and a structured log pipeline cannot re-template it.
Pass the pieces instead: ``logger.info("processed %d rows", n)``. Flagged: a first argument that is an f-string with a placeholder, a ``%`` or ``+`` expression, or a ``.format()`` call. Warnings and
errors are not judged by default: they are emitted and the f-string reads better.

Usage in a consumer's meta test::

    from py_ci_shared.eager_log_format import assert_no_eager_log_format

    def test_log_calls_are_lazy():
        assert_no_eager_log_format("src")
"""

from __future__ import annotations

import ast
from collections.abc import Collection
from pathlib import Path
from typing import Optional, Union

from ._core.node_index import nodes_of
from ._core import Finding
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check
from ._core.scan import ParsedFile
from ._core.site_gate import reporting, wanted

__all__ = ["LEVELS", "RULE", "assert_no_eager_log_format", "find_eager_log_format"]

RULE = "eager-log-format"
LEVELS = ("debug", "info")


def _is_eager(first: ast.expr) -> bool:
    if isinstance(first, ast.JoinedStr):
        return any(isinstance(v, ast.FormattedValue) for v in first.values)
    if isinstance(first, ast.Call):
        return isinstance(first.func, ast.Attribute) and first.func.attr == "format"
    return isinstance(first, ast.BinOp) and isinstance(first.op, (ast.Mod, ast.Add))


def _file_findings(parsed: ParsedFile, levels: "Collection[str]") -> "list[Finding]":
    return [
        Finding(parsed.rel, node.lineno, RULE, f"`.{node.func.attr}()` formats its message before the level is checked; pass the format string and the values")
        for node in nodes_of(parsed.tree, ast.Call)
        if isinstance(node.func, ast.Attribute)
        and node.func.attr in levels
        and isinstance(node.func.value, (ast.Name, ast.Attribute))
        and node.args
        and _is_eager(node.args[0])
    ]


def _find_check(
    root: Union[str, Path],
    *,
    levels: "Collection[str]" = LEVELS,
    exclude_parts: "Collection[str]" = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def per_file(parsed: ParsedFile) -> "list[Finding]":
        if not wanted(parsed, exclude_parts):
            return []
        return _file_findings(parsed, levels)

    return findings_check(root, per_file, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


def find_eager_log_format(
    root: Union[str, Path],
    *,
    levels: "Collection[str]" = LEVELS,
    exclude_parts: "Collection[str]" = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every eagerly formatted log call of *levels* under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*).
    """
    found: "list[Finding]" = run_check(
        _find_check(root, levels=levels, exclude_parts=exclude_parts, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    )
    return found


def _assert_check(
    root: Union[str, Path],
    *,
    levels: "Collection[str]" = LEVELS,
    exclude_parts: "Collection[str]" = (),
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    check = _find_check(root, levels=levels, exclude_parts=exclude_parts, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    return reporting(check, gate="eager_log_format", guidance='pass the format string and the values: logger.info("%s rows", n)', baseline_path=baseline_path, refresh=refresh)


@checked_per_file(_assert_check)
def assert_no_eager_log_format(
    root: Union[str, Path],
    *,
    levels: "Collection[str]" = LEVELS,
    exclude_parts: "Collection[str]" = (),
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(
        _assert_check(
            root,
            levels=levels,
            exclude_parts=exclude_parts,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
