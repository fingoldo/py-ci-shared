"""Shared check: a wall-clock measurement taken around GPU work must synchronize the device
before the timer stops.

A CUDA launch is asynchronous: it returns to Python as soon as the work is *queued*, not when it
completes. A ``t0 = perf_counter(); kernel(...); elapsed = perf_counter() - t0`` sequence therefore
measures launch overhead, not compute. The measured under-count is not a rounding error -- on a
cupy 4000x4000 float32 matmul it was 0.0366 ms unsynchronized vs 69.42 ms synchronized, a 1894x
gap. When such a number is then persisted (a kernel-tuning cache, a chosen-backend record) the
wrong backend is locked in across sessions and across projects, long after the run that measured
it is gone.

Two shapes are flagged, both requiring the absence of a device synchronization AFTER the last timed work
inside the timed region (a synchronize before the kernel waits for nothing being measured):

1. A *direct* GPU call in the timed region -- a callee whose dotted name is rooted at ``cuda``,
   ``cupy``, ``cp``, ``torch.cuda``, ``numba.cuda``, ``cudf``, ``cuml``, a numba-cuda kernel
   launch (``kern[blocks, threads](...)``: a subscript whose index is a ``blocks, threads`` tuple), or a launch through a KERNEL OBJECT (audit 53-T2): a call whose shape is
   ``f((grid...), (block...), (args...))`` (the cupy ``RawKernel`` launch, whatever ``f`` is called), a call of
   a name bound to ``cupy.RawKernel`` / ``ElementwiseKernel`` / ``ReductionKernel`` / ``<module>.get_function(...)``
   anywhere in the file, and ``module.get_function("k")(...)`` called inline. A package that a project module hands on
   (``from ._facade import cupy``) counts, and so does ``cp`` that is cupy or, where cupy is missing, numpy.

2. An *injected* callable in the timed region -- ``fn(*args)`` where ``fn`` is a parameter of an
   enclosing function -- inside a module that is demonstrably GPU-aware. This is the benchmark-
   harness shape: the harness cannot see what it times, so a rule keyed on the callee name never
   fires, yet a GPU-timing harness that never synchronizes mis-measures every GPU backend handed
   to it. Shape 1 alone misses exactly the case with the largest blast radius.

A synchronization ends the region when it is a device barrier: a bare ``..._synchronize...`` function, a method named
exactly ``synchronize``/``sync``, or a method whose name or receiver carries a device word (``gpu``, ``cuda``,
``device``, ``stream``, ``event``...). ``log.synchronize_with_remote()`` is not one (audit 53-T3). A copy to the host waits as well:
``cp.asnumpy(z)``, ``.item()``, ``.cpu()``, and ``z.get()`` or ``float(z)`` of a value that the file computes on the device.

``# gpu-timing-async-intentional: <reason>`` in the timed region, or alone above it, accepts a measurement of the launch latency;
without a reason it does not (audit 53-T9).

Entry points mirror this package's other checks: ``find_unsynchronized_gpu_timings`` returns
findings, ``assert_no_unsynchronized_gpu_timings`` fails a pytest run on any that is not allowed.
"""

from __future__ import annotations
from ._core.node_index import nodes_of, parent_of
from ._core.scan import unparsed_listing

import ast
import re
from collections.abc import Iterable, Iterator, Callable
from pathlib import Path
from typing import NamedTuple, Optional, Any

from ._core import ImportAliases, ScanResult
from ._core.markers import has_marker
from ._core.node_index import walk as _fast_walk
from ._core.scopes import function_param_names as _param_names
from ._core.source import spelled_out, text_lines
from ._core.shared_helpers import ASSIGNMENTS, assigned
from ._cuda_units import is_launch
from ._core.vocabulary import CUPY_NAMES
from ._core.perfile import FileCheck, checked_per_file, listed_check, run_check
from ._core import ParsedFile

__all__ = ["GpuTimingFinding", "SUPPRESSION_MARKER", "assert_no_unsynchronized_gpu_timings", "find_unsynchronized_gpu_timings"]

# Suppression marker for a DELIBERATE launch-latency (async) measurement, placed as a comment
# anywhere in the timed region. Such a measurement is legitimate but must say so: an unlabelled
# unsynchronized timer is indistinguishable from the bug.
SUPPRESSION_MARKER = "gpu-timing-async-intentional"

