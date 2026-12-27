"""An out-of-fold buffer initialised with zeros/empty and filled per fold from a splitter that may skip rows.

``oof = np.zeros(n)`` then ``oof[va] = ...`` inside ``for tr, va in cv.split(X)`` is only right when every row is
validated exactly once. With a ``TimeSeriesSplit`` (the first block is never a validation fold), a group holdout or
any splitter handed in by the caller, the unvalidated rows keep ``0.0`` and a downstream model trains on them as if
they were predictions; with ``np.empty`` it trains on uninitialised memory. mlframe fixed it by hand in 324b0f8f3,
27f059ab4, 740c5a330, deb69ee3f and 4cccaff05.

Refined rule (the naive scan had 100% false positives on mlframe because it iterated locally built full-partition
``KFold`` objects): report only when (1) the buffer, named like ``oof``/``out_of_fold``/``holdout``, is ``np.empty``/``np.zeros``/``np.ones`` (also ``*_like``),
(2) it is filled by subscript assignment inside a loop over ``<splitter>.split(...)`` or over a function parameter
or attribute, where the splitter is NOT a ``KFold``/``StratifiedKFold``/``RepeatedKFold``/``LeaveOneOut``
constructed in the same function, and (3) the code of the function never checks coverage (no ``isnan``/``coverage``/``covered``;
the word in a comment or a docstring does not count) and the buffer is not later given ``.fill(...)``. ``np.empty`` is reported whatever the checks. The fix is
``np.full(shape, np.nan)``. Suppress with ``# oof-zero-ok: <reason>`` on the buffer line.

Usage in a consumer's meta test::

    from py_ci_shared.oof_buffer_zero_init import assert_oof_buffer_zero_init

    def test_oof_buffer_zero_init():
        assert_oof_buffer_zero_init("src", baseline_path=BASELINE_PATH)

``BASELINE_PATH`` is the consumer's own baseline file, kept in the consumer's repository.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any, Optional, Union
from collections.abc import Iterator

from ._core import Baseline, Finding, ImportAliases
from ._core import walk as shared_walk
from ._core.source import code_text
from ._core.call_names import call_name_or_none as _call_name
from ._core.markers import has_marker
from ._core.shared_helpers import ASSIGNMENTS, assigned_names, name_bindings, stored_targets
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = ["RULE", "SUPPRESSION", "assert_oof_buffer_zero_init", "find_oof_buffer_zero_init"]

RULE = "oof-buffer-zero-init"
SUPPRESSION = "# oof-zero-ok:"

_BUFFER_CTORS = frozenset({"zeros", "empty", "ones", "zeros_like", "empty_like", "ones_like"})
_FULL_PARTITION = frozenset({"KFold", "StratifiedKFold", "RepeatedKFold", "RepeatedStratifiedKFold", "LeaveOneOut"})
_UNWRAP = frozenset({"enumerate", "list", "tuple", "iter"})
_SPLITTERISH = re.compile(r"cv|split|fold", re.IGNORECASE)
_OOF_NAME = re.compile(r"oof|out_of_fold|holdout|hold_out", re.IGNORECASE)
_COVERAGE = re.compile(r"isnan|isfinite|coverage|covered|\.fill\(", re.IGNORECASE)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _own_nodes(func: ast.AST) -> "Iterator[ast.AST]":
    """The nodes of *func*'s own scope: a nested function has its own names, so its buffers and loops are not this function's."""
    stack = list(ast.iter_child_nodes(func))[::-1]
    while stack:
        node = stack.pop()
        if not isinstance(node, (*_FUNCTIONS, ast.Lambda, ast.ClassDef)):
            yield node
            stack.extend(list(ast.iter_child_nodes(node))[::-1])


def _is_mask(call: ast.Call) -> bool:
    """A boolean array marks rows; it is not a buffer of predictions."""
    return any(k.arg == "dtype" and getattr(k.value, "id", getattr(k.value, "attr", "")) in {"bool", "bool_"} for k in call.keywords)


def _buffers(func: ast.AST, aliases: ImportAliases) -> dict[str, tuple[int, str]]:
    out: dict[str, tuple[int, str]] = {}
    for node in (n for n in _own_nodes(func) if isinstance(n, ASSIGNMENTS)):
        for name, value in assigned_names(node):
            if not isinstance(value, ast.Call) or _is_mask(value):
                continue
            ctor = next((known for known in aliases.called_names(value) if known in _BUFFER_CTORS), None)
            if ctor is not None:
                out[name] = (getattr(node, "lineno", 0), ctor)
    return out


def _is_full_partition(node: ast.AST, aliases: ImportAliases) -> bool:
    return isinstance(node, ast.Call) and aliases.is_called(node, _FULL_PARTITION)


def _local_partition_names(func: ast.AST, aliases: ImportAliases) -> set[str]:
    return {name for name, value in name_bindings(func) if _is_full_partition(value, aliases)}


def _splitter_of(iterable: ast.expr) -> ast.expr:
    node = iterable
    while isinstance(node, ast.Call) and _call_name(node) in _UNWRAP and node.args:
        node = node.args[0]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {"split", "get_n_splits"}:
        return node.func.value
    return node


def _is_fold_loop(loop: ast.AST, params: set[str]) -> bool:
    """A loop over ``<splitter>.split(...)`` or over a splitter-like parameter/attribute, unpacking (train, valid)."""
    if not isinstance(loop, (ast.For, ast.AsyncFor)):
        raise TypeError(f"expected a for loop, got {type(loop).__name__}")
    node = loop.iter
    while isinstance(node, ast.Call) and _call_name(node) in _UNWRAP and node.args:
        node = node.args[0]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "split":
        return True
    if isinstance(node, ast.Name):
        # A parameter that does not look like a splitter is a fold source only when each item unpacks into (train, valid): ``for i, row in enumerate(rows)`` does not.
        return bool(_SPLITTERISH.search(node.id)) or (node.id in params and _item_pair(loop) is not None)
    return isinstance(node, ast.Attribute) and bool(_SPLITTERISH.search(node.attr))


def _item_pair(loop: ast.AST) -> "Optional[ast.Tuple]":
    """The two names each item of the loop unpacks into, looking through ``enumerate``."""
    target, iterable = getattr(loop, "target", None), getattr(loop, "iter", None)
    if isinstance(target, ast.Tuple) and target.elts and isinstance(iterable, ast.AST) and _call_name(iterable) == "enumerate":
        target = target.elts[-1]
    return target if isinstance(target, ast.Tuple) and len(target.elts) == 2 else None


def _train_in_index(loop: ast.AST, name: str) -> bool:
    """Whether the first name of the pair indexes the write: ``out[(1 << j) - 1 + k]`` over ``(j, k)`` pairs, where no fold writes at its train rows."""
    pair = _item_pair(loop)
    if pair is None or not isinstance(pair.elts[0], ast.Name):
        return False
    first = pair.elts[0].id
    for node in shared_walk(loop):
        for target in stored_targets(node):
            if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) and target.value.id == name:
                if any(isinstance(part, ast.Name) and part.id == first for part in shared_walk(target.slice)):
                    return True
    return False


def _is_local_full_partition(splitter: ast.expr, local: set[str], aliases: ImportAliases) -> bool:
    return _is_full_partition(splitter, aliases) or (isinstance(splitter, ast.Name) and splitter.id in local)


def _writes_subscript(loop: ast.AST, name: str) -> bool:
    for node in shared_walk(loop):
        if any(isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) and target.value.id == name for target in stored_targets(node)):
            return True
    return False


def _validation_index(loop: ast.AST) -> Optional[str]:
    """``va`` of ``for tr, va in <splitter>.split(...)``."""
    target = getattr(loop, "target", None)
    while isinstance(target, ast.Tuple) and target.elts:
        target = target.elts[-1]
    return target.id if isinstance(target, ast.Name) else None


def _writes_at(loop: ast.AST, name: str, index: Optional[str]) -> bool:
    """``name[va] = ...`` or ``name[va, :] = ...``: the fold's validation rows are what gets written."""
    for node in shared_walk(loop):
        for target in stored_targets(node):
            if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) and target.value.id == name:
                if any(isinstance(part, ast.Name) and part.id == index for part in shared_walk(target.slice)):
                    return True
    return False


