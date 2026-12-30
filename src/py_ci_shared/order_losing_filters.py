"""Row selections that silently lose the order of the index they were asked for.

``frame.iloc[idx]`` returns rows in ``idx`` order; the polars twin written as ``mask = np.zeros(n, bool); mask[idx] = True;
frame.filter(mask)`` returns them in FRAME order. The two branches agree only while ``idx`` is sorted, so a shuffled or
time-reversed index gives the polars path predictions aligned to the wrong targets with no error: one audit found the
OOF holdout off by 39.0 on reversed timestamps, and four sibling helpers with the same shape.

The scan flags a function that selects rows both positionally with an index (``.iloc[idx]``, ``.take(idx)``,
``.gather(idx)``) and by a boolean mask built from that same index (``m[idx] = True``, ``np.isin(x, idx)``,
``pl.col(c).is_in(idx)``) used as ``.filter(m)``, ``frame[m]`` or ``.loc[m]``: the two branches return the same rows in
different orders unless ``idx`` is sorted.

A mask that is meant to keep frame order (a set membership with no positional twin) is legitimate; list it in the
repository's allow table with the reason.

Usage from a repository's meta tests::

    from py_ci_shared.order_losing_filters import assert_no_order_losing_filters

    def test_no_order_losing_row_filters():
        assert_no_order_losing_filters(SOURCE_FILES, REPO_ROOT, ALLOWED)

Sources are read the way the interpreter reads them (a BOM is fine), and a file that cannot be read or parsed is
reported rather than skipped: a filter inside it would otherwise pass unseen.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping
from pathlib import Path

from ._core.node_index import block_children, names_read, nodes_of
from ._core.scopes import functions_around
from ._core.shared_helpers import bindings, name_bindings
from ._core.perfile import FileCheck, checked_per_file, listed_check, run_check
from ._core import ParsedFile, ScanResult

__all__ = ["OrderLosingFilter", "assert_no_order_losing_filters", "find_order_losing_filters"]

_MEMBERSHIP_CALLS = frozenset({"isin", "is_in", "in1d"})
_POSITIONAL_WORDS = ("iloc", "take", "gather")


class OrderLosingFilter:
    """One row selection by an index-derived mask: where it is and which mask it used."""

    __slots__ = ("key", "kind", "lineno", "mask", "path", "scope")

    def __init__(self, path: str, scope: str, lineno: int, mask: str, kind: str) -> None:
        self.path = path
        self.scope = scope
        self.lineno = lineno
        self.mask = mask
        self.kind = kind
        self.key = f"{path}::{scope}::{mask}"

    def __repr__(self) -> str:
        return f"{self.path}:{self.lineno} {self.scope}: {self.kind} ({self.mask})"


def _index_masks(func: ast.AST) -> dict[str, set[str]]:
    """``{mask name: the index names it was built from}`` for boolean masks built from an index array inside ``func``."""
    masks: dict[str, set[str]] = {}
    for t, value in bindings(func):  # m[idx] = True
        if not (isinstance(value, ast.Constant) and value.value is True):
            continue
        if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and not isinstance(t.slice, (ast.Constant, ast.Slice)):
            masks.setdefault(t.value.id, set()).update(names_read(t.slice))
    # m = np.isin(x, idx) / m = col.is_in(idx) / m = np.in1d(x, idx)
    for name, call in name_bindings(func):
        if isinstance(call, ast.Call) and call.args and (getattr(call.func, "attr", None) or getattr(call.func, "id", None)) in _MEMBERSHIP_CALLS:
            masks.setdefault(name, set()).update(names_read(call.args[-1]))
    return masks


def _positional_indices(func: ast.AST) -> set[str]:
    """Index names ``func`` selects rows with positionally: ``.iloc[i]``, ``.take(i)``, ``.gather(i)``."""
    out: set[str] = set()
    for node in nodes_of(func, ast.Subscript, ast.Call):
        if isinstance(node, ast.Subscript) and getattr(node.value, "attr", None) == "iloc":
            out |= names_read(node.slice)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) in ("take", "gather") and node.args:
            out |= names_read(node.args[0])
    return out


def _selections(func: ast.AST, masks: dict[str, set[str]]):
    """``(lineno, mask)`` for every row selection by one of ``masks`` (``.filter(m)``, ``x[m]``, ``x.loc[m]``)."""

    def mask_of(arg: ast.AST):
        """The mask name ``arg`` is, or wraps in a call such as ``pl.Series(mask)``; None otherwise."""
        if isinstance(arg, ast.Call) and len(arg.args) == 1:
            arg = arg.args[0]
        return arg.id if isinstance(arg, ast.Name) and arg.id in masks else None

    for node in nodes_of(func, ast.Call, ast.Subscript):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "filter" and node.args and mask_of(node.args[0]):
            yield node.lineno, mask_of(node.args[0])
        if isinstance(node, ast.Subscript) and not isinstance(node.ctx, ast.Store) and mask_of(node.slice):
            yield node.lineno, mask_of(node.slice)


def _functions(tree: ast.Module):
    """``(qualified name, node)`` for every function, with its enclosing classes and functions."""

    # An explicit stack in source order over the statement blocks, the only place a definition can sit.
    pending: list[tuple[ast.AST, str]] = [(child, "") for child in reversed(block_children(tree))]
    while pending:
        child, prefix = pending.pop()
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = f"{prefix}{child.name}"
            yield name, child
            inner_prefix = name + "."
        elif isinstance(child, ast.ClassDef):
            inner_prefix = f"{prefix}{child.name}."
        else:
            inner_prefix = prefix
        pending.extend((grandchild, inner_prefix) for grandchild in reversed(block_children(child)))


def _file_findings(parsed: ParsedFile) -> "list[OrderLosingFilter]":
    out: list[OrderLosingFilter] = []
    if parsed.words.isdisjoint(_POSITIONAL_WORDS):
        return out  # a finding needs a positional selection (``.iloc[...]``, ``.take(...)``, ``.gather(...)``), whose attribute name is spelled in the text
    tree, rel = parsed.tree, parsed.rel
    seen: set[tuple[str, str]] = set()
    selecting = [node for node in nodes_of(tree, ast.Attribute) if node.attr in _POSITIONAL_WORDS]
    around = {id(func) for func in functions_around(tree, selecting)}
    for scope, func in _functions(tree) if around else ():
        if id(func) not in around:
            continue
        positional = _positional_indices(func)
        if not positional:
            continue
        masks = {m: idx for m, idx in _index_masks(func).items() if idx & positional}
        for lineno, mask in _selections(func, masks) if masks else ():
            if (scope, mask) in seen:
                continue
            seen.add((scope, mask))
            out.append(
                OrderLosingFilter(rel, scope, lineno, mask, "a mask built from an index that also selects rows positionally keeps frame order, not index order")
            )
    return out


def _find_check(files: Iterable[Path], repo_root: Path, *, min_files: int = 1, allow_unparsed: bool = False) -> FileCheck:
    def report(found: "list[OrderLosingFilter]", scan: ScanResult) -> "list[OrderLosingFilter]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return found

    return listed_check(files, _file_findings, report, min_files=min_files, rel_root=Path(repo_root).resolve())


@checked_per_file(_find_check)
def find_order_losing_filters(files: Iterable[Path], repo_root: Path, *, min_files: int = 1, allow_unparsed: bool = False) -> list[OrderLosingFilter]:
    """Every row selection by a mask built from an index the same function also selects positionally, keyed ``path::function::mask``.

    Raises ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*), and
    ``EmptyScanError`` when fewer than *min_files* files parsed.
    """
    return run_check(_find_check(files, repo_root, min_files=min_files, allow_unparsed=allow_unparsed))


def _assert_check(
    files: Iterable[Path],
    repo_root: Path,
    allowed: Mapping[str, str] | None = None,
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    allowed = allowed or {}

    def report(results: "list[OrderLosingFilter]") -> None:
        found = {f.key: f for f in results}
        problems = [repr(found[k]) for k in sorted(set(found) - set(allowed))]
        problems += [f"stale entry {k}: no such row filter any more" for k in sorted(set(allowed) - set(found))]
        problems += [f"entry {k} gives no reason" for k in sorted(k for k, v in allowed.items() if k in found and not str(v).strip())]
        if problems:
            raise AssertionError("row filters that lose the index order:\n  " + "\n  ".join(problems))

    return _find_check(files, repo_root, min_files=min_files, allow_unparsed=allow_unparsed).then(report)


@checked_per_file(_assert_check)
def assert_no_order_losing_filters(
    files: Iterable[Path],
    repo_root: Path,
    allowed: Mapping[str, str] | None = None,
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on an order-losing row filter not in *allowed* (key -> reason), or on a stale or reasonless entry."""
    run_check(_assert_check(files, repo_root, allowed, min_files=min_files, allow_unparsed=allow_unparsed))