# Constructors whose value is a kernel object: calling the bound name runs device code.
_KERNEL_CONSTRUCTORS = frozenset({"RawKernel", "ElementwiseKernel", "ReductionKernel", "get_function"})

# Callee roots that are unambiguously device work when called.
_GPU_ROOTS = frozenset({"cuda", "cupy", "cp", "cudf", "cuml"})
_GPU_DOTTED_PREFIXES = ("torch.cuda.", "numba.cuda.")
_ARRAY_MODULES = CUPY_NAMES

# Timer readers whose result is a wall-clock instant.
_TIMER_ATTRS = frozenset({"perf_counter", "perf_counter_ns", "time", "time_ns", "monotonic", "monotonic_ns", "process_time", "default_timer"})
_TIMER_NAMES = frozenset({"timer", "perf_counter", "monotonic", "clock", "_timer", "default_timer"})
#: Fully qualified timers, matched through the module's imports (``from time import perf_counter as pc``).
_TIMER_QUALIFIED = frozenset(
    {
        "time.perf_counter",
        "time.perf_counter_ns",
        "time.time",
        "time.time_ns",
        "time.monotonic",
        "time.monotonic_ns",
        "time.process_time",
        "timeit.default_timer",
    }
)

# Text-level prefilter: a call to any timer name above, or an import from time/timeit (which is how an aliased timer
# arrives). A file it does not match cannot contain a timed region, so it is not scanned; a match only means "look".
_TIMER_CALL_TEXT_RE = re.compile(
    r"\b(?:" + "|".join(sorted(_TIMER_ATTRS | _TIMER_NAMES, key=len, reverse=True)) + r")\s*\(|\bfrom\s+(?:time|timeit)\s+import\b|\bimport\s+(?:time|timeit)\b"
)

#: The words that every match of it holds one of.
_TIMER_WORDS = _TIMER_ATTRS | _TIMER_NAMES | {"timeit"}

# The words that make a name a device synchronization. A project's own wrapper (``_gpu_sync``,
# ``synchronize_gpu_if_available``, ``ev.synchronize``) is the normal way this is spelled, and an unrecognized sync name
# would produce a false POSITIVE on correct code, so any ``synchroniz*``/``synchronis*`` word counts. A bare ``sync``
# word counts only alone or next to a device word: ``_sync_to_disk`` is a file flush, not a device barrier.
_SYNC_WORD_RE = re.compile(r"(?i)synchroni[sz]")
_DEVICE_WORDS = frozenset({"gpu", "gpus", "cuda", "device", "devices", "stream", "streams", "torch", "cp", "cupy", "all", "event", "ev"})

# Evidence that a module deals with GPUs at all, gating shape 2. Matched as whole words against the
# file's source text, so an unrelated module that merely spells "group" is not GPU-aware.
_GPU_AWARE_WORDS = frozenset({"cupy", "gputil", "pynvml", "nvidia_smi", "cuda", "gpu"})


class GpuTimingFinding(NamedTuple):
    """One timed region that measures GPU work without synchronizing the device first."""

    path: Path
    lineno: int
    function: str
    shape: str  # "direct-gpu-call" or "injected-callable-in-gpu-module"
    detail: str

    @property
    def key(self) -> str:
        """Stable ``<file>::<function>`` identity for allowlisting, independent of line drift."""
        return f"{self.path.as_posix()}::{self.function}"


class _Bound(NamedTuple):
    """The names of a file that hold kernel objects, and those that hold arrays on the device."""

    kernels: frozenset[str] = frozenset()
    arrays: frozenset[str] = frozenset()


_NOTHING = _Bound()


def _dotted_name(node: ast.AST) -> Optional[str]:
    """``"cp.cuda.Stream"`` for an attribute/name chain, else None."""
    parts: list[str] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name):
        return None
    parts.append(cur.id)
    return ".".join(reversed(parts))


def _is_timer_read(node: ast.AST, aliases: ImportAliases) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if aliases.qualified_name(func) in _TIMER_QUALIFIED:
        return True
    if isinstance(func, ast.Attribute):
        return func.attr in _TIMER_ATTRS
    if isinstance(func, ast.Name):
        return func.id in _TIMER_NAMES
    return False


def _contains_timer_read(node: ast.AST, aliases: ImportAliases) -> bool:
    return any(_is_timer_read(sub, aliases) for sub in _fast_walk(node))


