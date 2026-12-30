"""Kernels written in Python with ``numba.cuda`` are checked for the four mistakes that corrupt results silently; every C++-string CUDA gate is blind to them.

The CUDA gates of this package read ``__global__`` text. A ``@cuda.jit`` function is Python: mlframe holds 21 such kernels (and 5 device helpers) in 9 files, and none of the gates sees
them (audit 2026-11-16, finding 53-T7). This gate reads the Python AST. A kernel is a function decorated with ``numba.cuda.jit`` however the import is spelled: ``from numba import cuda``
(also ``as _nb_cuda``), ``import numba.cuda as cuda``, ``import numba`` + ``numba.cuda.jit``, ``from numba.cuda import jit``; the decorator may carry arguments
(``@cuda.jit(cache=True)``, ``@cuda.jit("void(float32[:])")``). ``cuda.jit(device=True)`` is a device helper, not a kernel: it is never launched, so the launch-shape rules do not
apply to it (only the float rule reads it). Kernels nested in a factory (the mlframe habit: a ``_make_kernel()`` closure) are found; the body of a nested function inside a kernel is not
part of it. ``cuda.jit(sig)(func)`` called as a function, rather than used as a decorator, is not discovered.

Rules (all hard; every one is sound by construction, and narrow: where the code could be right for a reason the AST cannot see, the rule stays silent):

* ``numba-cuda-unguarded-grid-index``: a kernel parameter is subscripted with a global thread index (``cuda.grid(1)``, ``blockIdx.x * blockDim.x +
  threadIdx.x``, or a name derived from one, e.g. ``p = tid // n``) and nothing bounds that index: no enclosing ``if``/``while`` or ``for`` whose test or range
  holds a global index, no earlier ``if`` on one that leaves (``return``, ``raise``, and ``continue`` or ``break`` in a loop), no ``and``/``or``/conditional
  expression on one in the same statement, no ``min(i, n - 1)`` and no ``i % n``. The grid is rounded UP to whole blocks, so the last block's tail threads index
  past the array end: an illegal memory access, or silent corruption of the next allocation. A kernel launched with exactly as many threads as elements (``n ==
  blocks * threads``) is right without a guard and must say so with the marker. Not reported: the index of a stride (``for i in range(tid, n, width)``: the
  range bounds it) and ``row * n_columns + tid`` (a launch with a block per row and a thread per column bounds it).
* ``numba-cuda-divergent-syncthreads``: ``cuda.syncthreads()`` (or ``syncthreads_count/and/or``) inside an ``if``/``while`` whose test depends on
  ``threadIdx``/``cuda.grid``/``laneid`` (or a name derived from them), inside a ``for`` whose range does, or after an ``if`` of that kind that contains a
  ``return`` (or a ``continue``, ``break`` or ``raise``). A barrier that not every thread of the block reaches is undefined behaviour: a hang, or a barrier that
  releases early on the surviving threads and lets them read shared memory before it is written. ``blockIdx``-dependent branches are block-uniform and are not
  reported.
* ``numba-cuda-unsynchronised-rmw``: in a kernel, a read-modify-write (``acc[0] += x`` or ``acc[k] = acc[k] + x``) of a kernel parameter or a
  ``cuda.shared.array`` where the index is built only from constants, kernel parameters that are never rebound, ``blockIdx``/``blockDim``/``gridDim`` and the
  extents of a parameter (``x.shape[0]``, ``len(x)``), so EVERY thread of a block hits the same cell, and the statement is not under an ``if``/``while`` on a
  thread-dependent test (``if lane == 0:``) nor after an early ``return`` on one. A test that lets many threads through is no such test: a bounds check on the
  index (``if i < n:``, ``if i >= n: return``, with a bound that is not a literal), ``if tid != 0:`` and the threads left after ``if tid == 0: return``. A test
  on data (``if cls[i] == 2:``) and one from the block's size upwards (``if tid >= cuda.blockDim.x - 1:``) may pick one thread and are not judged. Concurrent
  plain ``+=`` loses updates; use ``cuda.atomic.add`` or reduce into a per-thread cell first. A plain store that does not read the cell (``out[0] = 1``) is not
  a read-modify-write and is not reported; a kernel launched with one thread per block is right and must say so with the marker.
* ``numba-cuda-float64-in-float32-kernel``: a function that spells float32 (``np.float32``, ``numba.float32``) AND float64 (``np.float64``, ``numba.float64``, ``np.double``), or whose
  explicit ``cuda.jit`` signature string says float32 with no float64, and then spells float64 in the body: on a consumer card FP64 runs at 1/32 to 1/64 of the FP32 rate, and the
  mix is the signature of a literal that was meant to follow the kernel's float type. Every float64 spelling of such a function is reported. A kernel that spells float64 alone is not
  reported (float64 may be the whole point; the C++ gates cover that question), nor is a float type held in a variable (``ft = np.float64`` in a factory).

Evaluated and rejected:

* Literal launch geometry (``kern[blocks, 256](...)``): ``cuda_launch_geometry`` already reports the numba form (``kern[blocks, 256](x)`` is its loose launch); a second rule would
  duplicate every finding.
* A "stride read on ``threadIdx.x``" rule (the proposal text of 53-T7): whether a ``x[tid * k]`` read is uncoalesced depends on the array layout and the launch, which the AST does not
  hold; the measured C++ analogue (``cuda_kernel_coalesced_reads``) needed a hand-tuned exemption list for the same reason.
* A "32-bit index product" rule (``cuda.grid(1) * n``): numba infers int64 for Python integers, so the overflow of the C++ ``int`` does not exist here unless the operand is an explicit
  ``np.int32``; a rule for that spelling was not measured and would be a guess.
* ``cuda.atomic.add`` missing on a data-dependent index (``hist[cls[i]] += 1``): whether two threads can share the cell depends on the data; only the thread-uniform index is decidable
  (rule 3).
* Float64 anywhere in a kernel: several kernels spell float64 on purpose (Pearson accumulators, MI statistics, DTW distances that must equal the CPU result; read in the source, not counted); the unmixed form is not
  decidable from the AST.

Suppression: ``# numba-cuda-ok: <reason>`` on the line of the finding, or on any line of the kernel's decorator and ``def`` header to cover the whole kernel. The reason is the review (why the
launch is exact, why one thread per block, why float64 is meant) and must be non-empty; an empty reason does not suppress.

Measured on the mlframe corpus (2026-11-16 snapshot, 25 kernels and 5 device helpers found by this discovery; the audit counted 21 and 5 on an earlier snapshot): 0 findings from all four rules.
The rules are therefore regression guards on that corpus; their seeded shapes are pinned by ``tests/test_numba_cuda_kernels.py`` and the canary.

Usage in a consumer's meta test::

    from py_ci_shared.numba_cuda_kernels import assert_numba_cuda_kernels

    def test_numba_cuda_kernels():
        assert_numba_cuda_kernels("src", min_files=50, baseline_path="the consumer's own baseline file")
"""

