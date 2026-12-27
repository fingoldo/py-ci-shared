"""``np.asarray(x).shape[0]`` / ``len(np.asarray(x))`` copies an array only to read its size.

On a plain ndarray the conversion is free, so the line looks harmless. On a lazy or device-backed array it is a full transfer of the data, made to learn a number the object already knows. Flagged:
``np.asarray`` / ``np.array`` (also ``numpy.``) used only through ``.shape``, ``.size`` or ``.ndim``, and ``len()`` of one. A line marked ``# length-ok: <reason>`` is accepted: the argument is a host
array or a list.

Usage in a consumer's meta test::

    from py_ci_shared.array_copy_for_size import assert_no_array_copy_for_size

    def test_no_copy_to_read_a_size():
        assert_no_array_copy_for_size("src")
"""

from __future__ import annotations

import ast
from collections.abc import Collection
from pathlib import Path
from typing import Optional, Union

from ._core.unparse import unparse_stable
from ._core import Finding, child_nodes, nodes_of
from ._core.markers import has_marker
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check
from ._core.scan import ParsedFile
from ._core.site_gate import reporting, wanted

__all__ = ["MARKER", "RULE", "assert_no_array_copy_for_size", "find_array_copy_for_size"]

RULE = "array-copy-for-size"
MARKER = "length-ok"
_SIZES = frozenset({"shape", "size", "ndim"})
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _is_conversion(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and node.args):
        return False
    func = node.func
    return isinstance(func, ast.Attribute) and func.attr in ("asarray", "array") and isinstance(func.value, ast.Name) and func.value.id in ("np", "numpy")


def _is_size_read(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in _SIZES and _is_conversion(node.value)
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len" and len(node.args) == 1 and _is_conversion(node.args[0])


def _file_findings(parsed: ParsedFile) -> "list[Finding]":
    if "asarray" not in parsed.source and "array(" not in parsed.source:
        return []
    out: "list[Finding]" = []
    if not any(_is_size_read(node) for node in nodes_of(parsed.tree, ast.Attribute, ast.Call)):
        return out
    stack: "list[tuple[ast.AST, tuple[str, ...]]]" = [(parsed.tree, ())]
    while stack:
        node, scope = stack.pop()
        if _is_size_read(node) and not has_marker(parsed.lines, MARKER, node.lineno):  # type: ignore[attr-defined]
            where = ".".join(scope) or "<module>"
            message = f"`{unparse_stable(node)}` in {where} copies the array to read its size; read `.shape` of the object itself"
            out.append(Finding(parsed.rel, node.lineno, RULE, message))  # type: ignore[attr-defined]
        inner = (*scope, node.name) if isinstance(node, _SCOPES) else scope
        stack.extend((child, inner) for child in child_nodes(node))
    return out


def _find_check(
    root: Union[str, Path],
    *,
    exclude_parts: "Collection[str]" = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def per_file(parsed: ParsedFile) -> "list[Finding]":
        if not wanted(parsed, exclude_parts):
            return []
        return _file_findings(parsed)

    return findings_check(root, per_file, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


def find_array_copy_for_size(
    root: Union[str, Path],
    *,
    exclude_parts: "Collection[str]" = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every size read through a fresh conversion under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*).
    """
    found: "list[Finding]" = run_check(_find_check(root, exclude_parts=exclude_parts, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
    return found


def _assert_check(
    root: Union[str, Path],
    *,
    exclude_parts: "Collection[str]" = (),
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    check = _find_check(root, exclude_parts=exclude_parts, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    return reporting(check, gate="array_copy_for_size", guidance='read .shape of the object itself, or mark a host argument `# length-ok: <reason>`', baseline_path=baseline_path, refresh=refresh)


@checked_per_file(_assert_check)
def assert_no_array_copy_for_size(
    root: Union[str, Path],
    *,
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
            exclude_parts=exclude_parts,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
