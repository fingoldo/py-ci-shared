"""``shutil.which``, which on Windows looks in the current folder before ``PATH``, even when ``path`` is given.

A ``claude.cmd`` or ``nvidia-smi.exe`` that lies in a folder with downloaded files is then started with the rights of the user.

Reported: every call of ``shutil.which`` in a function that never asks for the current folder (``getcwd``, ``cwd``, ``curdir``) to compare the result
with it. A line marked ``# cwd-ok: <reason>`` is left out.

Usage in a consumer's meta test::

    from py_ci_shared.cwd_program_lookup import assert_cwd_program_lookup

    def test_cwd_program_lookup():
        assert_cwd_program_lookup("src")
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Optional, Union

from ._core.node_index import nodes_of
from ._core.scan import ParsedFile
from ._core.gate_scan import findings_over
from ._core.markers import has_marker, own_lines
from ._core.node_index import walk
from ._core import Baseline, Finding, ImportAliases
from ._core.source import text_lines
from ._core.unparse import unparse_stable

__all__ = ["RULE", "assert_cwd_program_lookup", "find_cwd_program_lookup"]

RULE = "cwd-program-lookup"


_ASKS = re.compile(r"\b(?:getcwd|getcwdb|cwd|curdir)\b")


def _findings_in(parsed: ParsedFile) -> list[Finding]:
    """The findings in one parsed file."""
    if "which" not in parsed.source:
        return []
    tree, rel, lines = parsed.tree, parsed.rel, text_lines(parsed.source)
    aliases = ImportAliases.from_tree(tree)
    answered: set[int] = set()
    for fn in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        used = (n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else "" for n in walk(fn))
        if any(_ASKS.fullmatch(name) for name in used):
            answered.update(id(n) for n in walk(fn))
    out: list[Finding] = []
    for node in nodes_of(tree, ast.Call):
        if not isinstance(node, ast.Call) or id(node) in answered:
            continue
        func = node.func
        is_which = (aliases.qualified_name(func) or "").lstrip("_") == "shutil.which" or (
            isinstance(func, ast.Attribute) and func.attr == "which" and isinstance(func.value, ast.Name) and func.value.id.lstrip("_") == "shutil"
        )
        if is_which and not has_marker(lines, "cwd-ok", *own_lines(node)):
            message = f"`{unparse_stable(node)}` finds a program in the current folder first on Windows"
            out.append(Finding(rel, node.lineno, RULE, message))
    return out


def find_cwd_program_lookup(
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
    return findings_over(root, _findings_in, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


def assert_cwd_program_lookup(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_cwd_program_lookup(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = "join the absolute entries of PATH yourself, or drop a result that lies in the current folder; # cwd-ok: <reason> otherwise"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="cwd_program_lookup", refresh_command="PY_CI_SHARED_REFRESH=cwd_program_lookup")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} cwd-program-lookup finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
