"""A test module must not call ``logging.disable`` at import time without restoring it at import time.

``logging.disable(level)`` is process wide: it short-circuits ``Logger.isEnabledFor`` for every logger before any handler sees the record. Under pytest-xdist one worker imports many test modules, so
one bare module-level call silences every later test's records, whatever handler or ``caplog`` it sets up. mlframe had thirteen such modules and three CI failures in unrelated files from them. Put
the call in a module-scoped autouse fixture that restores ``logging.disable(logging.NOTSET)`` after ``yield``.

Usage in a consumer's meta test::

    from py_ci_shared.module_level_logging_disable import assert_no_module_level_logging_disable

    def test_no_module_level_logging_disable():
        assert_no_module_level_logging_disable("tests")
"""

from __future__ import annotations

import ast
from collections.abc import Collection
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ImportAliases, child_nodes
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check
from ._core.scan import ParsedFile
from ._core.shared_helpers import argument
from ._core.site_gate import reporting, wanted
from ._core.source import spelled_out

__all__ = ["RULE", "TEST_FILES", "assert_no_module_level_logging_disable", "find_module_level_logging_disable"]

RULE = "module-level-logging-disable"
TEST_FILES = ("test_*.py",)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _is_restore(level: ast.expr, aliases: ImportAliases) -> bool:
    return (aliases.qualified_name(level) or str(getattr(level, "attr", ""))).rpartition(".")[2] == "NOTSET" or (isinstance(level, ast.Constant) and level.value == 0)


def _file_findings(parsed: ParsedFile) -> "list[Finding]":
    if "disable" not in spelled_out(parsed.source):
        return []
    aliases = ImportAliases.from_tree(parsed.tree)
    disables: "list[int]" = []
    restored = False
    stack: "list[ast.AST]" = list(parsed.tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, _SCOPES):
            continue
        stack.extend(child_nodes(node))
        level = argument(node, 0, "level") if isinstance(node, ast.Call) else None
        if not isinstance(node, ast.Call) or level is None:
            continue
        if (aliases.qualified_name(node.func) or str(getattr(node.func, "attr", ""))).rpartition(".")[2] != "disable":
            continue
        if _is_restore(level, aliases):
            restored = True
        else:
            disables.append(node.lineno)
    message = "`logging.disable()` at import time silences every later test of the worker; call it in a module-scoped autouse fixture and restore NOTSET after `yield`"
    return [] if restored else [Finding(parsed.rel, line, RULE, message) for line in sorted(disables)]


def _find_check(
    root: Union[str, Path],
    *,
    exclude_parts: "Collection[str]" = (),
    file_patterns: "Collection[str]" = TEST_FILES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def per_file(parsed: ParsedFile) -> "list[Finding]":
        if not wanted(parsed, exclude_parts, file_patterns):
            return []
        return _file_findings(parsed)

    return findings_check(root, per_file, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


def find_module_level_logging_disable(
    root: Union[str, Path],
    *,
    exclude_parts: "Collection[str]" = (),
    file_patterns: "Collection[str]" = TEST_FILES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every unrestored import-time ``logging.disable`` call of the test files under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*).
    """
    found: "list[Finding]" = run_check(
        _find_check(root, exclude_parts=exclude_parts, file_patterns=file_patterns, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    )
    return found


def _assert_check(
    root: Union[str, Path],
    *,
    exclude_parts: "Collection[str]" = (),
    file_patterns: "Collection[str]" = TEST_FILES,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    check = _find_check(root, exclude_parts=exclude_parts, file_patterns=file_patterns, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    return reporting(check, gate="module_level_logging_disable", guidance='call logging.disable in a module-scoped autouse fixture and restore logging.NOTSET after yield', baseline_path=baseline_path, refresh=refresh)


@checked_per_file(_assert_check)
def assert_no_module_level_logging_disable(
    root: Union[str, Path],
    *,
    exclude_parts: "Collection[str]" = (),
    file_patterns: "Collection[str]" = TEST_FILES,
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
            exclude_parts=exclude_parts,
            file_patterns=file_patterns,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
