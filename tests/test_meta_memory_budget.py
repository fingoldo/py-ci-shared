"""A test that grows past its memory budget fails and is named."""

from __future__ import annotations

import pytest

from py_ci_shared.meta_memory_budget import PeakSampler, over_budget

pytest_plugins = ["pytester"]


def test_the_sampler_reports_the_peak_above_the_start():
    values = iter([100, 150])
    with PeakSampler(lambda: next(values, 120)) as sampler:
        pass
    assert sampler.grown == 50


def test_the_message_names_the_test_only_over_budget():
    assert over_budget(10 * 2**20, 16, "t") is None
    assert "tests/test_x.py::test_y raised" in str(over_budget(32 * 2**20, 16, "tests/test_x.py::test_y"))


def test_a_hungry_test_fails_and_a_marked_one_keeps_its_own_budget(pytester):
    pytest.importorskip("psutil")
    pytester.makeconftest("from py_ci_shared.meta_memory_budget import memory_budget_fixture\nmeta_memory_budget = memory_budget_fixture(limit_mb=64)\n")
    pytester.makeini("[pytest]\nmarkers = memory_budget: megabytes this test may add\n")
    pytester.makepyfile(
        """
        import time
        import pytest

        def _hold():
            block = bytearray(200 * 2**20)
            time.sleep(0.3)
            return block

        def test_hungry():
            _hold()

        @pytest.mark.memory_budget(400)
        def test_allowed():
            _hold()
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:randomly", "--no-cov")
    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(["*test_hungry raised the process's memory by*over its budget of 64 MB*"])
