"""Tests for py_ci_shared.numba_cuda_kernels."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.numba_cuda_kernels import (
    RULE_DIVERGENT_SYNC,
    RULE_FLOAT,
    RULE_RMW,
    RULE_UNGUARDED,
    assert_numba_cuda_kernels,
    find_numba_cuda_kernels,
)

HEAD = "import numpy as np\nfrom numba import cuda\n\n\n"


def _rules(tmp_path: Path, src: str, head: str = HEAD):
    (tmp_path / "m.py").write_text(head + src, encoding="utf-8")
    return [(f.rule, f.line - head.count("\n")) for f in find_numba_cuda_kernels(tmp_path, use_git=False)]


def _only(tmp_path, src, rule, **kw):
    return [r for r in _rules(tmp_path, src, **kw) if r[0] == rule]


def test_unguarded_index_is_reported_and_each_guard_form_is_not(tmp_path):
    bad = _only(tmp_path, "@cuda.jit\ndef k(x, out):\n    i = cuda.grid(1)\n    out[i] = x[i]\n", RULE_UNGUARDED)
    assert len(bad) == 2  # one finding per parameter per statement: out and x
    for body in (
        "    if i >= n:\n        return\n    out[i] = x[i]\n",
        "    if i < n:\n        out[i] = x[i]\n",
        "    for j in range(i, n, 32):\n        out[j] = x[j]\n",
        "    v = x[i] if i < n else 0\n",
        "    ok = i < n and x[i] > 0\n",
    ):
        assert not _only(tmp_path, f"@cuda.jit\ndef k(x, out, n):\n    i = cuda.grid(1)\n{body}", RULE_UNGUARDED), body


def test_unguarded_index_through_a_derived_name_and_blockidx_spelling(tmp_path):
    src = "@cuda.jit\ndef k(x, out, m):\n    tid = cuda.blockIdx.x * cuda.blockDim.x + cuda.threadIdx.x\n    p = tid // m\n    out[p] = 1\n"
    assert _only(tmp_path, src, RULE_UNGUARDED)
    guarded = src.replace("    p = ", "    if tid >= 10:\n        return\n    p = ")
    assert not _only(tmp_path, guarded, RULE_UNGUARDED)
    # one block per item: the index is block-uniform, nothing to bound
    assert not _only(tmp_path, "@cuda.jit\ndef k(x, out):\n    p = cuda.blockIdx.x\n    out[p] = x[p]\n", RULE_UNGUARDED)


def test_divergent_syncthreads_cases(tmp_path):
    base = "@cuda.jit\ndef k(x, n):\n    tid = cuda.threadIdx.x\n"
    assert _only(tmp_path, base + "    if tid < n:\n        cuda.syncthreads()\n", RULE_DIVERGENT_SYNC)
    assert _only(tmp_path, base + "    if tid >= n:\n        return\n    cuda.syncthreads()\n", RULE_DIVERGENT_SYNC)
    assert _only(tmp_path, base + "    for i in range(tid, n, 32):\n        cuda.syncthreads()\n", RULE_DIVERGENT_SYNC)
    assert _only(tmp_path, base + "    while tid < n:\n        cuda.syncthreads()\n        tid += 1\n", RULE_DIVERGENT_SYNC)
    assert not _only(tmp_path, base + "    if tid < n:\n        x[tid] = 1\n    cuda.syncthreads()\n", RULE_DIVERGENT_SYNC)
    # a block-uniform branch and a block-uniform early return keep the barrier convergent
    uni = "@cuda.jit\ndef k(x, n):\n    b = cuda.blockIdx.x\n    if b >= n:\n        return\n    cuda.syncthreads()\n"
    assert not _only(tmp_path, uni, RULE_DIVERGENT_SYNC)
    assert not _only(tmp_path, base + "    for i in range(n):\n        cuda.syncthreads()\n", RULE_DIVERGENT_SYNC)


@pytest.mark.parametrize("leave", ["return", "raise IndexError", "continue", "break"])
def test_a_barrier_that_some_threads_have_left_before(tmp_path, leave):
    base = "@cuda.jit\ndef k(x, n):\n    tid = cuda.threadIdx.x\n    for r in range(4):\n"
    assert _only(tmp_path, base + f"        if tid >= n:\n            {leave}\n        cuda.syncthreads()\n", RULE_DIVERGENT_SYNC)
    in_the_other_arm = f"        if tid < n:\n            x[tid] += 1\n        else:\n            {leave}\n        cuda.syncthreads()\n"
    assert _only(tmp_path, base + in_the_other_arm, RULE_DIVERGENT_SYNC)
    assert not _only(tmp_path, base + f"        if r >= n:\n            {leave}\n        cuda.syncthreads()\n", RULE_DIVERGENT_SYNC)


def test_who_leaves_a_loop_still_reaches_the_barrier_behind_it(tmp_path):
    base = "@cuda.jit\ndef k(x, n):\n    tid = cuda.threadIdx.x\n    for r in range(4):\n        if tid >= n:\n"
    assert not _only(tmp_path, base + "            break\n        x[tid] += 1\n    cuda.syncthreads()\n", RULE_DIVERGENT_SYNC)
    # this ``break`` ends the inner loop alone
    assert not _only(tmp_path, base + "            for c in range(3):\n                break\n        cuda.syncthreads()\n", RULE_DIVERGENT_SYNC)


def test_rmw_cases(tmp_path):
    base = "@cuda.jit\ndef k(x, acc, n):\n    tid = cuda.threadIdx.x\n"
    assert _only(tmp_path, base + "    acc[0] += x[tid]\n", RULE_RMW)
    assert _only(tmp_path, base + "    acc[0] = acc[0] + x[tid]\n", RULE_RMW)
    assert _only(tmp_path, base + "    acc[cuda.blockIdx.x] += x[tid]\n", RULE_RMW)
    assert _only(tmp_path, base + "    for r in range(tid, n, 32):\n        acc[0] += x[r]\n", RULE_RMW)
    assert not _only(tmp_path, base + "    if tid == 0:\n        acc[0] += 1\n", RULE_RMW)
    assert not _only(tmp_path, base + "    if tid != 0:\n        return\n    acc[0] += 1\n", RULE_RMW)
    assert not _only(tmp_path, base + "    acc[tid] += 1\n", RULE_RMW)
    assert not _only(tmp_path, base + "    acc[0] = x[tid]\n", RULE_RMW)  # a plain store is not a read-modify-write
    assert not _only(tmp_path, base + "    cuda.atomic.add(acc, 0, x[tid])\n", RULE_RMW)
    assert not _only(tmp_path, base + "    loc = cuda.local.array(4, dtype=np.int64)\n    loc[0] += 1\n", RULE_RMW)
    assert not _only(tmp_path, base + "    acc[x[tid]] += 1\n", RULE_RMW)  # data-dependent cell: undecidable
    assert not _only(tmp_path, base + "    j = 0\n    j = 1\n    acc[j] += 1\n", RULE_RMW)  # a rebound name is not proven uniform


@pytest.mark.parametrize(
    "test, passing, failing",
    [
        # a bounds check lets whole blocks through, and leaves whole blocks behind
        ("i < n", True, True),
        ("n > i", True, True),
        ("not i >= n", True, True),
        ("0 <= i < n", True, True),
        ("i < x.shape[0]", True, True),
        ("i < len(x)", True, True),
        ("i < rows", True, True),
        ("i < n and n > 3", True, True),
        ("i % 64 < n", True, True),
        # one thread, or all but one
        ("tid == 0", False, True),
        ("tid != 0", True, False),
        ("not tid == 0", True, False),
        ("i == n - 1", False, True),
        ("tid == 0 or i < n", True, True),
        ("i < n and tid == 0", False, True),
        ("i >= n or tid != 0", True, False),
        ("tid >= cuda.blockDim.x - 1", False, True),
        ("cuda.blockDim.x - 1 <= tid", False, True),
        ("tid < last", True, False),
        # how many threads that is cannot be told from the kernel
        ("tid < 1", False, False),
        ("x[i] > n", False, False),
        ("value < n", False, False),
        ("x[i] != 0", False, False),
        ("i < n - x[i]", False, False),
        ("tid == t", False, False),
    ],
)
def test_a_test_that_many_threads_pass_does_not_make_the_update_safe(tmp_path, test, passing, failing):
    base = "@cuda.jit\ndef k(x, acc, n):\n    i = cuda.grid(1)\n    tid = cuda.threadIdx.x\n    value = x[i]\n    t = x[0]\n    rows, columns = x.shape\n"
    base += "    last = cuda.blockDim.x - 1\n"
    assert bool(_only(tmp_path, base + f"    if {test}:\n        acc[0] += 1\n", RULE_RMW)) is passing
    assert bool(_only(tmp_path, base + f"    if {test}:\n        return\n    acc[0] += 1\n", RULE_RMW)) is failing
    assert bool(_only(tmp_path, base + f"    if {test}:\n        pass\n    else:\n        acc[0] += 1\n", RULE_RMW)) is failing
    assert bool(_only(tmp_path, base + f"    if {test}:\n        pass\n    else:\n        return\n    acc[0] += 1\n", RULE_RMW)) is passing
    in_a_loop = f"    for r in range(3):\n        if {test}:\n            continue\n        acc[0] += 1\n"
    assert bool(_only(tmp_path, base + in_a_loop, RULE_RMW)) is failing


def test_a_stride_over_the_data_lets_many_threads_through(tmp_path):
    src = "@cuda.jit\ndef k(x, acc, n):\n    i = cuda.grid(1)\n    while i < n:\n        acc[0] += x[i]\n        i += cuda.blockDim.x * cuda.gridDim.x\n"
    assert _only(tmp_path, src, RULE_RMW)


@pytest.mark.parametrize("index", ["cuda.grid(1)", "cuda.blockIdx.x * cuda.blockDim.x + cuda.threadIdx.x", "b * cuda.blockDim.x + tid"])
def test_a_global_index_written_in_the_subscript(tmp_path, index):
    base = "@cuda.jit\ndef k(acc, n):\n    b = cuda.blockIdx.x\n    tid = cuda.threadIdx.x\n"
    assert _only(tmp_path, base + f"    acc[{index}] = 1\n", RULE_UNGUARDED)
    assert not _only(tmp_path, base + f"    if {index} < n:\n        acc[{index}] = 1\n", RULE_UNGUARDED)
    assert not _only(tmp_path, base + f"    i = {index}\n    if {index} >= n:\n        return\n    acc[i] = 1\n", RULE_UNGUARDED)
    assert not _only(tmp_path, base + "    acc[b, tid] = 1\n", RULE_UNGUARDED)  # a row per block and a column per thread: each index has its own bound


@pytest.mark.parametrize(
    "lines",
    [
        pytest.param(["tid, bid, bs = cuda.threadIdx.x, cuda.blockIdx.x, cuda.blockDim.x", "i = bid * bs + tid"], id="three names in one line"),
        pytest.param(["tid: int = cuda.threadIdx.x", "bid: int = cuda.blockIdx.x", "i = bid * cuda.blockDim.x + tid"], id="annotated"),
        pytest.param(["i = np.int64(cuda.blockIdx.x) * cuda.blockDim.x + cuda.threadIdx.x"], id="a wider type"),
        pytest.param(["i = int(cuda.blockIdx.x) * int(cuda.blockDim.x) + int(cuda.threadIdx.x)"], id="int"),
        pytest.param(["i = np.int64(cuda.grid(1))"], id="the whole index in a wider type"),
        pytest.param(["i = (cuda.blockIdx.x + 1) * cuda.blockDim.x - 1 - cuda.threadIdx.x"], id="from the end of the block"),
        pytest.param(["i = cuda.threadIdx.x", "i += cuda.blockIdx.x * cuda.blockDim.x"], id="in two steps"),
        pytest.param(["i, j = cuda.grid(2)"], id="a plane"),
    ],
)
def test_a_global_index_is_known_however_it_is_put_together(tmp_path, lines):
    head = "@cuda.jit\ndef k(x, out, n):\n" + "".join(f"    {line}\n" for line in lines)
    assert len(_only(tmp_path, head + "    out[i] = x[i]\n", RULE_UNGUARDED)) == 2
    assert not _only(tmp_path, head + "    if i < n:\n        out[i] = x[i]\n", RULE_UNGUARDED)


@pytest.mark.parametrize(
    "lines", [["i = min(cuda.grid(1), n - 1)"], ["i = cuda.grid(1) % n"], ["i = cuda.grid(1)", "i = min(i, n - 1)"], ["i = cuda.grid(1)", "i %= n"]]
)
def test_an_index_that_is_kept_in_bounds_needs_no_test(tmp_path, lines):
    head = "@cuda.jit\ndef k(x, out, n):\n" + "".join(f"    {line}\n" for line in lines)
    assert not _only(tmp_path, head + "    out[i] = x[i]\n", RULE_UNGUARDED)
    assert _only(tmp_path, head + "    out[i + cuda.grid(1)] = 1\n", RULE_UNGUARDED)


def test_the_bound_of_one_index_is_none_for_another(tmp_path):
    src = "@cuda.jit\ndef k(x, out, n):\n    i = cuda.grid(1)\n    j = min(i, n - 1)\n    out[i] = x[j]\n"
    assert len(_only(tmp_path, src, RULE_UNGUARDED)) == 1
    assert not _only(tmp_path, "@cuda.jit\ndef k(x, out, n):\n    i = cuda.grid(1)\n    out[i % n] = x[min(i, n - 1)]\n", RULE_UNGUARDED)


@pytest.mark.parametrize("leave", ["return", "raise IndexError", "continue", "break"])
def test_threads_past_the_end_can_leave_in_four_ways(tmp_path, leave):
    base = "@cuda.jit\ndef k(x, out, n):\n    i = cuda.grid(1)\n    for r in range(4):\n"
    assert not _only(tmp_path, base + f"        if i >= n:\n            {leave}\n        out[i] = x[i]\n", RULE_UNGUARDED)
    assert _only(tmp_path, base + f"        if r >= n:\n            {leave}\n        out[i] = x[i]\n", RULE_UNGUARDED)
    if leave in {"continue", "break"}:  # behind the loop all threads go on
        assert _only(tmp_path, base + f"        if i >= n:\n            {leave}\n    out[i] = x[i]\n", RULE_UNGUARDED)


@pytest.mark.parametrize(
    "index, reported",
    [
        pytest.param("b * width + tid", True, id="block by block"),
        pytest.param("tid * cuda.gridDim.x + b", True, id="interleaved"),
        pytest.param("n - (b * width + tid)", True, id="from the end"),
        pytest.param("s", False, id="the range bounds a stride"),
        pytest.param("b * m + s", False, id="a stride over the row of the block"),
        pytest.param("b * m + tid", False, id="a block per row and a thread per column"),
        pytest.param("first[b] + tid", False, id="a segment per block"),
    ],
)
def test_only_an_index_over_the_whole_launch_is_a_global_one(tmp_path, index, reported):
    head = "@cuda.jit\ndef k(x, out, first, n, m):\n    b = cuda.blockIdx.x\n    tid = cuda.threadIdx.x\n    width = cuda.blockDim.x\n"
    body = head + "    for s in range(tid, first[b] * m, width):\n"
    assert bool(_only(tmp_path, body + f"        out[{index}] = 1\n", RULE_UNGUARDED)) is reported
    assert bool(_only(tmp_path, body + f"        i = {index}\n        out[i, b] = 1\n", RULE_UNGUARDED)) is reported


def test_rmw_shared_array_and_uniform_derived_index(tmp_path):
    src = "@cuda.jit\ndef k(x, n):\n    sh = cuda.shared.array(8, dtype=np.int32)\n    c = n // 2\n    sh[c] += 1\n"
    assert _only(tmp_path, src, RULE_RMW)
    in_one_line = src.replace("    sh = cuda.shared.array(8, dtype=np.int32)\n    c = n // 2\n", "    sh, c = cuda.shared.array(8, dtype=np.int32), n // 2\n")
    assert _only(tmp_path, in_one_line, RULE_RMW)
    assert _only(tmp_path, "@cuda.jit\ndef k(x, acc):\n    rows, columns = x.shape\n    acc[rows - 1] += 1\n", RULE_RMW)


def test_float_mix_cases(tmp_path):
    mixed = "@cuda.jit\ndef k(x):\n    a = np.float32(1)\n    b = np.float64(2)\n    c = np.double(3)\n"
    assert [r[1] for r in _only(tmp_path, mixed, RULE_FLOAT)] == [4, 5]
    assert not _only(tmp_path, "@cuda.jit\ndef k(x):\n    b = np.float64(2)\n", RULE_FLOAT)
    sig = '@cuda.jit("void(float32[:])")\ndef k(x):\n    b = np.float64(2)\n'
    assert _only(tmp_path, sig, RULE_FLOAT)
    assert not _only(tmp_path, '@cuda.jit("void(float32[:], float64)")\ndef k(x, s):\n    b = np.float64(2)\n', RULE_FLOAT)
    # a device helper is read by the float rule too
    assert _only(tmp_path, "@cuda.jit(device=True)\ndef h(x):\n    return np.float32(x) + np.float64(1)\n", RULE_FLOAT)


@pytest.mark.parametrize(
    "head,deco,grid",
    [
        ("from numba import cuda\n", "@cuda.jit", "cuda.grid(1)"),
        ("from numba import cuda as _nb\n", "@_nb.jit(cache=True)", "_nb.grid(1)"),
        ("import numba.cuda as cuda\n", "@cuda.jit", "cuda.grid(1)"),
        ("import numba\n", "@numba.cuda.jit(cache=True)", "numba.cuda.grid(1)"),
        ("from numba.cuda import jit, grid\n", "@jit", "grid(1)"),
        ("import numba.cuda\n", "@numba.cuda.jit", "numba.cuda.grid(1)"),
    ],
)
def test_kernel_discovery_forms(tmp_path, head, deco, grid):
    src = f"{deco}\ndef k(x, out):\n    i = {grid}\n    out[i] = 1\n"
    assert _only(tmp_path, src, RULE_UNGUARDED, head=head + "\n\n")


def test_device_true_and_foreign_jit_are_not_kernels(tmp_path):
    body = "def h(x, out):\n    i = cuda.grid(1)\n    out[i] = 1\n"
    assert not _rules(tmp_path, "@cuda.jit(device=True)\n" + body)
    assert not _rules(tmp_path, "@cuda.jit(device=True, inline=True)\n" + body)
    assert not _rules(tmp_path, "@njit\n" + body, head=HEAD + "from numba import njit\n")
    assert not _rules(tmp_path, "@cupy.jit\n" + body, head=HEAD + "import cupy\n")
    assert _rules(tmp_path, "@cuda.jit(device=False)\n" + body)


def test_kernel_nested_in_a_factory_is_found(tmp_path):
    src = "def make():\n    @cuda.jit\n    def k(x, out):\n        i = cuda.grid(1)\n        out[i] = 1\n    return k\n"
    assert _only(tmp_path, src, RULE_UNGUARDED)


def test_marker_on_line_and_on_header_and_empty_reason_does_not_suppress(tmp_path):
    body = "    i = cuda.grid(1)\n    out[i] = 1{m}\n"
    assert _only(tmp_path, "@cuda.jit\ndef k(out):\n" + body.format(m=""), RULE_UNGUARDED)
    assert not _only(tmp_path, "@cuda.jit\ndef k(out):\n" + body.format(m="  # numba-cuda-ok: exact launch"), RULE_UNGUARDED)
    assert not _only(tmp_path, "@cuda.jit\ndef k(out):  # numba-cuda-ok: exact launch\n" + body.format(m=""), RULE_UNGUARDED)
    assert not _only(tmp_path, "@cuda.jit  # numba-cuda-ok: exact launch\ndef k(out):\n" + body.format(m=""), RULE_UNGUARDED)
    assert _only(tmp_path, "@cuda.jit\ndef k(out):\n" + body.format(m="  # numba-cuda-ok:"), RULE_UNGUARDED)
    assert _only(tmp_path, "@cuda.jit\ndef k(out):\n" + body.format(m="  # numba-cuda-ok:   "), RULE_UNGUARDED)


def test_assert_names_file_line_rule_and_fix(tmp_path):
    (tmp_path / "m.py").write_text(HEAD + "@cuda.jit\ndef k(out):\n    i = cuda.grid(1)\n    out[i] = 1\n", encoding="utf-8")
    with pytest.raises(AssertionError) as err:
        assert_numba_cuda_kernels(tmp_path, use_git=False)
    text = str(err.value)
    assert "m.py:8" in text and RULE_UNGUARDED in text and "if i >= n: return" in text


def test_clean_corpus_passes_and_floors_hold(tmp_path):
    (tmp_path / "m.py").write_text("x = 1\n", encoding="utf-8")
    assert_numba_cuda_kernels(tmp_path, use_git=False)
    with pytest.raises(EmptyScanError):
        assert_numba_cuda_kernels(tmp_path, min_files=5, use_git=False)
    (tmp_path / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(UnparsedFilesError):
        assert_numba_cuda_kernels(tmp_path, use_git=False)
    assert_numba_cuda_kernels(tmp_path, use_git=False, allow_unparsed=True)
