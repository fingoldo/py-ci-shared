"""A device or host memory gate is sized from the bytes the operation needs plus a margin, not from a fraction of the card or of the free memory (free * 0.25, room // 5, a *_FRACTION constant).

``need <= 0.5 * free`` or ``block = (0.25 * room) // per_column`` ties the answer to the size of the card instead of the size of the work: on a 180 GB part a few hundred MB of upload is refused unless
90 GB are free, and on a 4 GB card the same share decides everything. The size the operation will hold (``need``) plus a margin (a tenth of it and a few MB) is compared with the absolute free room;
a block width is ``(room - margin) // per_item`` with the per-item bytes listing the scratch (sort workspace, expression temporaries) the peak really holds.

* ``cuda-memory-share-gates`` (advisory, use a baseline): a multiplication of a memory operand by a factor strictly between 0 and 1 (a float literal, or a module constant bound to one and named
  ``*FRACTION*`` / ``*SHARE*``), or a division of a memory operand by an integer literal of at least 2 (``// 5``, ``/ 4``). A memory operand is an expression naming ``free`` / ``room`` /
  ``avail*`` / ``vram`` / ``total_b`` / ``memGetInfo`` / ``device_room`` / ``pool_room*`` (a name, attribute or called function, case-insensitively, as a whole ``_``-separated word).

Not reported: a factor of 1 or more, a division by 1, an expression whose names carry none of those words as a whole ``_``-separated word, and any statement carrying the marker. The words are matched as
whole words, so ``free_energy * 0.5`` is reported: mark it.

Suppression: ``# share-ok: <reason>`` on any line of the expression's statement. The reason is the review (a pool limit that is a configured fraction, a tuning grid, a figure that is not memory). An
empty reason does not suppress.

Usage in a consumer's meta test::

    from py_ci_shared.cuda_memory_share_gates import assert_cuda_memory_share_gates

    def test_cuda_memory_share_gates():
        assert_cuda_memory_share_gates("src", min_files=50, baseline_path="the consumer's own baseline file")
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Baseline, Finding, refresh_requested, nodes_of
from ._core.markers import has_marker, own_lines
from ._core.shared_helpers import assigned_names
from ._core import ParsedFile
from ._core.shared_helpers import identifiers_in
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check

__all__ = ["DEFAULT_NOTE", "REFRESH_FLAG", "MARKER", "RULE", "assert_cuda_memory_share_gates", "find_cuda_memory_share_gates"]

REFRESH_FLAG = "--refresh-cuda-memory-share-gates-baseline"
DEFAULT_NOTE = "reviewed: see the site comment"
RULE = "cuda-memory-share-gates"
MARKER = "share-ok:"
_WORDS = {"free", "room", "vram", "memgetinfo", "device_room", "pool_room", "total_b", "free_b", "free_bytes", "free_device", "free_host"}
_WORD_RE = re.compile(r"[A-Za-z0-9]+")
_CONST_NAME = re.compile(r"FRACTION|SHARE|FRAC", re.IGNORECASE)


def _is_memory_name(name: str) -> bool:
    lowered = name.lower()
    if lowered in _WORDS or lowered.startswith(("avail", "pool_room", "device_room")):
        return True
    words = [w.lower() for w in _WORD_RE.findall(name)]
    return any(w in {"free", "room", "vram", "avail", "available", "memgetinfo"} for w in words)


def _is_memory(node: ast.AST) -> bool:
    return any(_is_memory_name(name) for name in identifiers_in(node))


def _share_literal(node: ast.AST, constants: "dict[str, float]") -> Optional[float]:
    if isinstance(node, ast.Constant) and isinstance(node.value, float) and 0.0 < node.value < 1.0:
        return node.value
    if isinstance(node, ast.Name) and node.id in constants:
        return constants[node.id]
    return None


def _statement_spans(tree: ast.Module) -> "dict[int, tuple[int, int]]":
    """Line of every node -> the span of the simple statement, or of the head of the block, holding it (a marker anywhere in it counts)."""
    return {number: span for stmt in nodes_of(tree, ast.stmt) for span in [own_lines(stmt)] for number in range(span[0], span[1] + 1)}


def _share_constants(tree: ast.Module) -> "dict[str, float]":
    constants: "dict[str, float]" = {}
    for stmt in tree.body:
        for name, value in assigned_names(stmt):
            if isinstance(value, ast.Constant) and isinstance(value.value, float) and 0.0 < value.value < 1.0 and _CONST_NAME.search(name):
                constants[name] = value.value
    return constants


def _message_for(node: ast.BinOp, constants: "dict[str, float]") -> str:
    """The finding text for a share-of-memory expression, empty when *node* is not one."""
    if isinstance(node.op, ast.Mult):
        for factor, other in ((node.left, node.right), (node.right, node.left)):
            share = _share_literal(factor, constants)
            if share is not None and _is_memory(other):
                return f"a memory gate or block is sized as {share:g} x a free/room figure: size it from the bytes the operation needs plus a margin against the absolute free room, or mark `# share-ok: <reason>`"
        return ""
    divisor = node.right
    if (
        isinstance(node.op, (ast.FloorDiv, ast.Div))
        and isinstance(divisor, ast.Constant)
        and isinstance(divisor.value, int)
        and not isinstance(divisor.value, bool)
        and divisor.value >= 2
    ):
        if _is_memory(node.left):
            return f"a memory gate or block is sized as a free/room figure divided by {divisor.value}: size it from the bytes the operation needs plus a margin against the absolute free room, or mark `# share-ok: <reason>`"
    return ""


def _findings_in(parsed: ParsedFile) -> "list[Finding]":
    tree, rel, lines = parsed.tree, parsed.rel, parsed.lines
    constants = _share_constants(tree)
    spans: "dict[int, tuple[int, int]]" = {}
    found: "dict[int, Finding]" = {}
    for node in nodes_of(tree, ast.BinOp):
        message = _message_for(node, constants)
        if not message:
            continue
        spans = spans or _statement_spans(tree)
        first, last = spans.get(node.lineno, (node.lineno, getattr(node, "end_lineno", node.lineno) or node.lineno))
        if has_marker(lines, MARKER, first, last):
            continue
        found.setdefault(node.lineno, Finding(rel, node.lineno, RULE, message))
    return list(found.values())


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    return findings_check(root, _findings_in, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


def find_cuda_memory_share_gates(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every memory gate or block sized as a share of a free/room figure under *root*, sorted by path and line.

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
        guidance = "compare the bytes the operation needs plus a margin (a tenth and a few MB) with the absolute free room, and list the scratch in the per-item bytes of a block width, or mark `# share-ok: <reason>`"
        if baseline_path is not None:
            baseline = Baseline(
                baseline_path, gate="cuda_memory_share_gates", refresh_command="PY_CI_SHARED_REFRESH=cuda_memory_share_gates", new_note=new_note
            )
            baseline.enforce(
                found, refresh=refresh if refresh is not None else refresh_requested(REFRESH_FLAG, request), guidance=guidance, grow=grow, request=request
            ).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} memory gate(s) sized as a share of free memory; {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_cuda_memory_share_gates(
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
    """Fail on any memory gate sized as a share of free memory, or with *baseline_path* on any finding the baseline does not accept."""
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