def _call_makes_kernel(node: ast.AST, aliases: ImportAliases) -> bool:
    return isinstance(node, ast.Call) and aliases.is_called(node, _KERNEL_CONSTRUCTORS)


def _kernel_object_names(tree: ast.AST, aliases: ImportAliases) -> frozenset:
    """Names (and attribute names) bound anywhere in the module to a kernel object: ``K = cp.RawKernel(...)``, ``f = mod.get_function("k")``,
    ``self._k = cp.ElementwiseKernel(...)``."""
    kernels = [target for node in nodes_of(tree, *ASSIGNMENTS) if isinstance(node, ASSIGNMENTS) for target, value in assigned(node) if _call_makes_kernel(value, aliases)]
    return frozenset(name for name in (getattr(target, "attr", getattr(target, "id", None)) for target in kernels) if name)


def _gpu_call_name(node: ast.Call, aliases: ImportAliases, bound: _Bound = _NOTHING) -> Optional[str]:
    """The callee's name, as this file spells it, when the call is device work, else None."""
    if isinstance(node.func, ast.Subscript):
        # numba-cuda kernel launch: kern[blocks, threads](...). A subscript call whose index is not a launch configuration (``d[key](x)``,
        # a dict of callables) is not one.
        inner = _dotted_name(node.func.value)
        index = node.func.slice
        if isinstance(index, ast.Tuple) and len(index.elts) >= 2:
            return f"{inner}[...]" if inner else "<kernel>[...]"
        return None
    if _call_makes_kernel(node.func, aliases):
        return "<kernel object>"  # module.get_function("k")(...) called inline
    if is_launch(node):
        return f"{_dotted_name(node.func) or '<kernel>'}(grid, block, args)"
    name = _dotted_name(node.func)
    if not name:
        return None
    if name.split(".")[-1] in bound.kernels:
        return name
    # `from cupy import matmul` is device work under any name, and so is `cp.matmul` of a file that imports numpy as `cp` where cupy is missing
    return name if any(_is_device_function(target, name) for target in aliases.qualified_names(node.func)) else None


def _is_device_function(target: str, spelled: str) -> bool:
    """Whether *target*, spelled *spelled* in the file, belongs to a GPU package, also to one that a project module hands on (``from ._facade import cupy``)."""
    root, dot, _ = target.partition(".")
    if (dot and root in _GPU_ROOTS) or target.startswith(_GPU_DOTTED_PREFIXES):
        return True
    handed_on = "." in spelled and spelled.split(".")[0] in _GPU_ROOTS and target.endswith(f".{spelled}")
    return handed_on or not _ARRAY_MODULES.isdisjoint(target.split(".")[:-1])


def _is_on_device(node: ast.expr, aliases: ImportAliases, bound: _Bound) -> bool:
    """Whether *node* is computed on the device: ``cp.matmul(x, y).sum()``, ``z[0]`` below ``z = cp.zeros(3)``."""
    todo: list[ast.expr] = [node]
    while todo:
        part = todo.pop()
        if isinstance(part, ast.Call):
            if _is_sync_call(part, aliases, bound):
                continue
            if _gpu_call_name(part, aliases, bound):
                return True
            todo.extend([part.func.value] if isinstance(part.func, ast.Attribute) else [])
        elif isinstance(part, (ast.Attribute, ast.Subscript)):
            todo.append(part.value)
        elif isinstance(part, ast.BinOp):
            todo.extend([part.left, part.right])
        elif isinstance(part, ast.Name) and part.id in bound.arrays:
            return True
    return False


def _bound_names(tree: ast.AST, aliases: ImportAliases) -> _Bound:
    pairs = [pair for node in nodes_of(tree, *ASSIGNMENTS) if isinstance(node, ASSIGNMENTS) for pair in assigned(node)]
    stored = [(target.id, value) for target, value in pairs if isinstance(target, ast.Name) and value is not None]
    bound = _Bound(_kernel_object_names(tree, aliases))
    while True:  # `total = z.sum()` below `z = cp.matmul(x, y)`
        arrays = bound.arrays | {name for name, value in stored if name not in bound.arrays and _is_on_device(value, aliases, bound)}
        if arrays == bound.arrays:
            return bound
        bound = _Bound(bound.kernels, arrays)


_WORD_RE = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")


