"""A test that searches a folder for offenders passes when the folder is gone.

``glob``, ``rglob`` and ``os.walk`` give nothing for a missing folder and raise nothing. After a move of the package, or with a wrong ``parents[N]``, a test that
collects offenders and asserts that there are none is green and checks nothing. One such gate was dead for 142 days.

Two rules, over the test files (``test_*.py`` and ``*_test.py``):

``scan-folder-missing``
    A walked folder that the file builds from ``__file__`` and literals does not exist.
``scan-without-floor``
    A test walks such a folder and every judgement in it passes on an empty walk (``assert not offenders``, ``assert offenders == []``), with no floor:
    ``assert files``, ``assert len(files) >= 3``, ``assert FOLDER.is_dir()`` or :func:`require_scanned`. Skipping a missing folder is no floor.

A scan that may be empty is accepted in place: ``# scan-floor-ok: <reason>`` on the line of the walk.

Usage::

    from py_ci_shared.scan_without_floor import assert_scan_without_floor

    def test_scans_have_a_floor():
        assert_scan_without_floor(".")
"""

from __future__ import annotations

import ast
import os
from collections.abc import Sized
from pathlib import Path
from typing import NamedTuple, Optional, Union

from ._core import Finding, ImportAliases, ParsedFile, nodes_of
from ._core import walk as shared_walk
from ._core.folders import Listing
from ._core.perfile import collected_over
from ._core.markers import marker_hint, marker_reason
from ._core.shared_helpers import assigned_names, final_name

__all__ = ["RULE_MISSING", "RULE_NO_FLOOR", "assert_scan_without_floor", "require_scanned", "find_scans_without_floor"]

RULE_NO_FLOOR = "scan-without-floor"
RULE_MISSING = "scan-folder-missing"
MARKER = "scan-floor-ok"
_WALKS = frozenset({"glob", "rglob", "iterdir", "walk"})
_EXISTS = frozenset({"is_dir", "exists", "require_scanned"})


def require_scanned(scanned: "Union[int, Sized]", what: str, minimum: int = 1) -> None:
    """Fail when a scan saw less than *minimum* of *what*: an empty scan must not read as a clean one."""
    count = scanned if isinstance(scanned, int) else len(scanned)
    if count < minimum:
        raise AssertionError(f"scanned {count} {what}, at least {minimum} expected: is the folder still where the test looks?")


def _called(func: ast.expr, aliases: ImportAliases) -> Optional[str]:
    """The last name of what is called, under the name it was defined with: ``P(...)`` below ``from pathlib import Path as P`` is ``Path``."""
    return (aliases.qualified_name(func) or "").rsplit(".", 1)[-1] or final_name(func)


def _folder(node: ast.expr, file: Path, names: "dict[str, Path]", aliases: ImportAliases) -> Optional[Path]:
    """The path that ``Path(__file__).resolve().parents[1] / "src"`` stands for, or None when the source does not tell."""
    if isinstance(node, ast.Name):
        return file if node.id == "__file__" else names.get(node.id)
    if isinstance(node, ast.Call):
        name = _called(node.func, aliases)
        if name in ("Path", "str") and len(node.args) == 1:
            return _folder(node.args[0], file, names, aliases)
        if name in ("resolve", "absolute") and isinstance(node.func, ast.Attribute):
            return _folder(node.func.value, file, names, aliases)
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        base = _folder(node.left, file, names, aliases)
        part = node.right.value if isinstance(node.right, ast.Constant) else None
        return base / part if base is not None and isinstance(part, str) else None
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        base = _folder(node.value, file, names, aliases)
        return None if base is None else base.parent
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
        base = _folder(node.value.value, file, names, aliases)
        index = node.slice.value if isinstance(node.slice, ast.Constant) else getattr(getattr(node.slice, "value", None), "value", None)
        if base is None or not isinstance(index, int) or not 0 <= index < len(base.parents):
            return None
        return base.parents[index]
    return None