from __future__ import annotations

import ast
from ._core.scopes import body_nodes
from ._core.node_index import nodes_of
from ._core.ast_try import TRY_NODES
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, Optional, Union

from ._core import Baseline, Finding, ImportAliases, ParsedFile, child_nodes
from ._core.assignments import assigned, assigned_names
from ._core.markers import has_marker, own_lines
from ._core.perfile import collected_over
from ._core.unparse import unparse_stable

__all__ = [
    "MARKER",
    "RULE_DIVERGENT_SYNC",
    "RULE_FLOAT",
    "RULE_RMW",
    "RULE_UNGUARDED",
    "assert_numba_cuda_kernels",
    "find_numba_cuda_kernels",
    "kernel_functions",
]

MARKER = "numba-cuda-ok:"
RULE_UNGUARDED = "numba-cuda-unguarded-grid-index"
RULE_DIVERGENT_SYNC = "numba-cuda-divergent-syncthreads"
RULE_RMW = "numba-cuda-unsynchronised-rmw"
RULE_FLOAT = "numba-cuda-float64-in-float32-kernel"

_JIT = "numba.cuda.jit"
_SYNCS = frozenset({"numba.cuda.syncthreads", "numba.cuda.syncthreads_count", "numba.cuda.syncthreads_and", "numba.cuda.syncthreads_or"})
_THREAD_SOURCES = ("numba.cuda.threadIdx", "numba.cuda.grid", "numba.cuda.laneid")
_BLOCK_SOURCES = ("numba.cuda.blockIdx",)
_GRID_SOURCES = ("numba.cuda.grid",)
_SIZE_SOURCES = ("numba.cuda.blockDim", "numba.cuda.gridDim")
_UNIFORM_SOURCES = (*_BLOCK_SOURCES, *_SIZE_SOURCES)
_INDEX_SOURCES = (*_UNIFORM_SOURCES, *_THREAD_SOURCES)
_ORDERINGS = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)
#: ``np.int64(cuda.blockIdx.x)`` is the same index in a wider type.
_INTEGERS = ("int32", "int64", "uint32", "uint64", "intp")
_CASTS = frozenset({"int", *(f"{module}.{kind}" for module in ("numpy", "numba", "numba.types") for kind in _INTEGERS)})
_SMALLER_OF = frozenset({"min", "numpy.minimum"})
_F32 = frozenset({"numpy.float32", "numba.float32", "numba.types.float32", "cupy.float32"})
_F64 = frozenset({"numpy.float64", "numba.float64", "numba.types.float64", "cupy.float64", "numpy.double"})
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_Function = Union[ast.FunctionDef, ast.AsyncFunctionDef]