def _is_sync_method(func: ast.Attribute) -> bool:
    """A method call that is a device barrier: named exactly like one, or with a device word in its name or receiver. ``log.synchronize_with_remote()`` is not."""
    attr = func.attr
    if not _is_sync_name(attr):
        return False
    words = [w.lower() for w in _WORD_RE.findall(attr)]
    rest = [w for w in words if not (_SYNC_WORD_RE.match(w) or w == "sync")]
    if not rest or _DEVICE_WORDS.intersection(rest):
        return True
    receiver = _dotted_name(func.value) or ""
    return bool(_DEVICE_WORDS.intersection(w.lower() for w in _WORD_RE.findall(receiver)))


def _is_sync_name(name: str) -> bool:
    if _SYNC_WORD_RE.search(name):
        return True
    words = [w for w in re.split(r"[^a-z0-9]+", name.lower()) if w]
    return "sync" in words and (len(words) == 1 or bool(_DEVICE_WORDS.intersection(words)))


# A device-to-host copy blocks until the device has finished the work it reads, so it ends a timed region the way a
# synchronize does (``cp.asnumpy(d_R)`` after the matmul).
_BLOCKING_COPIES = frozenset({"asnumpy"})
# Tensor methods that copy to the host and so wait for the device whatever the receiver is called: `m(x.cuda()).cpu()`.
_IMPLICIT_SYNC_METHODS = frozenset({"cpu", "item", "numpy", "tolist"})
_GET_OPTIONS = frozenset({"stream", "order", "out", "blocking"})
_NUMBERS = frozenset({"float", "int", "bool"})


def _reads_an_array_back(node: ast.Call, aliases: ImportAliases, bound: _Bound) -> bool:
    """``cp.matmul(x, y).get()`` and ``float(z.sum())``: cupy copies to the host, after the device has finished. ``jobs.get()`` and ``d.get(key)`` do not."""
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "get" and not node.args:
        options = {keyword.arg: getattr(keyword.value, "value", None) for keyword in node.keywords}
        return options.keys() <= _GET_OPTIONS and options.get("blocking") is not False and _is_on_device(func.value, aliases, bound)
    return isinstance(func, ast.Name) and func.id in _NUMBERS and len(node.args) == 1 and _is_on_device(node.args[0], aliases, bound)


def _is_sync_call(node: ast.Call, aliases: ImportAliases, bound: _Bound = _NOTHING) -> bool:
    """Judged on the called name itself, so a call earlier in the chain does not hide it
    (``torch.cuda.current_stream().synchronize()``)."""
    func = node.func
    if aliases.is_called(node, _BLOCKING_COPIES) and _gpu_call_name(node, aliases):
        return True
    if _reads_an_array_back(node, aliases, bound):
        return True
    if isinstance(func, ast.Attribute):
        if func.attr in _IMPLICIT_SYNC_METHODS:
            return True
        return _is_sync_method(func)
    return isinstance(func, ast.Name) and any(map(_is_sync_name, aliases.called_names(func)))


def _timed_regions(body: list[ast.stmt], aliases: ImportAliases) -> list[tuple[int, list[ast.stmt]]]:
    """``(start_lineno, statements)`` for every ``t0 = <timer>()`` ... ``<timer>()`` window in ``body``.

    The window closes at the first later statement that reads the timer again -- that read is the
    stop, and the statement carrying it is included, because the stop and the last timed work often
    share a line (``local.append(timer() - t0)``).
    """
    regions: list[tuple[int, list[ast.stmt]]] = []
    for i, stmt in enumerate(body):
        if not isinstance(stmt, ASSIGNMENTS):
            continue
        if not any(_is_timer_read(value, aliases) for _, value in assigned(stmt)):
            continue
        end = len(body)
        for j in range(i + 1, len(body)):
            if _contains_timer_read(body[j], aliases):
                end = j + 1
                break
        regions.append((stmt.lineno, body[i + 1 : end]))
    return regions


def _region_is_suppressed(region: list[ast.stmt], start_lineno: int, source_lines: list[str]) -> bool:
    end = max((getattr(s, "end_lineno", None) or s.lineno) for s in region) if region else start_lineno
    return has_marker(source_lines, SUPPRESSION_MARKER, start_lineno, end)


