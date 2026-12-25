"""A project's own wrapper that a file imports under the name a gate knows is that function for the gate, and so is one of two imports of a name."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.nested_numba_parallel_guard import find_nested_numba_parallel_guard
from py_ci_shared.njit_twin_untested import find_njit_twin_untested
from py_ci_shared.oof_buffer_zero_init import find_oof_buffer_zero_init
from py_ci_shared.survivorship_scoring import find_survivorship_scoring

NJIT = [
    "from numba import njit\n",
    "from numba import njit as njit\n",
    "from ._jit import cached_njit as njit\n",
    "try:\n    from numba import njit\nexcept ImportError:\n    from ._compat import noop as njit\n",
]
KERNEL = "\n\n@njit(parallel=True)\ndef kernel(x):\n    return x\n\n\n"


def _write(root: Path, source: str) -> Path:
    path = root / "m.py"
    path.write_text(source, encoding="utf-8")
    return path


@pytest.mark.parametrize("njit", NJIT)
def test_the_compiler(tmp_path, njit):
    pool = "def run(pool, xs):\n    with ThreadPoolExecutor() as pool:\n        pool.map(kernel, xs)\n"
    _write(tmp_path, "from concurrent.futures import ThreadPoolExecutor\n" + njit + KERNEL + pool)
    assert len(find_nested_numba_parallel_guard(tmp_path, use_git=False)) == 1
    _write(tmp_path, njit + "\n\n@njit\ndef foo(x):\n    return x\n\n\ndef foo_py(x):\n    return x\n")
    assert len(find_njit_twin_untested(tmp_path, use_git=False)) == 1


@pytest.mark.parametrize("name", ["DaemonThreadPool as ThreadPoolExecutor", "ThreadPoolExecutor as Pool"])
def test_the_pool(tmp_path, name):
    pool = f"def run(xs):\n    with {name.split()[-1]}() as pool:\n        pool.map(kernel, xs)\n"
    _write(tmp_path, f"from ._pools import {name}\n" + NJIT[0] + KERNEL + pool)
    assert len(find_nested_numba_parallel_guard(tmp_path, use_git=False)) == 1


@pytest.mark.parametrize("name", ["kernel_entry as parallel_kernel_entry", "parallel_kernel_entry as entry"])
def test_the_guard(tmp_path, name):
    pool = f"def run(xs):\n    with ThreadPoolExecutor() as pool, {name.split()[-1]}():\n        kernel(xs)\n"
    _write(tmp_path, f"from concurrent.futures import ThreadPoolExecutor\nfrom ._guard import {name}\n" + NJIT[0] + KERNEL + pool)
    assert find_nested_numba_parallel_guard(tmp_path, use_git=False) == []


@pytest.mark.parametrize("name", ["aligned_zeros as zeros", "zeros as make"])
def test_the_buffer(tmp_path, name):
    fold = f"def fit(x, cv):\n    oof = {name.split()[-1]}(len(x))\n    for tr, va in cv.split(x):\n        oof[va] = 1\n    return oof\n"
    _write(tmp_path, f"from ._alloc import {name}\n\n\n" + fold)
    assert len(find_oof_buffer_zero_init(tmp_path, use_git=False)) == 1


@pytest.mark.parametrize("name", ["fast_rmse as rmse", "rmse as score"])
def test_the_metric(tmp_path, name):
    body = f"def check(y, p):\n    ok = np.isfinite(p)\n    return {name.split()[-1]}(y[ok], p[ok])\n"
    path = _write(tmp_path, f"import numpy as np\nfrom .metrics import {name}\n\n\n" + body)
    assert len(find_survivorship_scoring([path], tmp_path)) == 1