def _is(q: Optional[str], prefixes: "tuple[str, ...]") -> bool:
    return q is not None and any(q == p or q.startswith(p + ".") for p in prefixes)


def _walk_expr(node: ast.AST, closed: "Callable[[ast.AST], bool]" = lambda _node: False) -> "list[ast.AST]":
    """``ast.walk`` that does not enter a nested lambda, nor what *closed* names."""
    out: "list[ast.AST]" = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if closed(cur):
            continue
        out.append(cur)
        if isinstance(cur, ast.Lambda):
            continue
        stack.extend(child_nodes(cur))
    return out


@dataclass(frozen=True)
class _Kernel:
    node: _Function
    device: bool
    signature: str  # the text of an explicit string signature given to cuda.jit, "" when none


def _decorator_kind(dec: ast.expr, aliases: ImportAliases) -> "Optional[tuple[bool, str]]":
    """``(is_device, signature_text)`` when *dec* is ``numba.cuda.jit`` (bare or called), else ``None``."""
    call = dec if isinstance(dec, ast.Call) else None
    target = call.func if call is not None else dec
    if aliases.qualified_name(target) != _JIT:
        return None
    device = False
    signature = ""
    if call is not None:
        for kw in call.keywords:
            if kw.arg == "device" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                device = True
        for arg in call.args[:1]:
            parts = [arg] if not isinstance(arg, (ast.List, ast.Tuple)) else list(arg.elts)
            signature = " ".join(p.value for p in parts if isinstance(p, ast.Constant) and isinstance(p.value, str))
    return device, signature


def kernel_functions(tree: ast.Module, aliases: ImportAliases) -> "list[_Kernel]":
    """Every ``numba.cuda.jit`` function of the module (kernels and device helpers), nested ones included, in source order."""
    out = []
    for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                kind = _decorator_kind(dec, aliases)
                if kind is not None:
                    out.append(_Kernel(node, kind[0], kind[1]))
                    break
    return sorted(out, key=lambda k: k.node.lineno)


# ---- taint: which names depend on the thread, the block, the global thread index -------------------------------------------------------


class _Parts(NamedTuple):
    """What an expression holds, by name or written out."""

    thread: bool
    block: bool
    size: bool
    glob: bool
    unbounded: bool  # a global index that no ``min(i, n - 1)`` and no ``i % n`` keeps within bounds


class _Said(NamedTuple):
    """An expression taken apart: what it says does not change while the names in it are followed."""

    expr: ast.AST  # held, or another node could get its id
    nodes: "list[ast.AST]"
    names: "frozenset[str]"
    origins: "tuple[str, ...]"  # the qualified names in it


@dataclass
class _Taint:
    index: "set[str]"  # names that are index arithmetic, see _names_made_of
    thread: "set[str]" = field(default_factory=set)  # varies between the threads of one block (threadIdx, cuda.grid, laneid, and names derived from them)
    block: "set[str]" = field(default_factory=set)
    size: "set[str]" = field(default_factory=set)  # derived from blockDim or gridDim
    glob: "set[str]" = field(default_factory=set)  # a global thread index (cuda.grid, or the sum that _is_grid_sum knows)
    unbounded: "set[str]" = field(default_factory=set)
    said: "dict[tuple[int, bool], _Said]" = field(default_factory=dict)  # by (expression, without what is kept within bounds)
    settled: "Optional[dict[int, _Parts]]" = None  # what each expression holds, once the sets above do not grow any more


def _take_apart(expr: ast.AST, nodes: "list[ast.AST]", aliases: ImportAliases) -> _Said:
    origins = dict.fromkeys(aliases.qualified_name(n) for n in nodes if isinstance(n, (ast.Name, ast.Attribute)))
    return _Said(expr, nodes, frozenset(n.id for n in nodes if isinstance(n, ast.Name)), tuple(name for name in origins if name is not None))