def _scopes_with_a_timer(tree: ast.Module, aliases: ImportAliases) -> "list[tuple[ast.AST, set[str]]]":
    """The module or function around each ``t0 = <timer>()``, with the parameters of the functions it sits in.

    The parameters of the enclosing functions matter because a nested helper (``def _run(...)`` inside ``def time_backend(fn, ...)``) calls the OUTER
    function's parameters, and it is those that make the timed call injected/opaque.
    """
    scopes: "dict[int, tuple[ast.AST, set[str]]]" = {}
    for node in nodes_of(tree, *ASSIGNMENTS):
        if not isinstance(node, ASSIGNMENTS) or not any(_is_timer_read(value, aliases) for _, value in assigned(node)):
            continue
        around: list[ast.AST] = []
        above = parent_of(tree, node)
        while above is not None:
            if isinstance(above, (ast.FunctionDef, ast.AsyncFunctionDef)):
                around.append(above)
            above = parent_of(tree, above)
        scope = around[0] if around else tree
        if id(scope) not in scopes:
            scopes[id(scope)] = (scope, {name for function in around for name in _param_names(function)})
    return list(scopes.values())


def _position(node: ast.AST) -> tuple[int, int]:
    return getattr(node, "lineno", 0), getattr(node, "col_offset", 0)


def _end(node: ast.AST) -> tuple[int, int]:
    """Where a call finishes: ``cp.cuda.Device().synchronize()`` ends after the ``cp.cuda.Device()`` it contains."""
    line = getattr(node, "end_lineno", None) or getattr(node, "lineno", None) or 0
    col = getattr(node, "end_col_offset", None) or 0
    return int(line), int(col)


def _scan_one_function(
    func: ast.AST,
    visible_params: set[str],
    gpu_aware: bool,
    source_lines: list[str],
    path: Path,
    aliases: ImportAliases,
    bound: _Bound = _NOTHING,
) -> Iterator[GpuTimingFinding]:
    if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
        return
    name = func.name if not isinstance(func, ast.Module) else "<module>"
    # Only this function's OWN statement blocks: a nested def is scanned separately, with its own
    # (wider) parameter scope, so scanning it here too would double-report.
    for block in _own_stmt_blocks(func):
        for start_lineno, region in _timed_regions(block, aliases):
            calls = sorted((c for stmt in region for c in nodes_of(stmt, ast.Call)), key=_position)
            if _region_is_suppressed(region, start_lineno, source_lines):
                continue
            gpu_calls = [c for c in calls if _gpu_call_name(c, aliases, bound) and not _is_sync_call(c, aliases, bound)]
            # The injected timer itself is excluded: an injectable ``timer`` parameter is how the
            # clock is read, not the work being clocked, so counting it would flag every
            # timer-overridable measurement in the file.
            injected = [
                c
                for c in calls
                if isinstance(c.func, ast.Name) and c.func.id in visible_params and not _is_timer_read(c, aliases) and not _is_sync_call(c, aliases, bound)
            ]
            work = gpu_calls or (injected if gpu_aware else [])
            if not work:
                continue
            # A synchronize only counts when it runs AFTER the last timed work: one before the kernel waits for
            # nothing that is being measured.
            last_work = max(_end(c) for c in work)
            if any(_is_sync_call(c, aliases, bound) and _end(c) > last_work for c in calls):
                continue
            if gpu_calls:
                called = _gpu_call_name(gpu_calls[0], aliases, bound)
                yield GpuTimingFinding(path, start_lineno, name, "direct-gpu-call", f"times {called}() with no device synchronize before the timer stop")
                continue
            first = injected[0].func
            first_name = first.id if isinstance(first, ast.Name) else "<callable>"
            yield GpuTimingFinding(
                path,
                start_lineno,
                name,
                "injected-callable-in-gpu-module",
                f"times caller-supplied {first_name}() in a GPU-aware module with no device synchronize before the timer stop",
            )


def _own_stmt_blocks(func: ast.AST) -> Iterator[list[ast.stmt]]:
    """Every statement list under ``func`` (so a timed region nested in a ``for``/``with``/``try`` is seen as its own
    block), stopping at any nested function or class."""
    stack: list[ast.AST] = [func]
    seen_root = False
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and seen_root:
            continue
        seen_root = True
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if isinstance(block, list) and block and all(isinstance(s, ast.stmt) for s in block):
                yield block
        # Statement blocks only hang off statements (and except handlers / match cases), so the walk never needs to
        # descend into expressions -- which is where almost all of a module's nodes are.
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            stack.extend(child for child in getattr(node, field, None) or () if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))