def _findings_in(tree: ast.Module, rel: str, source: str, lines: list[str]) -> list[Finding]:
    out: list[Finding] = []
    seen: set[int] = set()
    aliases = ImportAliases.from_tree(tree)
    for func in (n for n in shared_walk(tree) if isinstance(n, _FUNCTIONS)):
        buffers = _buffers(func, aliases)
        if not buffers:
            continue
        local = _local_partition_names(func, aliases)
        params = {a.arg for a in (*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs)}
        covered = bool(_COVERAGE.search(code_text(source, func)))
        for loop in (n for n in _own_nodes(func) if isinstance(n, (ast.For, ast.AsyncFor))):
            if not _is_fold_loop(loop, params) or _is_local_full_partition(_splitter_of(loop.iter), local, aliases):
                continue
            for name, (line, ctor) in buffers.items():
                named = bool(_OOF_NAME.search(name)) and _writes_subscript(loop, name)
                if line in seen or _train_in_index(loop, name) or not (named or _writes_at(loop, name, _validation_index(loop))):
                    continue
                if covered and not ctor.startswith("empty"):
                    continue
                seen.add(line)
                if has_marker(lines, SUPPRESSION, line):
                    continue
                out.append(
                    Finding(
                        rel,
                        line,
                        RULE,
                        f"'{name}' starts as np.{ctor} and is filled per fold from a splitter that may not validate every row "
                        f"(loop line {loop.lineno}); initialise with np.full(shape, np.nan) so unvalidated rows stay NaN",
                    )
                )
    return out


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
        return sorted(out, key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_oof_buffer_zero_init(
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
    def verdict(found: Any) -> "None":
        guidance = "initialise the buffer with np.full(shape, np.nan), or assert coverage, or `# oof-zero-ok: <reason>`"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="oof_buffer_zero_init", refresh_command="PY_CI_SHARED_REFRESH=oof_buffer_zero_init")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} oof-buffer-zero-init finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(verdict)


@checked_per_file(_assert_check)
def assert_oof_buffer_zero_init(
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
