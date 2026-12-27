"""A test must not set ``NUMBA_DISABLE_CUDA`` / ``NUMBA_DISABLE_JIT`` in its own process.

numba reads these once into its config cache the first time anything touches it and never reads the variable again. Restoring the variable afterwards, by hand or with ``monkeypatch.setenv``, leaves
the cache as it was, so every later test of the worker sees the poisoned setting. To force the CPU set ``CUDA_VISIBLE_DEVICES``, which is read live; when the variable itself is needed, put it in the
``env`` of a subprocess (writing into a local dict is not flagged).

Usage in a consumer's meta test::

    from py_ci_shared.numba_config_env_mutation import assert_no_numba_config_env_mutation

    def test_numba_config_is_not_mutated():
        assert_no_numba_config_env_mutation("tests")
"""

from __future__ import annotations

import ast
from collections.abc import Collection
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, walk
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check
from ._core.scan import ParsedFile
from ._core.site_gate import reporting, wanted

__all__ = ["CONFIG_VARS", "RULE", "TEST_FILES", "assert_no_numba_config_env_mutation", "find_numba_config_env_mutation"]

RULE = "numba-config-env-mutation"
TEST_FILES = ("test_*.py",)
CONFIG_VARS = ("NUMBA_DISABLE_CUDA", "NUMBA_DISABLE_JIT")
_MUTATORS = frozenset({"setdefault", "update", "pop", "clear", "popitem"})


def _is_environ(node: ast.expr) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "environ") or (isinstance(node, ast.Name) and node.id == "environ")


def _text(node: "Optional[ast.expr]") -> "Optional[str]":
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _writes(node: ast.AST, names: "Collection[str]") -> "list[str]":
    """How *node* mutates one of *names* in the real process environment."""
    if isinstance(node, ast.Assign):
        keys = [_text(t.slice) for t in node.targets if isinstance(t, ast.Subscript) and _is_environ(t.value)]
        return [f"os.environ[{key!r}] = ..." for key in keys if key in names]
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args):
        return []
    method, first = node.func.attr, node.args[0]
    key = _text(first)
    if method in _MUTATORS and _is_environ(node.func.value):
        if key in names:
            return [f"os.environ.{method}({key!r}, ...)"]
        return [f"os.environ.{method}({{...}})"] if isinstance(first, ast.Dict) and any(_text(k) in names for k in first.keys) else []
    if method in ("putenv", "setenv") and key in names:
        return [f"{'os' if method == 'putenv' else 'monkeypatch'}.{method}({key!r}, ...)"]
    return []


def _file_findings(parsed: ParsedFile, config_vars: "Collection[str]") -> "list[Finding]":
    if not any(name in parsed.source for name in config_vars):
        return []
    return [
        Finding(parsed.rel, node.lineno, RULE, f"{what}: numba has cached it already or keeps it for the whole process; use CUDA_VISIBLE_DEVICES or a subprocess env")
        for node in walk(parsed.tree)
        if isinstance(node, (ast.Assign, ast.Call))
        for what in _writes(node, config_vars)
    ]


def _find_check(
    root: Union[str, Path],
    *,
    config_vars: "Collection[str]" = CONFIG_VARS,
    exclude_parts: "Collection[str]" = (),
    file_patterns: "Collection[str]" = TEST_FILES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def per_file(parsed: ParsedFile) -> "list[Finding]":
        if not wanted(parsed, exclude_parts, file_patterns):
            return []
        return _file_findings(parsed, config_vars)

    return findings_check(root, per_file, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


def find_numba_config_env_mutation(
    root: Union[str, Path],
    *,
    config_vars: "Collection[str]" = CONFIG_VARS,
    exclude_parts: "Collection[str]" = (),
    file_patterns: "Collection[str]" = TEST_FILES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every in-process write of *config_vars* in the test files under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*).
    """
    found: "list[Finding]" = run_check(
        _find_check(root, config_vars=config_vars, exclude_parts=exclude_parts, file_patterns=file_patterns, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    )
    return found


def _assert_check(
    root: Union[str, Path],
    *,
    config_vars: "Collection[str]" = CONFIG_VARS,
    exclude_parts: "Collection[str]" = (),
    file_patterns: "Collection[str]" = TEST_FILES,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    check = _find_check(root, config_vars=config_vars, exclude_parts=exclude_parts, file_patterns=file_patterns, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    return reporting(check, gate="numba_config_env_mutation", guidance='set CUDA_VISIBLE_DEVICES instead, or put the variable in a subprocess env', baseline_path=baseline_path, refresh=refresh)


@checked_per_file(_assert_check)
def assert_no_numba_config_env_mutation(
    root: Union[str, Path],
    *,
    config_vars: "Collection[str]" = CONFIG_VARS,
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
            config_vars=config_vars,
            exclude_parts=exclude_parts,
            file_patterns=file_patterns,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