def _constants(body: "list[ast.stmt]", file: Path, known: "dict[str, Path]", aliases: ImportAliases) -> "dict[str, Path]":
    names = dict(known)
    for stmt in body:
        for target, value in assigned_names(stmt):
            path = _folder(value, file, names, aliases)
            if path is not None:
                names[target] = path
    return names


def _walked(node: ast.Call, file: Path, names: "dict[str, Path]", aliases: ImportAliases) -> Optional[Path]:
    name = _called(node.func, aliases)
    if name not in _WALKS:
        return None
    if name == "walk" and node.args:  # os.walk(folder)
        return _folder(node.args[0], file, names, aliases)
    return _folder(node.func.value, file, names, aliases) if isinstance(node.func, ast.Attribute) else None


def _passes_when_empty(test: ast.expr) -> bool:
    """``not offenders``, ``offenders == []``, ``len(offenders) == 0``."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return True
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq):
        other = test.comparators[0]
        empty = isinstance(other, (ast.List, ast.Set, ast.Tuple)) and not other.elts
        return empty or (isinstance(other, ast.Dict) and not other.keys) or (isinstance(other, ast.Constant) and other.value == 0)
    return False


def _has_floor(func: ast.AST) -> bool:
    for node in shared_walk(func):
        if isinstance(node, ast.Call) and final_name(node.func) in _EXISTS:
            return True
        if isinstance(node, ast.Assert) and not _passes_when_empty(node.test):
            return True
    return False


class _Walk(NamedTuple):
    """A folder scan in a test, with what it is when the folder is missing and what it is otherwise."""

    folder: str
    missing: Finding
    present: Optional[Finding]


def _walks_in(parsed: ParsedFile, root: Path) -> "list[_Walk]":
    name = Path(parsed.rel).name
    if not (name.startswith("test_") or name.endswith("_test.py")):
        return []
    file = root / parsed.rel
    aliases = ImportAliases.from_tree(parsed.tree)
    module = _constants(parsed.tree.body, file, {}, aliases)
    out: list[_Walk] = []
    for func in nodes_of(parsed.tree, ast.FunctionDef, ast.AsyncFunctionDef):
        if not func.name.startswith("test"):
            continue
        names = _constants(func.body, file, module, aliases)
        walks = [(call, path) for call in nodes_of(func, ast.Call) for path in (_walked(call, file, names, aliases),) if path is not None]
        judged = any(isinstance(node, ast.Assert) for node in shared_walk(func))
        floor = _has_floor(func)
        for call, path in walks:
            reason = marker_reason(parsed.lines, MARKER, call.lineno)
            if reason:
                continue
            hint = marker_hint(MARKER, reason)
            message = f"{func.name}() walks {path.as_posix()}, which does not exist, so it checks nothing"
            missing, present = Finding(parsed.rel, call.lineno, RULE_MISSING, message + hint), None
            if judged and not floor and path not in file.parents:
                message = f"{func.name}() passes when the walk of {path.name}/ finds nothing; add require_scanned(count, what) or assert the folder exists"
                present = Finding(parsed.rel, call.lineno, RULE_NO_FLOOR, message + hint)
            out.append(_Walk(os.fspath(path), missing, present))
    return out


def find_scans_without_floor(root: Union[str, Path], *, min_files: int = 1, allow_unparsed: bool = False, use_git: Optional[bool] = None) -> "list[Finding]":
    """Both rules over the test files under *root*, sorted by path and line."""
    base = Path(root).resolve()
    walks, scan = collected_over(base, lambda parsed: _walks_in(parsed, base), min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    disk = Listing()  # whether a folder is there is no property of the test file: asked in every run
    found = (walk.present if disk.kind(walk.folder) == "folder" else walk.missing for walk in walks)
    return sorted(filter(None, found), key=lambda f: (f.path, f.line))


def assert_scan_without_floor(root: Union[str, Path], *, min_files: int = 1, allow_unparsed: bool = False, use_git: Optional[bool] = None) -> None:
    """Fail on a test whose folder scan can be empty without anybody noticing."""
    found = find_scans_without_floor(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    if found:
        raise AssertionError(f"{len(found)} scan(s) that pass on an empty folder:\n  " + "\n  ".join(f.render() for f in found))
