"""A test that grows past its memory budget fails and is named."""

from __future__ import annotations

import pytest

from py_ci_shared.meta_memory_budget import PeakSampler, over_budget, over_parse_budget

pytest_plugins = ["pytester"]


@pytest.fixture(autouse=True)
def _these_samples_do_without_the_plugin(monkeypatch):
    """They try one budget at a time, and the plugin would bring all of them."""
    monkeypatch.setenv("PY_CI_SHARED_NESTED_RUN", "1")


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
    result = pytester.runpytest_subprocess("-p", "no:py_ci_shared", "-p", "no:randomly", "--no-cov")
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
    result = pytester.runpytest_subprocess("-p", "no:py_ci_shared", "-p", "no:randomly", "--no-cov")
    result.assert_outcomes(passed=5, errors=2)
    result.stdout.fnmatch_lines(["*test_in_a_module_fixture parsed 8 files outside the shared pass*"])
    result.stdout.fnmatch_lines(["*test_alone parsed 8 files outside the shared pass*"])


def test_a_line_that_asks_the_disk_about_every_file_fails_its_test(pytester, monkeypatch, tmp_path_factory):
    """In a shared pass and outside of one; the core of the package may ask, and so may a line that asks about a few files again and again."""
    monkeypatch.delenv("PY_CI_SHARED_NO_CACHE", raising=False)  # with it every visit reads its file, and the budget is off
    monkeypatch.setenv("USERPROFILE", str(tmp_path_factory.mktemp("home")))
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    corpus = pytester.mkdir("corpus")
    for number in range(8):
        (corpus / f"m{number}.py").write_text(f"x = {number}\n", encoding="utf-8")
    for number in range(8):
        (corpus / f"folder{number}").mkdir()
    pytester.makeconftest("from py_ci_shared.meta_memory_budget import disk_budget_fixture\nmeta_disk_budget = disk_budget_fixture('corpus', limit=5)\n")
    pytester.makeini("[pytest]\nmarkers = disk_budget: files one line may ask about\n")
    pytester.makepyfile(
        """
        import os
        from pathlib import Path
        import pytest
        from py_ci_shared._core import iter_files, scan_python
        from py_ci_shared._core.folders import files_there
        from py_ci_shared._core.lockstep import SharedPass

        FILES = [Path("corpus") / f"m{number}.py" for number in range(8)]

        def _sizes():
            return sum(path.stat().st_size > 0 for path in FILES)

        in_pass = SharedPass().add(_sizes)

        def test_in_the_pass():
            assert in_pass() == 8

        def test_exists():
            assert all(os.path.exists(path) for path in FILES)

        def test_opened():
            for path in FILES:
                path.read_text()

        def test_one_file_often():
            assert all(FILES[0].is_file() for _ in range(50))

        def test_listed():
            assert len(files_there(FILES)) == len(list(iter_files(Path("corpus"), ("*.py",), use_git=False))) == 8

        def test_walked():
            assert len(list(Path("corpus").rglob("*.py"))) == sum(len(names) for *_, names in os.walk("corpus")) == 8

        def test_scanned():
            assert len(scan_python(Path("corpus"), use_git=False).files) == 8

        @pytest.mark.disk_budget(8)
        def test_allowed():
            assert _sizes() == 8
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:py_ci_shared", "-p", "no:randomly", "--no-cov")
    result.assert_outcomes(passed=8, errors=3)
    result.stdout.fnmatch_lines(["*::test_in_the_pass asks the disk about more than 5 files one by one:*", "*.py:11: 8 files*"])
    result.stdout.fnmatch_lines(["*::test_exists asks the disk*"])
    result.stdout.fnmatch_lines(["*::test_opened asks the disk*"])


_CHECKS = """
import functools
from pathlib import Path
from py_ci_shared._core.lockstep import SharedPass
from py_ci_shared._core.perfile import FileCheck, checked_per_file, run_check
from helper import listed

CORPUS = Path("corpus")
gates = SharedPass()

@functools.lru_cache(maxsize=None)
def words():
    return (CORPUS / "words.txt").read_text(encoding="utf-8").split()

def plain():
    return listed(CORPUS, lambda parsed: len(parsed.source))

def reads_another_file():
    return listed(CORPUS, lambda parsed: (CORPUS / "words.txt").read_text(encoding="utf-8"))

def takes_what_was_read_before():
    return listed(CORPUS, lambda parsed: words()[0] in parsed.source)

def handle(factory):
    @checked_per_file(factory)
    def scan():
        return run_check(factory())
    return gates.add(scan)
"""

_HELPER = """
from py_ci_shared._core.perfile import FileCheck

def listed(root, check):
    found = []
    return FileCheck(root, lambda parsed: found.append(check(parsed)), lambda _: found, use_git=False)
"""


@pytest.mark.parametrize(
    "factory, said",
    [("plain", None), ("reads_another_file", "words.txt"), ("takes_what_was_read_before", "a visit takes from checks.words() what was found out before it")],
)
def test_a_check_that_cannot_be_remembered_fails_its_test_in_every_run(pytester, monkeypatch, factory, said):
    home = pytester.mkdir("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("PY_CI_SHARED_NO_CACHE", raising=False)
    corpus = pytester.mkdir("corpus")
    for number in range(8):
        (corpus / f"m{number}.py").write_text(f"x = {number}\n", encoding="utf-8")
    (corpus / "words.txt").write_text("x", encoding="utf-8")
    fixture = "from py_ci_shared.meta_memory_budget import remembered_checks_fixture\nmeta_remembered_checks = remembered_checks_fixture({allowed}, min_files=8)\n"
    pytester.makeconftest(fixture.format(allowed="{}"))
    pytester.makepyfile(checks=_CHECKS, helper=_HELPER)
    pytester.makepyfile(f"import checks\n\nchecks.words()\nscan, beside = checks.handle(checks.{factory}), checks.handle(checks.plain)\n\ndef test_it():\n    assert len(scan()) == 8\n")
    for _ in range(2):  # the second run only reads that the check was refused
        result = pytester.runpytest_subprocess("-p", "no:py_ci_shared", "-p", "no:randomly", "--no-cov")
        result.assert_outcomes(passed=1, errors=0 if said is None else 1)
        if said is not None:
            result.stdout.fnmatch_lines([f"*checks.py:*{said}*"])
    if said is not None:
        pytester.makeconftest(fixture.format(allowed="{'checks.py': 'a test of the allowance'}"))
        pytester.runpytest_subprocess("-p", "no:py_ci_shared", "-p", "no:randomly", "--no-cov").assert_outcomes(passed=1)
