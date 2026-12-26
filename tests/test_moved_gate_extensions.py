"""Cases the consumer-side scanners caught before these gates replaced them: each must still be flagged."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.code_audit.readonly_to_numpy_mutation import scan_readonly_to_numpy_mutation
from py_ci_shared.estimator_mixin_order import find_estimator_mixin_order
from py_ci_shared.fit_at_test_module_import import assert_no_fit_at_test_module_import, find_fit_at_test_module_import
from py_ci_shared.nested_numba_parallel_guard import find_nested_numba_parallel_guard


def _write(root: Path, rel: str, text: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return root


def test_fit_through_a_module_helper_and_by_plain_name_is_flagged_only_when_asked(tmp_path: Path) -> None:
    _write(tmp_path, "test_a.py", "def warm():\n    model.fit(x, y)\n\nwith ctx():\n    warm()\n")
    _write(tmp_path, "test_b.py", "train_suite(df)\n")
    assert find_fit_at_test_module_import(tmp_path, heavy_calls=("fit", "train_suite")) == []
    found = find_fit_at_test_module_import(tmp_path, heavy_calls=("fit", "train_suite"), name_calls=True, follow_helpers=True)
    assert [(f.path, f.line) for f in found] == [("test_a.py", 5), ("test_b.py", 1)]
    with pytest.raises(AssertionError, match="2 import-time fit"):
        assert_no_fit_at_test_module_import(tmp_path, heavy_calls=("fit", "train_suite"), name_calls=True, follow_helpers=True)


def test_main_guard_body_does_not_run_on_import(tmp_path: Path) -> None:
    _write(tmp_path, "test_a.py", "if __name__ == '__main__':\n    model.fit(x, y)\nelse:\n    other.fit(x)\n")
    assert [f.line for f in find_fit_at_test_module_import(tmp_path)] == [4]


def test_mixin_after_a_project_base_is_flagged_transitively(tmp_path: Path) -> None:
    _write(tmp_path, "base.py", "from sklearn.base import BaseEstimator\n\nclass Base(BaseEstimator):\n    pass\n")
    _write(tmp_path, "child.py", "from sklearn.base import ClassifierMixin\nfrom .base import Base\n\nclass Child(Base, ClassifierMixin):\n    pass\n")
    assert find_estimator_mixin_order(tmp_path) == []
    assert [(f.path, f.line) for f in find_estimator_mixin_order(tmp_path, transitive=True)] == [("child.py", 4)]


def test_uncopied_view_mutated_inside_a_closure_is_flagged(tmp_path: Path) -> None:
    _write(tmp_path, "m.py", "import numpy as np\n\ndef f(df):\n    a = df.to_numpy()\n\n    def g():\n        np.fill_diagonal(a, 0)\n\n    return g\n")
    assert [f.line for f in scan_readonly_to_numpy_mutation(tmp_path)] == [7]


def test_allowed_module_pool_is_not_reported(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "m.py",
        "from concurrent.futures import ThreadPoolExecutor\nfrom numba import njit\n\n@njit(parallel=True)\ndef kern(x):\n    return x\n\n"
        "def run(x):\n    with ThreadPoolExecutor() as pool:\n        return list(pool.map(kern, x))\n",
    )
    assert len(find_nested_numba_parallel_guard(tmp_path)) == 1
    assert find_nested_numba_parallel_guard(tmp_path, allow=("m.py",)) == []


_PRANGE_KERNEL = "from numba import njit\n\n@njit(parallel=True)\ndef kern(x):\n    return x\n"


def test_runtime_joblib_backend_and_wrapper_fan_out_count_only_when_asked(tmp_path: Path) -> None:
    _write(tmp_path, "k.py", _PRANGE_KERNEL)
    _write(tmp_path, "a.py", "def run(xs, backend):\n    return Parallel(n_jobs=2, backend=backend)(delayed(kern)(x) for x in xs)\n")
    _write(tmp_path, "b.py", "def run2(xs):\n    return parallel_run(delayed(kern)(x) for x in xs)\n")
    assert find_nested_numba_parallel_guard(tmp_path) == []
    found = find_nested_numba_parallel_guard(tmp_path, joblib_any_backend=True, fan_out_calls=("parallel_run",))
    assert [f.path for f in found] == ["a.py", "b.py"]


def test_own_module_definition_is_the_one_followed_when_asked(tmp_path: Path) -> None:
    _write(tmp_path, "k.py", _PRANGE_KERNEL + "\ndef helper(x):\n    return kern(x)\n")
    _write(tmp_path, "m.py", "def helper(x):\n    return x\n\ndef run(xs):\n    ThreadPoolExecutor().map(helper, xs)\n")
    assert [f.path for f in find_nested_numba_parallel_guard(tmp_path)] == ["m.py"]
    assert find_nested_numba_parallel_guard(tmp_path, prefer_own_module=True) == []


def test_argument_names_are_followed_only_through_delayed_when_asked(tmp_path: Path) -> None:
    _write(tmp_path, "k.py", _PRANGE_KERNEL)
    _write(tmp_path, "m.py", "def run(xs):\n    ThreadPoolExecutor().submit(print, kern)\n")
    assert len(find_nested_numba_parallel_guard(tmp_path)) == 1
    assert find_nested_numba_parallel_guard(tmp_path, argument_callees=False) == []


def test_node_first_reached_deep_is_expanded_again_from_a_shorter_chain(tmp_path: Path) -> None:
    # `run` reaches `shared` through a1 -> a2 (no depth left to get to the kernel) and directly (enough left)
    chain = "def run():\n    ThreadPoolExecutor()\n    a1()\n    shared()\n\ndef a1():\n    a2()\n\ndef a2():\n    shared()\n\ndef shared():\n    s1()\n\ndef s1():\n    kern(1)\n"
    _write(tmp_path, "k.py", _PRANGE_KERNEL)
    _write(tmp_path, "m.py", chain)
    assert len(find_nested_numba_parallel_guard(tmp_path, max_depth=4)) == 1
