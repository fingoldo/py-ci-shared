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