def _said(expr: ast.AST, taint: _Taint, aliases: ImportAliases, unbounded: bool = False) -> _Said:
    key = id(expr), unbounded
    if key not in taint.said:
        nodes = _walk_expr(expr, lambda n: _is_bounding(n, aliases)) if unbounded else _walk_expr(expr)
        taint.said[key] = _take_apart(expr, nodes, aliases)
    return taint.said[key]


def _holds(said: _Said, sources: "tuple[str, ...]", derived: "set[str]") -> bool:
    """Whether a name in the expression is one of *derived* or comes from *sources*."""
    return not said.names.isdisjoint(derived) or any(_is(name, sources) for name in said.origins)


def _parts(expr: ast.AST, taint: _Taint, aliases: ImportAliases) -> _Parts:
    if taint.settled is not None and id(expr) in taint.settled:
        return taint.settled[id(expr)]
    said = _said(expr, taint, aliases)
    thread = _holds(said, _THREAD_SOURCES, taint.thread)
    block = _holds(said, _BLOCK_SOURCES, taint.block)
    size = _holds(said, _SIZE_SOURCES, taint.size)

    def is_global(part: _Said, derived: "set[str]") -> bool:
        return _holds(part, _GRID_SOURCES, derived) or (thread and block and size and any(_is_grid_sum(n, taint, aliases) for n in part.nodes))

    glob = is_global(said, taint.glob)
    parts = _Parts(thread, block, size, glob, glob and is_global(_said(expr, taint, aliases, unbounded=True), taint.unbounded))
    if taint.settled is not None:
        taint.settled[id(expr)] = parts  # the expression lives in taint.said
    return parts


def _is_bounding(node: ast.AST, aliases: ImportAliases) -> bool:
    """``min(i, n - 1)`` and ``i % n``."""
    if isinstance(node, ast.BinOp):
        return isinstance(node.op, ast.Mod)
    return isinstance(node, ast.Call) and aliases.qualified_name(node) in _SMALLER_OF


def _is_grid_sum(node: ast.AST, taint: _Taint, aliases: ImportAliases) -> bool:
    """Whether *node* is ``blockIdx.x * blockDim.x + threadIdx.x`` in any order, its parts written out or held in names, or counted from the other end.

    ``row * n_columns + tid`` and a stride over ``range(tid, n, blockDim.x)`` are not: the launch or the range can bound them."""
    if not (isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)) and _is_made_of(_INDEX_SOURCES, node, taint.index, aliases)):
        return False
    whole = [_parts(side, taint, aliases) for side in (node.left, node.right)]
    return any(one.thread and other.block and (one.size or other.size) for one, other in (whole, whole[::-1]))