def _timing_check(
    files: "Iterable[str | Path] | str | Path", root: Optional[Path], finish: "Callable[[list[GpuTimingFinding], ScanResult], Any]", min_files: int = 1
) -> FileCheck:
    """The check of *files* whose *finish* gets the findings, deduplicated and sorted, with the scan."""

    def of_file(parsed: ParsedFile) -> "list[GpuTimingFinding]":
        if _TIMER_WORDS.isdisjoint(parsed.words):
            return []
        source, text = parsed.source, spelled_out(parsed.source)
        if not _TIMER_CALL_TEXT_RE.search(text):
            return []
        rel = Path(parsed.rel) if root is not None else parsed.path
        aliases = ImportAliases.from_tree(parsed.tree)
        scopes = _scopes_with_a_timer(parsed.tree, aliases)
        if not scopes:
            return []
        bound, gpu_aware, lines = _bound_names(parsed.tree, aliases), not _GPU_AWARE_WORDS.isdisjoint(word.lower() for word in parsed.words), text_lines(source)
        return [found for scope, params in scopes for found in _scan_one_function(scope, params, gpu_aware, lines, rel, aliases, bound)]

    def done(found: "list[GpuTimingFinding]", scan: ScanResult) -> Any:
        return finish(sorted(set(found), key=lambda f: (f.path.as_posix(), f.lineno)), scan)

    return listed_check([Path(p) for p in ([files] if isinstance(files, (str, Path)) else files)], of_file, done, rel_root=root, min_files=min_files)


def _find_check(files: Iterable[Path], root: Optional[Path] = None) -> FileCheck:
    return _timing_check(files, root, lambda found, _scan: found)


@checked_per_file(_find_check)
def find_unsynchronized_gpu_timings(files: Iterable[Path], root: Optional[Path] = None) -> list[GpuTimingFinding]:
    """Every timed region across ``files`` that measures GPU work without synchronizing first.

    ``root``, when given, makes each finding's path relative to it so allowlist keys stay stable
    across checkouts. Files that cannot be parsed are not in this list; :func:`assert_no_unsynchronized_gpu_timings`
    fails on them.
    """
    return run_check(_find_check(files, root))


def _assert_check(
    files: Iterable[Path], root: Optional[Path] = None, allowlist: frozenset = frozenset(), *, min_files: int = 1, allow_unparsed: bool = False
) -> FileCheck:
    import pytest

    def report(found: "list[GpuTimingFinding]", scan: ScanResult) -> None:
        problems: list[str] = []
        try:
            scan.check_floor()
        except AssertionError as exc:
            problems.append(str(exc))
        if scan.unparsed and not allow_unparsed:
            problems.append(unparsed_listing(scan.unparsed, newline="\n  "))
        findings = [f for f in found if f.key not in allowlist]
        if findings:
            lines = [f"  {f.path.as_posix()}:{f.lineno} in {f.function}() [{f.shape}] -- {f.detail}" for f in findings]
            problems.append(
                f"{len(findings)} GPU timing measurement(s) taken without a device synchronize -- the timer stops at kernel LAUNCH, not "
                f"completion, so the number is a phantom (measured up to ~1900x under-count) and poisons anything that persists it; "
                f"a measurement of the launch latency says so with `# {SUPPRESSION_MARKER}: <reason>`:\n" + "\n".join(lines)
            )
        if problems:
            pytest.fail("\n".join(problems))

    return _timing_check(files, root, report, min_files)


@checked_per_file(_assert_check)
def assert_no_unsynchronized_gpu_timings(
    files: Iterable[Path], root: Optional[Path] = None, allowlist: frozenset = frozenset(), *, min_files: int = 1, allow_unparsed: bool = False
) -> None:
    """Fail the calling pytest run on any unsynchronized GPU timing outside ``allowlist``, on any file that could not be
    parsed, and when fewer than *min_files* files parsed.

    ``allowlist`` holds ``"<relative/path.py>::<function>"`` keys (see ``GpuTimingFinding.key``);
    prefer the in-source ``gpu-timing-async-intentional`` marker, which keeps the justification next
    to the measurement it excuses instead of in a distant list.
    """
    run_check(_assert_check(files, root, allowlist, min_files=min_files, allow_unparsed=allow_unparsed))
