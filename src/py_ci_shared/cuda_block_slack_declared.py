"""A column-block sizing call in a function that sorts on the device declares the scratch the sort needs (``slack=``), as the arrays the block keeps are not the whole peak.

``block = fit_items(device_room(cp), n * 36, n_cols)`` sizes a block from the bytes of the arrays it keeps. A device sort (``cp.sort``, ``argsort``, thrust through cupy) holds a workspace of about
one more copy of its keys, and a packing expression holds one temporary per operand: a block sized to fill the room runs the sort out of memory, and a thrust allocation failure inside cupy aborts the
whole process (measured: a 100000 x 500 fit died with ``Fatal Python error: Aborted`` when the 0.25 share that had hidden this was removed from a packed-key sort). The call has to say what the sort adds:
``slack=2.0`` (a factor on the per-item bytes) or a per-item figure that lists the scratch and a marker.

* ``cuda-block-without-slack`` (advisory, use a baseline): in a function whose body calls a sort (``sort``, ``argsort``, ``lexsort``, ``device_sort``, ``device_argsort``, ``unique``), a call to one of
  the block sizers (``fit_items``, ``pool_column_block``, ``max_items``) without a ``slack`` keyword.

Not reported: a sizer call in a function that does not sort, a sizer call with a ``slack`` keyword (any value, including ``1.0``, which says the figure is the peak), and a call carrying the marker.

Suppression: ``# slack-ok: <reason>`` on any line of the call. The reason is the review (the per-item figure already counts the sort workspace, the sort is on the host). An empty reason does not suppress.

Usage in a consumer's meta test::

    from py_ci_shared.cuda_block_slack_declared import assert_cuda_block_slack_declared

    def test_cuda_block_slack_declared():
        assert_cuda_block_slack_declared("src", min_files=50, baseline_path="the consumer's own baseline file")
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Baseline, Finding, ImportAliases, refresh_requested, nodes_of
from ._core.markers import has_marker, own_lines
from ._core import ParsedFile
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check

__all__ = ["DEFAULT_NOTE", "REFRESH_FLAG", "BLOCK_SIZERS", "MARKER", "RULE", "SORTS", "assert_cuda_block_slack_declared", "find_cuda_block_slack_declared"]

REFRESH_FLAG = "--refresh-cuda-block-slack-declared-baseline"
DEFAULT_NOTE = "reviewed: see the site comment"
RULE = "cuda-block-without-slack"
MARKER = "slack-ok:"
BLOCK_SIZERS = frozenset({"fit_items", "pool_column_block", "max_items"})
SORTS = frozenset({"sort", "argsort", "lexsort", "device_sort", "device_argsort", "unique"})


def _findings_in(parsed: ParsedFile) -> "list[Finding]":
    tree, rel, lines = parsed.tree, parsed.rel, parsed.lines
    found: "dict[int, Finding]" = {}
    if BLOCK_SIZERS.isdisjoint(parsed.words):
        return []
    aliases = ImportAliases.from_tree(tree)
    if not any(aliases.is_called(call, BLOCK_SIZERS) for call in nodes_of(tree, ast.Call)):
        return []
    for fn in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        calls = list(nodes_of(fn, ast.Call))
        if not any(aliases.is_called(c, SORTS) for c in calls):
            continue
        for call in calls:
            if not aliases.is_called(call, BLOCK_SIZERS) or any(kw.arg == "slack" for kw in call.keywords):
                continue
            if has_marker(lines, MARKER, *own_lines(call)):
                continue
            message = f"{aliases.called(call)}(...) sizes a block in a function that sorts on the device without declaring the sort's scratch: pass `slack=<factor>` or mark `# slack-ok: <reason>`"
            found.setdefault(call.lineno, Finding(rel, call.lineno, RULE, message))
    return list(found.values())


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    return findings_check(root, _findings_in, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


def find_cuda_block_slack_declared(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every block-sizing call without ``slack=`` in a function that sorts, under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code
    must not pass it.
    """
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


def _assert_check(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    grow: Optional[bool] = None,
    request: Any = None,
    new_note: str = DEFAULT_NOTE,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: "list[Finding]") -> None:
        guidance = "pass `slack=<factor>` for the scratch the device sort holds (or list it in the per-item bytes and mark `# slack-ok: <reason>`)"
        if baseline_path is not None:
            baseline = Baseline(
                baseline_path, gate="cuda_block_slack_declared", refresh_command="PY_CI_SHARED_REFRESH=cuda_block_slack_declared", new_note=new_note
            )
            baseline.enforce(
                found, refresh=refresh if refresh is not None else refresh_requested(REFRESH_FLAG, request), guidance=guidance, grow=grow, request=request
            ).raise_for_pytest()
            return
        if found:
            raise AssertionError(
                f"{len(found)} block sizing call(s) in sorting functions declare no slack; {guidance}:\n  " + "\n  ".join(f.render() for f in found)
            )

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_cuda_block_slack_declared(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    grow: Optional[bool] = None,
    request: Any = None,
    new_note: str = DEFAULT_NOTE,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any block-sizing call without ``slack=`` in a sorting function, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(
        _assert_check(
            root,
            baseline_path=baseline_path,
            refresh=refresh,
            grow=grow,
            request=request,
            new_note=new_note,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