def _target_names(target: ast.AST) -> "list[str]":
    """The names a target BINDS: a plain name, or the names inside a tuple/list/starred; ``a[i] = ...`` and ``a.x = ...`` bind nothing."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for e in target.elts for name in _target_names(e)]
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return []


def _values_given(node: ast.AST) -> "list[tuple[list[str], ast.AST]]":
    """The names that an assignment binds, with the value they get; ``i += v`` gives ``i + v``."""
    if isinstance(node, ast.AugAssign):
        return [(_target_names(node.target), ast.BinOp(node.target, node.op, node.value))]
    return [(_target_names(target), value) for target, value in assigned(node)]


def _taint_of(nodes: "list[ast.AST]", aliases: ImportAliases, index: "set[str]") -> _Taint:
    sites = [(names, value, False) for n in nodes for names, value in _values_given(n)]  # (names, value, is_loop_target)
    sites += [(_target_names(n.target), n.iter, True) for n in nodes if isinstance(n, ast.For)]
    taint = _Taint(index)
    # ``i = min(i, n - 1)`` and ``i %= n`` bound what the name held before
    bounded = {name for names, value, _loop in sites if _is_bounding(value, aliases) for name in names if name in _said(value, taint, aliases).names}
    changed = True
    while changed:
        changed = False
        for names, value, loop in sites:
            found = _parts(value, taint, aliases)
            of_a_block = ((found.thread, taint.thread), (found.block, taint.block), (found.size, taint.size))
            for flag, bag in (*of_a_block, (found.glob and not loop, taint.glob), (found.unbounded and not loop, taint.unbounded)):
                new = set(names) - bag - (bounded if bag is taint.unbounded else set())
                if flag and new:
                    bag.update(new)
                    changed = True
    taint.settled = {}
    return taint


# ---- statement walk with the control context ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Ctx:
    conds: "tuple[tuple[str, ast.AST], ...]" = ()  # (kind, expr) of the enclosing if/else/while tests and for iterators
    exits: "tuple[_Exit, ...]" = ()  # the earlier sibling ifs that some threads leave by


class _Exit(NamedTuple):
    """An arm of an ``if`` that ends the way of the threads that take it."""

    test: ast.expr
    word: str  # ``return``, ``raise``, ``continue`` or ``break``
    passes: bool  # whether the threads that pass the test go on; else those that fail it


_LEAVING = {ast.Return: "return", ast.Raise: "raise", ast.Continue: "continue", ast.Break: "break"}


def _way_out(body: "list[ast.stmt]") -> str:
    """The word by which a thread leaves the block around an ``if`` in this arm of it, or an empty text; ``break`` in a loop of the arm ends that loop alone."""
    stack: "list[tuple[ast.AST, bool]]" = [(stmt, False) for stmt in reversed(body)]
    while stack:
        n, in_loop = stack.pop()
        if type(n) in _LEAVING and not (in_loop and isinstance(n, (ast.Continue, ast.Break))):
            return _LEAVING[type(n)]
        if not isinstance(n, _SCOPES):
            in_loop = in_loop or isinstance(n, (ast.For, ast.While))
            stack.extend((child, in_loop) for child in reversed(child_nodes(n)))
    return ""


def _exits_of(stmt: ast.If) -> "list[_Exit]":
    arms = ((stmt.body, False), (stmt.orelse, True))
    return [_Exit(stmt.test, word, passes) for word, passes in ((_way_out(arm), passes) for arm, passes in arms) if word]


def _headers(stmt: ast.stmt) -> "list[ast.AST]":
    """The expressions a statement itself evaluates (a compound statement's header, not its body)."""
    if isinstance(stmt, (ast.If, ast.While)):
        return [stmt.test]
    if isinstance(stmt, ast.For):
        return [stmt.target, stmt.iter]
    if isinstance(stmt, ast.With):
        return [i for i in stmt.items]
    if isinstance(stmt, TRY_NODES) or isinstance(stmt, _SCOPES):
        return []
    return [stmt]


def _walk_stmts(stmts: "list[ast.stmt]", ctx: _Ctx, visit) -> None:  # type: ignore[no-untyped-def]
    exits = ctx.exits
    for stmt in stmts:
        here = _Ctx(ctx.conds, exits)
        visit(stmt, here)
        if isinstance(stmt, _SCOPES):
            continue
        if isinstance(stmt, ast.If):
            inner = _Ctx((*ctx.conds, ("if", stmt.test)), exits)
            _walk_stmts(stmt.body, inner, visit)
            _walk_stmts(stmt.orelse, _Ctx((*ctx.conds, ("else", stmt.test)), exits), visit)
            exits = (*exits, *_exits_of(stmt))
        elif isinstance(stmt, ast.While):
            inner = _Ctx((*ctx.conds, ("while", stmt.test)), exits)
            _walk_stmts(stmt.body, inner, visit)
            _walk_stmts(stmt.orelse, inner, visit)
        elif isinstance(stmt, ast.For):
            inner = _Ctx((*ctx.conds, ("for", stmt.iter)), exits)
            _walk_stmts(stmt.body, inner, visit)
            _walk_stmts(stmt.orelse, inner, visit)
        elif isinstance(stmt, TRY_NODES):
            for block in (stmt.body, stmt.orelse, stmt.finalbody, *[h.body for h in stmt.handlers]):
                _walk_stmts(block, here, visit)
        elif isinstance(stmt, ast.With):
            _walk_stmts(stmt.body, here, visit)


def _thread_dependent(expr: ast.AST, taint: _Taint, aliases: ImportAliases) -> bool:
    return _parts(expr, taint, aliases).thread


# ---- the rules -------------------------------------------------------------------------------------------------------------------------


def _params(fn: _Function) -> "set[str]":
    a = fn.args
    return {p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs)}


def _stores(nodes: "list[ast.AST]") -> "dict[str, int]":
    counts: "dict[str, int]" = {}
    for n in nodes:
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            counts[n.id] = counts.get(n.id, 0) + 1
        elif isinstance(n, ast.arg):
            counts[n.arg] = counts.get(n.arg, 0) + 1
    return counts


