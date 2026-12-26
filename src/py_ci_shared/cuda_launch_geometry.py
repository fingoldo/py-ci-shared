"""A CUDA kernel launch takes its block size from the device (occupancy, registers, shared memory), not from a literal tuned on one card.

``kernel((grid,), (256,), (args...))`` fixes the threads per block at a number measured on the developer's card. The best block size depends on the card (SM count, registers per SM, shared
memory per SM, maximum threads per SM) and on the kernel (registers and shared memory per thread); a 6-SM consumer card and a 100-SM data-centre card want different geometry, and the
literal is wrong on every other card. The block size has to come from the device: occupancy over the kernel's measured ``num_regs`` / ``shared_size_bytes`` and the device attributes, a
tuning-cache sweep over those hardware-valid candidates, or a helper doing that.

* ``cuda-literal-block-size`` (hard): a call shaped like a launch, ``f(grid_tuple, block_tuple, args_tuple_or_list)``, whose block tuple holds an integer literal other than 1, a module
  constant bound to such a literal, or a local name bound once to one. A block of 1 is a one-thread kernel (nothing to choose) and is not reported.

* The same rule for the launches the strict shape misses (reported for a block of at least 32 threads, since a tuple in the second slot of a call is often a shape): the grid or the arguments in a name or any
  expression (``kern(grid, (256,), (x,))``, ``kern((n,), (256,), args)``), a block spelled as arithmetic over literals (``(2 * 128,)``) or ``int(256)``, and the numba launch ``kern[blocks, 256](x)``. A call on a numpy
  or cupy module is never a launch.

Not reported: a block built from a call, an attribute or arithmetic over names (``(min(256, dev.max_threads),)``, ``(width,)`` from a helper), and any name bound more than once or to
anything but an integer literal. A name imported from ANOTHER module in the same corpus (``from ._kernel import BLOCK``) is followed to that module's own module-level binding, so a
constant defined once and launched from a different file is still caught - cross-package and external imports (anything the corpus does not itself contain) are not followed.

Suppression: ``# launch-ok: <reason>`` on the first or last line of the call; a marker with an empty reason does not suppress. The reason is the review: why this geometry cannot move (a warp-per-item kernel, a shared array sized by
the block at compile time, a tile shape that is the algorithm).

Usage in a consumer's meta test::

    from py_ci_shared.cuda_launch_geometry import assert_cuda_launch_geometry

    def test_cuda_launches_take_their_block_size_from_the_device():
        assert_cuda_launch_geometry("src", min_files=50, baseline_path="the consumer's own baseline file")
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional, Union

from ._core import Baseline, Finding, ImportAliases, nodes_of
from ._core.markers import has_marker, own_lines
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._cuda_units import launch_bindings, int_literal, launch_block

__all__ = ["MARKER", "RULE", "assert_cuda_launch_geometry", "find_cuda_launch_geometry"]

RULE = "cuda-literal-block-size"
MARKER = "launch-ok:"


_MIN_LOOSE_BLOCK = (
    32  # a loose launch (below) is reported only for a block of at least a warp: a tuple of 2 or 3 in the second slot of a call is usually a shape
)


#: One block dimension of a launch: its literal value, or the ``(module, name)`` it is imported from, resolved once every file of the corpus is read.
_Element = Union[int, "tuple[str, str]", None]
_Launch = tuple[str, int, bool, "list[_Element]"]


def _element_value(element: ast.expr, names: ImportAliases) -> "_Element":
    """An integer literal, a name that the scope it is read from binds once, to such a literal, or the module and name it is imported from."""
    value = int_literal(element)
    if value is None and isinstance(element, ast.Name):
        bound = names.value_of(element)
        if bound is not None:
            return int_literal(bound)
        module, _, attr = (names.qualified_name(element) or "").rpartition(".")
        return module, attr
    return value


def _launches_in(tree: ast.Module, rel: str, py_lines: "list[str]") -> "list[_Launch]":
    """``(rel, line, strict, block dimensions)`` of every unmarked kernel launch of a module."""
    names = ImportAliases.from_tree(tree, scoped=True)
    out: "list[_Launch]" = []
    for call in nodes_of(tree, ast.Call):
        shape = launch_block(call)
        if shape is None or has_marker(py_lines, MARKER, *own_lines(call)):
            continue
        elements, strict = shape
        out.append((rel, call.lineno, strict, [_element_value(element, names) for element in elements]))
    return out


def _literal_findings(launches: "list[_Launch]", corpus_scopes: "dict[str, dict[str, Optional[int]]]") -> "list[Finding]":
    """The launches whose block size (other than 1) is a literal, their own or a module-level binding of another module of the corpus
    (one hop; a re-exported alias of an alias is not followed)."""
    out: "list[Finding]" = []
    for rel, line, strict, elements in launches:
        sizes = []
        for element in elements:
            value = corpus_scopes.get(element[0], {}).get(element[1]) if isinstance(element, tuple) else element
            if value is not None and value != 1 and (strict or value >= _MIN_LOOSE_BLOCK):
                sizes.append(value)
        if sizes:
            out.append(
                Finding(
                    rel,
                    line,
                    RULE,
                    f"the block size {tuple(sizes)} of this kernel launch is a literal: derive it from the device (occupancy over the kernel's registers and shared memory and the card's limits) or mark `# launch-ok: <reason>`",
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
    # ``corpus_scopes``: every parsed file's own module-level int-literal bindings, keyed by its dotted module path WITHOUT the package prefix a relative import target lacks too
    # (``ImportAliases`` records a relative import's target with its leading dots, e.g. "._fe_accuracy_gate_kernel"; the key here is built the same way from the file's own relative path).
    corpus_scopes: "dict[str, dict[str, Optional[int]]]" = {}
    launches: "list[_Launch]" = []

    def visit(parsed: ParsedFile) -> None:
        dotted = "." + parsed.rel[:-3].replace("/", ".").rsplit(".", 1)[-1] if parsed.rel.endswith(".py") else None
        if dotted:
            corpus_scopes[dotted] = launch_bindings(parsed.tree.body)
        launches.extend(_launches_in(parsed.tree, parsed.rel, parsed.lines))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(_literal_findings(launches, corpus_scopes), key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_cuda_launch_geometry(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every kernel launch under *root* whose block size is a literal, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read
    the code must not pass it.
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
    def report(found: "list[Finding]") -> None:
        guidance = "take the block size from the device (occupancy over num_regs / shared_size_bytes and the card's limits, or a helper that does), or mark the launch `# launch-ok: <reason>`"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="cuda_launch_geometry", refresh_command="PY_CI_SHARED_REFRESH=cuda_launch_geometry")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} CUDA launch(es) with a literal block size; {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_cuda_launch_geometry(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any kernel launch with a literal block size, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(_assert_check(root, baseline_path=baseline_path, refresh=refresh, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
