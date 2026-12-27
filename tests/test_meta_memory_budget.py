"""A test that grows past its memory budget fails and is named."""

from __future__ import annotations

import pytest

from py_ci_shared.meta_memory_budget import PeakSampler, over_budget, over_parse_budget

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


def test_the_parse_message_names_the_test_only_over_budget():
    assert over_parse_budget(["a.py"], 1, "t") is None
    assert "test_y parsed 2 files outside the shared pass" in str(over_parse_budget(["a.py", "b.py"], 1, "test_y"))


def test_a_gate_outside_the_pass_fails_and_the_pass_itself_is_free(pytester):
    corpus = pytester.mkdir("corpus")
    for number in range(8):
        (corpus / f"m{number}.py").write_text(f"x = {number}\n", encoding="utf-8")
    pytester.makeconftest("from py_ci_shared.meta_memory_budget import parse_budget_fixture\nmeta_parse_budget = parse_budget_fixture(limit=3)\n")
    pytester.makeini("[pytest]\nmarkers = parse_budget: files this test may parse\n")
    pytester.makepyfile(
        """
        from pathlib import Path
        import pytest
        from py_ci_shared._core import scan_python
        from py_ci_shared._core.lockstep import SharedPass
        from py_ci_shared._core.source import clear_parse_cache

        def _count():
            return len([parsed.tree for parsed in scan_python(Path("corpus"), use_git=False)])

        @pytest.fixture(scope="module")
        def counted():
            clear_parse_cache()
            return _count()

        in_pass = SharedPass().add(_count)

        def test_in_a_module_fixture(counted):
            assert counted == 8

        def test_in_the_pass():
            clear_parse_cache()
            assert in_pass() == 8

        def test_alone():
            clear_parse_cache()
            assert _count() == 8

        def test_few():
            assert _count() == 8  # the cache answers

        @pytest.mark.parse_budget(8)
        def test_allowed():
            clear_parse_cache()
            assert _count() == 8
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:randomly", "--no-cov")
    result.assert_outcomes(passed=5, errors=2)
    result.stdout.fnmatch_lines(["*test_in_a_module_fixture parsed 8 files outside the shared pass*"])
    result.stdout.fnmatch_lines(["*test_alone parsed 8 files outside the shared pass*"])