def _names_made_of(sources: "tuple[str, ...]", fn: _Function, nodes: "list[ast.AST]", aliases: ImportAliases, *, once: bool) -> "set[str]":
    """Parameters never rebound, and names that only ever get arithmetic over such names, literals and *sources*; with *once* those that get it once.

    With ``_UNIFORM_SOURCES`` and *once* these have the same value in every thread of a block (a second value may be given to some threads only), with
    ``_INDEX_SOURCES`` they are index arithmetic, never array data."""
    stores = _stores(nodes)
    params = _params(fn)
    known = {p for p in params if stores.get(p, 0) == 0}
    values: "dict[str, list[ast.AST]]" = {}
    for names, value in (pair for n in nodes for pair in _values_given(n)):
        for name in set(names) - params:
            values.setdefault(name, []).append(value)
    # a name that gets a value in another way too (a loop, ``with``) has more stores than values
    open_names = {name: found for name, found in values.items() if len(found) == stores.get(name, 0) and (len(found) == 1 or not once)}
    changed = True
    while changed:
        changed = False
        for name, found in open_names.items():
            if name not in known and all(_is_made_of(sources, value, known | {name}, aliases) for value in found):
                known.add(name)
                changed = True
    return known


def _is_extent(node: ast.AST, known: "set[str]", aliases: ImportAliases) -> bool:
    """``x.shape``, ``x.size``, ``x.ndim`` and ``len(x)`` of a *known* array."""
    if isinstance(node, ast.Call):
        array: "Optional[ast.expr]" = node.args[0] if len(node.args) == 1 and aliases.qualified_name(node) == "len" else None
    else:
        array = node.value if isinstance(node, ast.Attribute) and node.attr in {"shape", "size", "ndim"} else None
    return isinstance(array, ast.Name) and array.id in known


def _is_made_of(sources: "tuple[str, ...]", expr: ast.AST, known: "set[str]", aliases: ImportAliases) -> bool:
    """Whether *expr* is arithmetic over literals, *known* names, *sources* (``cuda.blockIdx.x``, ``cuda.grid(1)``) and the extents of *known* arrays."""

    def all_of(*parts: ast.AST) -> bool:
        return all(_is_made_of(sources, part, known, aliases) for part in parts)

    if isinstance(expr, ast.Name):
        return expr.id in known
    if isinstance(expr, ast.Call) and len(expr.args) == 1 and not expr.keywords and aliases.qualified_name(expr) in _CASTS:
        return all_of(expr.args[0])
    if isinstance(expr, (ast.Attribute, ast.Call)):
        return _is(aliases.qualified_name(expr), sources) or _is_extent(expr, known, aliases)
    if isinstance(expr, ast.Subscript):  # ``cuda.grid(2)[0]``, ``x.shape[1]``
        whole = expr.value
        return isinstance(whole, (ast.Attribute, ast.Call)) and all_of(whole, expr.slice)
    if isinstance(expr, ast.BinOp):
        return all_of(expr.left, expr.right)
    if isinstance(expr, ast.UnaryOp):
        return all_of(expr.operand)
    return isinstance(expr, ast.Constant) or (isinstance(expr, ast.Tuple) and all_of(*expr.elts))


def _index_elements(sub: ast.Subscript) -> "list[ast.AST]":
    s = sub.slice
    return list(s.elts) if isinstance(s, ast.Tuple) else [s]


