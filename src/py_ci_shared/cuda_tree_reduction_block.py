"""A block-size helper whose result feeds a CUDA tree-reduction kernel must return a power of two.

``pyutilz.performance.gpu_hw_launch.block_size_for`` defaults to ``pow2=False`` and returns widths such as 96, 224 or 384 on realistic register and shared-memory pairs. A kernel that
halves its block (``for (int s = nt >> 1; s > 0; s >>= 1) { if (tid < s) sh[tid] += sh[tid + s]; }``) silently drops terms at such a width: 224 ones sum to 128, 768 ones to 512 (measured, finding
55-T2; mlframe avoids it today through ``pow2=True``, so this is a regression guard, not a defect hunt).

* ``cuda-tree-block-not-pow2`` (hard): a call ``block_size_for(K, ...)`` without ``pow2=True`` whose first argument ``K`` is a name that THIS module binds,
  through an assignment (in the same function, or at module level) or through a module-level function it calls, to a kernel named by a string literal
  (``cp.RawKernel(SRC, "rowsum")``, ``mod.get_function("rowsum")``, the name in place or behind a constant), where a string constant of this module defines
  ``__global__ void rowsum(`` with a halving loop (``s >>= 1`` / ``s /= 2`` as the loop step, started from a width that is not a literal: a warp-shuffle loop
  from 16 is not a block tree) and no width contract (an ``x & (x - 1)`` guard, ``__trap``, or ``pow2-ok:``).

The launch half of finding 55-T2 as the report specified it (match a launch to its kernel at file level) gave 9 of 9 false positives; this gate binds the CALL to the kernel by name inside one
module and stays silent on anything it cannot bind (a kernel passed as a parameter, taken from a dict, defined in another module).

The result counts when it goes on as it is: assigned to a name, returned, or written into a tuple (``kernel(grid, (block_size_for(kernel, ...),), args)``).

Not reported: ``pow2=True`` or any non-literal ``pow2=`` argument, a result that is assigned more than once in its function (the caller adjusts it), a call wrapped in another call
(``min(cap, block_size_for(...))``), a name that cannot be bound, a kernel declaring its contract.

Suppression: ``# pow2-ok: <reason>`` on a line of the call (how the host guarantees a power of two); ``// pow2-ok: <reason>`` in the kernel, or alone above it, declares the contract there. An empty reason does not suppress.

Measured on the mlframe snapshot of 2026-11-16: 0 hits. This is a cheap regression guard (documented as such, canary proves it fires); the one candidate the first draft reported, a warp-shuffle
`for (off = 16; off > 0; off >>= 1)` in `_pairs_analytic_gpu.py`, is why a literal start is excluded.

Usage in a consumer's meta test::

    from py_ci_shared.cuda_tree_reduction_block import assert_cuda_tree_reduction_block

    def test_tree_reduction_kernels_are_launched_with_pow2_blocks():
        assert_cuda_tree_reduction_block("src", min_files=50)
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ImportAliases, nodes_of, scan_python, walk
from ._core.markers import has_marker, own_lines
from ._core.source import text_lines
from ._core.node_index import parent_of
from ._core.shared_helpers import assigned_names, constant_of, name_bindings
from .cuda_kernel_integer_width import _strip_comments

__all__ = ["MARKER", "RULE", "assert_cuda_tree_reduction_block", "find_cuda_tree_reduction_block"]

RULE = "cuda-tree-block-not-pow2"
MARKER = "pow2-ok:"
_HELPER = "block_size_for"
_KERNEL = re.compile(r"__global__\s+(?:__launch_bounds__\s*\([^)]*\)\s*)?void\s+(\w+)\s*\(")
_HALVING = re.compile(r"for\s*\(\s*(?:unsigned\s+|int\s+|uint\w*\s+)?\w+\s*=\s*([^;{}]*);[^;{}]*;\s*\w+\s*(?:>>=\s*1|/=\s*2)\s*\)")
_CONTRACT = re.compile(r"&\s*\(\s*\w+(?:\.\w+)?\s*-\s*1\s*\)|__trap\s*\(")


def _kernel_spans(code: str) -> "dict[str, tuple[int, int, int]]":
    """Kernel name -> where its declaration, its body and what follows it start in *code*, a source without its comments."""
    out: "dict[str, tuple[int, int, int]]" = {}
    for match in _KERNEL.finditer(code):
        start = code.find("{", match.end())
        if start < 0:
            continue
        depth, i = 0, start
        while i < len(code):
            depth += (code[i] == "{") - (code[i] == "}")
            if depth == 0:
                break
            i += 1
        out[match.group(1)] = (match.start(), start, i + 1)
    return out


def _needs_pow2(text: str, code: str, head: int, start: int, end: int) -> bool:
    """The kernel halves a width that is no literal, and neither its code nor a reviewer says that the width is a power of two. *code* is *text*
    without its comments, line for line."""
    body = code[start:end]
    if all(m.group(1).strip().isdigit() for m in _HALVING.finditer(body)) or _CONTRACT.search(body):
        return False
    return not has_marker(text_lines(text), MARKER, code.count("\n", 0, head) + 1, code.count("\n", 0, end) + 1, comment="//")


def _tree_kernels(tree: ast.Module) -> "set[str]":
    names: "set[str]" = set()
    for node in nodes_of(tree, ast.Constant):
        if isinstance(node.value, str) and "__global__" in node.value:
            code = _strip_comments(node.value)
            names.update(name for name, span in _kernel_spans(code).items() if _needs_pow2(node.value, code, *span))
    return names


def _strings(node: ast.AST, tree: ast.Module) -> "set[str]":
    """The string literals in *node*, written in place or behind a name."""
    literals = (constant_of(n, tree) for n in walk(node) if isinstance(n, (ast.Constant, ast.Name)))
    return {literal.value for literal in literals if literal is not None and isinstance(literal.value, str)}


def _pow2_arg(call: ast.Call, tree: ast.Module) -> bool:
    """True when the call passes ``pow2=`` as anything but a literal ``False``: ``True`` is the fix, a variable is unknown and not judged."""
    for kw in call.keywords:
        if kw.arg == "pow2":
            literal = constant_of(kw.value, tree)
            return literal is None or literal.value is not False
        if kw.arg is None:
            return True  # **kwargs: unknown
    return False


def _assigns(body: ast.AST) -> "dict[str, list[ast.AST]]":
    out: "dict[str, list[ast.AST]]" = {}
    for name, value in name_bindings(body):
        out.setdefault(name, []).append(value)
    return out


def _module_assigns(tree: ast.Module) -> "dict[str, list[ast.AST]]":
    out: "dict[str, list[ast.AST]]" = {}
    for stmt in tree.body:
        for name, value in assigned_names(stmt):
            out.setdefault(name, []).append(value)
    return out


def _bound_kernels(values: "list[ast.AST]", functions: "dict[str, ast.AST]", trees: "set[str]", tree: ast.Module) -> "set[str]":
    """Tree-kernel names among the string literals of *values* and of the module functions they call."""
    names: "set[str]" = set()
    for value in values:
        names |= _strings(value, tree)
        for node in walk(value):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in functions:
                names |= _strings(functions[node.func.id], tree)
    return names & trees


def _is_unchecked(call: ast.Call, tree: ast.Module, aliases: ImportAliases) -> bool:
    """Whether *call* asks for a block size that need not be a power of two."""
    return aliases.is_called(call, _HELPER) and bool(call.args) and not _pow2_arg(call, tree)


def _goes_on_as_it_is(call: ast.Call, tree: ast.Module, local: "dict[str, list[ast.AST]]") -> bool:
    """Whether nothing adjusts the result: it is returned, written into a tuple, or assigned to names of one assignment each. A wrapper (bit rounding, a min
    with a cap) and a second assignment are the caller's own adjustment."""
    names = [name for name, values in local.items() if any(value is call for value in values)]
    if names:
        return all(len(local[name]) == 1 for name in names)
    return isinstance(parent_of(tree, call), (ast.Tuple, ast.List, ast.Return))


