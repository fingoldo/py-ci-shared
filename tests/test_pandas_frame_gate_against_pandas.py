"""``pandas_frame_copy_default`` says that ``copy=False`` saves the memory of a copy, so pandas is its judge.

Each form of data is built and framed twice, with and without ``copy=False``, and the peak is measured. The gate must report a form exactly when
``copy=False`` lowers the peak by at least a quarter of the data."""

from __future__ import annotations

import gc
import tracemalloc
from pathlib import Path

import pytest

from py_ci_shared.pandas_frame_copy_default import find_pandas_frame_copy_default

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas", minversion="3.0")  # earlier versions share a 2-D array by default, and the gate describes pandas 3

N = 40_000
BYTES = N * 8

#: The lines that make the data, the expression a frame is built from, and whether ``copy=False`` saves memory.
FORMS = [
    ("arr = np.zeros((N, 1))", "arr", True),
    ("arr = np.zeros(N)", "{'x': arr}", True),
    ("", "{'x': np.zeros(N)}", True),
    ("", "{k: np.zeros(N) for k in 'x'}", True),
    ("", "np.random.default_rng(0).normal(size=(N, 1))", True),
    ("", "{'x': range(N)}", True),
    ("ser = pd.Series(np.zeros(N))", "{'x': ser}", True),
    ("ser = pd.Series(np.zeros(N))", "ser", False),
    ("frame = pd.DataFrame(np.zeros((N, 1)))", "frame", False),
    ("", "{'x': [1.0] * N}", False),
    ("", "{'x': [1.0] * (N // 2) + [2.0] * (N // 2)}", False),
    ("q = (1.0,) * N", "{'x': list(q)}", False),
    ("q = (1.0,) * N", "{k: [v for v in q] for k in 'x'}", False),
    ("found = [{'x': 1.0} for _ in range(N // 8)]", "found", False),
    ("data = {'x': [1.0] * N}", "data", False),
    ("", "{'x': pd.Series([1.0] * N)}", False),
    ("ser = pd.Series([1.0] * N)", "{'x': ser}", True),
    ("cols = {'x': pd.Series([1.0] * N)}", "cols", True),
    ("ser = pd.Series([1.0] * N)", "ser", False),
]


@pytest.fixture(scope="module", autouse=True)
def _small_heap() -> None:
    """What earlier tests of this worker left in the caches stays out of the 80 collections below, each of which took a second with it."""
    gc.collect()
    gc.freeze()


def _peak(setup: str, expression: str, **options: bool) -> float:
    """The peak memory of the frame over *expression*, in units of the data; the lines of *setup* run before the measurement. Both come from the table above."""
    space = {"np": np, "pd": pd, "N": N}
    exec(setup, space)
    gc.collect()
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        frame = pd.DataFrame(eval(expression, space), **options)
        peak = tracemalloc.get_traced_memory()[1] - before
        del frame
    finally:
        tracemalloc.stop()
    return peak / BYTES


@pytest.mark.parametrize(("setup", "expression", "saves"), FORMS)
def test_the_gate_reports_what_copy_false_makes_cheaper(tmp_path: Path, setup: str, expression: str, saves: bool) -> None:
    default, shared = (min(_peak(setup, expression, **options) for _ in range(2)) for options in ({}, {"copy": False}))
    assert (default - shared >= 0.25) is saves, f"pandas: peak {default:.2f} by default, {shared:.2f} with copy=False"
    body = f"import numpy as np\nimport pandas as pd\n\n\ndef build(N):\n    {setup or 'pass'}\n    return pd.DataFrame({expression})\n"
    (tmp_path / "m.py").write_text(body, encoding="utf-8")
    assert bool([f for f in find_pandas_frame_copy_default(tmp_path, use_git=False) if f.line == 7]) is saves