@dataclass
class _KernelInfo:
    k: _Kernel
    aliases: ImportAliases
    rel: str
    taint: _Taint
    params: "set[str]"
    shared: "set[str]"
    uniform: "set[str]"  # names with the same value in every thread of a block, see _names_made_of

    @property
    def fn(self) -> _Function:
        return self.k.node

    def divergent(self, expr: ast.AST) -> bool:
        return _thread_dependent(expr, self.taint, self.aliases)

    def is_global(self, expr: ast.AST) -> bool:
        """Whether *expr* holds a global thread index, by name or written out."""
        return _parts(expr, self.taint, self.aliases).glob

    def is_unbounded(self, expr: ast.AST) -> bool:
        """Whether *expr* holds a global thread index that nothing in it bounds."""
        return _parts(expr, self.taint, self.aliases).unbounded

    def same_in_block(self, expr: ast.AST) -> bool:
        return _is_made_of(_UNIFORM_SOURCES, expr, self.uniform, self.aliases)

    def picks_threads(self, test: ast.AST, *, left_over: bool = False) -> bool:
        """Whether *test* can come down to one thread of a block: ``tid == 0`` does, ``i < n`` and ``tid != 0`` do not. *left_over*: those that fail it."""
        return self.divergent(test) and not self._lets_many_through(test, left_over)

    def _lets_many_through(self, test: ast.AST, left_over: bool) -> bool:
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self._lets_many_through(test.operand, not left_over)
        if isinstance(test, ast.BoolOp):
            parts = [self._lets_many_through(part, left_over) for part in test.values if self.divergent(part)]
            return all(parts) if isinstance(test.op, ast.And) is not left_over else any(parts)
        if not isinstance(test, ast.Compare):
            return False
        sides = [test.left, *test.comparators]
        bounds = [side for side in sides if not self.divergent(side)]
        if not all(_is_made_of(_INDEX_SOURCES, side, self.taint.index, self.aliases) for side in sides) or not all(map(self.same_in_block, bounds)):
            return False
        if all(isinstance(op, _ORDERINGS) for op in test.ops):
            return any(not isinstance(bound, ast.Constant) for bound in bounds) and not self._is_upper_end(test, left_over)
        return len(bounds) == len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq if left_over else ast.NotEq)

    def _is_upper_end(self, test: ast.Compare, left_over: bool) -> bool:
        """The threads from a bound of the block's size upwards: ``tid >= cuda.blockDim.x - 1`` is the last one alone; also those that fail the opposite."""
        if len(test.ops) != 1:
            return False
        thread_is_left = self.divergent(test.left)
        bound = test.comparators[0] if thread_is_left else test.left
        above = isinstance(test.ops[0], (ast.Gt, ast.GtE)) is thread_is_left
        return above is not left_over and _parts(bound, self.taint, self.aliases).size


def _sync_findings(info: _KernelInfo, walked: "list[ast.AST]", ctx: _Ctx) -> "list[Finding]":
    cond_bad = [c for _kind, c in ctx.conds if info.divergent(c)]
    exit_bad = [one for one in ctx.exits if info.divergent(one.test)]
    if not (cond_bad or exit_bad):
        return []
    why = "a thread-dependent branch or loop" if cond_bad else f"an early `{exit_bad[0].word}`"
    shown = _short(cond_bad[0] if cond_bad else exit_bad[0].test)
    return [
        Finding(
            info.rel,
            n.lineno,
            RULE_DIVERGENT_SYNC,
            f"`{info.fn.name}`: this barrier sits under {why} (`{shown}`), so not every thread of the block reaches it: a hang or an early release; "
            "hoist the barrier out of the divergent region (guard the work, not the barrier)",
        )
        for n in walked
        if isinstance(n, ast.Call) and info.aliases.qualified_name(n) in _SYNCS
    ]


def _unguarded_findings(info: _KernelInfo, stmt: ast.stmt, walked: "list[ast.AST]", ctx: _Ctx) -> "list[Finding]":
    if info.k.device:
        return []
    guarded = (
        any(info.is_global(c) for _kind, c in ctx.conds)
        or any(info.is_global(one.test) for one in ctx.exits)
        or any(isinstance(n, (ast.BoolOp, ast.IfExp)) and info.is_global(n) for n in walked)
        or isinstance(stmt, ast.Assert)
    )
    if guarded:
        return []
    out: "list[Finding]" = []
    seen: "set[str]" = set()
    for n in walked:
        if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id in info.params and n.value.id not in seen:
            if any(info.is_unbounded(e) for e in _index_elements(n)):
                seen.add(n.value.id)
                out.append(
                    Finding(
                        info.rel,
                        n.lineno,
                        RULE_UNGUARDED,
                        f"`{info.fn.name}`: parameter `{n.value.id}` is indexed with the global thread index (`{_short(n.slice)}`) and no bound check guards it: the grid is rounded up to "
                        "whole blocks, so the tail threads index past the end; add `if i >= n: return` (or mark an exact launch `# numba-cuda-ok: <reason>`)",
                    )
                )
    return out


def _rmw_findings(info: _KernelInfo, stmt: ast.stmt, ctx: _Ctx) -> "list[Finding]":
    if info.k.device or not isinstance(stmt, (ast.AugAssign, ast.Assign)):
        return []
    if any(info.picks_threads(c, left_over=kind == "else") for kind, c in ctx.conds if kind != "for"):
        return []
    if any(info.picks_threads(one.test, left_over=not one.passes) for one in ctx.exits):
        return []
    targets = [stmt.target] if isinstance(stmt, ast.AugAssign) else list(stmt.targets)
    out: "list[Finding]" = []
    for t in targets:
        if not (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and (t.value.id in info.params or t.value.id in info.shared)):
            continue
        if isinstance(stmt, ast.Assign) and unparse_stable(t) not in {unparse_stable(m) for m in _walk_expr(stmt.value) if isinstance(m, ast.Subscript)}:
            continue
        if not all(map(info.same_in_block, _index_elements(t))):
            continue
        out.append(
            Finding(
                info.rel,
                stmt.lineno,
                RULE_RMW,
                f"`{info.fn.name}`: `{unparse_stable(t)}` is read and written with an index every thread of the block shares, so concurrent updates are lost; "
                "use `cuda.atomic.add`, reduce into a per-thread cell first, or restrict the update to one thread (`if tid == 0:`)",
            )
        )
    return out