def _findings_in(tree: ast.Module, rel: str, lines: "list[str]") -> "list[Finding]":
    trees = _tree_kernels(tree)
    if not trees:
        return []
    functions: "dict[str, ast.AST]" = {fn.name: fn for fn in tree.body if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))}
    module_assigns, aliases = _module_assigns(tree), ImportAliases.from_tree(tree)
    out: "list[Finding]" = []
    for fn in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        local = _assigns(fn)
        for call in nodes_of(fn, ast.Call):
            if not (_is_unchecked(call, tree, aliases) and isinstance(call.args[0], ast.Name) and _goes_on_as_it_is(call, tree, local)):
                continue
            if has_marker(lines, MARKER, *own_lines(call)):
                continue
            first = call.args[0].id
            bound = _bound_kernels(local.get(first) or module_assigns.get(first) or [], functions, trees, tree)
            if bound:
                message = f"block_size_for({first}, ...) without pow2=True feeds the tree-reduction kernel {sorted(bound)[0]} (a halving loop that drops terms at a width such as 224): pass pow2=True, or declare the width contract and mark `# pow2-ok: <reason>`"
                out.append(Finding(rel, call.lineno, RULE, message))
    return out


def find_cuda_tree_reduction_block(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every ``block_size_for`` call without ``pow2=True`` bound to a tree-reduction kernel of its own module, sorted by path and line."""
    scan = scan_python(root, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    out: "list[Finding]" = []
    for parsed in scan:
        out.extend(_findings_in(parsed.tree, parsed.rel, parsed.lines))
    return sorted(out, key=lambda f: (f.path, f.line))


def assert_cuda_tree_reduction_block(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any ``block_size_for`` call without ``pow2=True`` whose kernel is a tree reduction of the same module."""
    found = find_cuda_tree_reduction_block(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    if found:
        raise AssertionError(
            f"{len(found)} block-size call(s) can return a non-power-of-two width for a tree-reduction kernel; pass pow2=True (or declare the contract in the kernel and mark `# pow2-ok: <reason>`):\n  "
            + "\n  ".join(f.render() for f in found)
        )