def _kernel_findings(k: _Kernel, aliases: ImportAliases, rel: str) -> "list[Finding]":
    fn = k.node
    nodes = body_nodes(fn)
    arrays = [(name, value) for n in nodes for name, value in assigned_names(n) if isinstance(value, ast.Call)]
    shared = {name for name, call in arrays if aliases.qualified_name(call) == "numba.cuda.shared.array"}
    uniform = _names_made_of(_UNIFORM_SOURCES, fn, nodes, aliases, once=True)
    index = _names_made_of(_INDEX_SOURCES, fn, nodes, aliases, once=False)
    info = _KernelInfo(k, aliases, rel, _taint_of(nodes, aliases, index), _params(fn), shared, uniform)
    out: "list[Finding]" = []

    def visit(stmt: ast.stmt, ctx: _Ctx) -> None:
        exprs = _headers(stmt)
        if not exprs:
            return
        walked = [m for e in exprs for m in _walk_expr(e)]
        out.extend(_sync_findings(info, walked, ctx))
        out.extend(_unguarded_findings(info, stmt, walked, ctx))
        out.extend(_rmw_findings(info, stmt, ctx))

    _walk_stmts(fn.body, _Ctx(), visit)
    out.extend(_float_findings(k, aliases, rel, nodes))
    return out


def _short(node: ast.AST) -> str:
    text = unparse_stable(node)
    return text if len(text) <= 60 else text[:57] + "..."


def _float_findings(k: _Kernel, aliases: ImportAliases, rel: str, nodes: "list[ast.AST]") -> "list[Finding]":
    f32 = False
    f64: "list[ast.AST]" = []
    reached: "set[int]" = set()

    def is_known(node: ast.AST) -> bool:  # what lies below a node of the body is in the body too
        known = id(node) in reached
        reached.add(id(node))
        return known

    for n in (m for root in nodes for m in _walk_expr(root, is_known)):
        if isinstance(n, (ast.Name, ast.Attribute)):
            q = aliases.qualified_name(n)
            if q in _F32:
                f32 = True
            elif q in _F64:
                f64.append(n)
    sig = k.signature
    if "float32" in sig and "float64" not in sig:
        f32 = True
    if not (f32 and f64):
        return []
    seen: "set[int]" = set()
    out = []
    for n in f64:
        line = getattr(n, "lineno", k.node.lineno)
        if line in seen:
            continue
        seen.add(line)
        out.append(
            Finding(
                rel,
                line,
                RULE_FLOAT,
                f"`{k.node.name}` is a float32 kernel (it spells float32) but spells float64 here (`{_short(n)}`): FP64 runs at 1/32 to 1/64 of FP32 on a consumer card; "
                "use the kernel's float type, or mark the line `# numba-cuda-ok: <reason>` if the double is meant",
            )
        )
    return out


def _file_findings(parsed: ParsedFile) -> "list[Finding]":
    aliases, lines = ImportAliases.from_tree(parsed.tree), parsed.lines
    out: "list[Finding]" = []
    for k in kernel_functions(parsed.tree, aliases):
        if not has_marker(lines, MARKER, *own_lines(k.node)):
            out.extend(f for f in _kernel_findings(k, aliases, parsed.rel) if not has_marker(lines, MARKER, f.line))
    return out


def find_numba_cuda_kernels(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every violation of the four numba.cuda kernel rules under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read
    the code must not pass it.
    """
    out, scan = collected_over(root, _file_findings, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    return sorted(out, key=lambda f: (f.path, f.line, f.rule))


def assert_numba_cuda_kernels(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any numba.cuda kernel rule violation, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_numba_cuda_kernels(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = "fix the kernel as each message says, or mark the line (or the kernel header) `# numba-cuda-ok: <reason>` when the launch or the double is deliberate"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="numba_cuda_kernels", refresh_command="PY_CI_SHARED_REFRESH=numba_cuda_kernels")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} numba.cuda kernel problem(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
