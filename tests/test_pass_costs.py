"""From the second run on, the parts of a shared pass are cut by what each check takes when nothing is parsed, and all workers cut them alike."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from py_ci_shared._core import clear_parse_cache, pass_costs, visit_cache
from py_ci_shared._core.lockstep import SharedPass
from py_ci_shared._core.perfile import FileCheck, checked_per_file

pytest_plugins = ["pytester"]


@pytest.fixture(autouse=True)
def _own_cache(tmp_path_factory, monkeypatch):
    home = str(tmp_path_factory.mktemp("home"))
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    monkeypatch.delenv("PY_CI_SHARED_NO_CACHE", raising=False)


def _kept(monkeypatch: pytest.MonkeyPatch) -> "list[dict[str, float]]":
    kept: "list[dict[str, float]]" = []
    monkeypatch.setattr(pass_costs, "keep_costs", lambda home, seconds: kept.append(seconds))
    return kept


@pytest.fixture()
def spend(monkeypatch: pytest.MonkeyPatch) -> "Callable[[float], None]":
    """Moves the clock on; nothing else does."""
    now = [100.0]
    monkeypatch.setattr(time, "perf_counter", lambda: now[0])

    def spend(seconds: float) -> None:
        now[0] += seconds

    return spend


def test_a_check_pays_for_its_end_and_not_for_its_visits(tmp_path: Path, monkeypatch, spend):
    for number in range(4):
        (tmp_path / f"m{number}.py").write_text("x = 1\n", encoding="utf-8")

    def check(visit_s: float, finish_s: float) -> FileCheck:
        def visit(parsed: Any) -> None:
            spend(visit_s)

        return FileCheck(tmp_path, visit, lambda scan: spend(finish_s), use_git=False)

    kept = _kept(monkeypatch)
    for _ in range(2):  # the first run visits, the second does not
        clear_parse_cache()
        checks = SharedPass()
        checks._home = "here"
        checks.add(checked_per_file(check)(lambda *_: None), 0.2, 0.0)
        checks.add(checked_per_file(check)(lambda *_: None), 0.0, 0.3)
        checks.add(lambda: spend(0.5))()
    for costs in kept:
        visiting, finishing, plain = costs.values()
        assert (visiting, finishing, plain) == pytest.approx((0.0, 0.3, 0.5))
    assert len(kept) == 2 and list(kept[0]) == list(kept[1])


def test_the_first_worker_decides_for_its_run():
    names = ["a", "b"]
    pass_costs.keep_costs("repo", {"a": 1.0, "b": 2.0})
    assert pass_costs.agreed_parts("repo", "run1", names, lambda costs: {"a": 0, "b": 1} if costs == {"a": 1.0, "b": 2.0} else {}) == {"a": 0, "b": 1}
    pass_costs.keep_costs("repo", {"a": 5.0, "b": 2.0})  # another session, between two workers
    assert pass_costs.agreed_parts("repo", "run1", names, lambda costs: {"a": 1, "b": 0}) == {"a": 0, "b": 1}
    assert pass_costs.agreed_parts("repo", "run2", names, lambda costs: {"a": 1, "b": 0}) == {"a": 1, "b": 0}


def test_too_few_known_costs_another_repository_and_no_cache_give_none(monkeypatch):
    pass_costs.keep_costs("repo", {"a": 1.0, "b": 2.0})
    seen: "list[Any]" = []

    def cut(costs: Any) -> "dict[str, int]":
        seen.append(costs)
        return {}

    pass_costs.agreed_parts("repo", "run1", ["a", "b", "c"], cut)
    pass_costs.agreed_parts("other", "run1", ["a", "b"], cut)
    monkeypatch.setenv("PY_CI_SHARED_NO_CACHE", "1")
    pass_costs.agreed_parts("repo", "run3", ["a", "b"], cut)
    assert seen == [None, None, None]


def test_a_store_that_cannot_be_opened_cuts_without_costs(monkeypatch, tmp_path):
    monkeypatch.setattr(visit_cache, "_Store", lambda path: (_ for _ in ()).throw(OSError("closed")))
    pass_costs.keep_costs("repo", {"a": 1.0})
    assert pass_costs.agreed_parts("repo", "run", ["a"], lambda costs: {"a": 7 if costs is None else 0}) == {"a": 7}


def test_the_second_run_of_a_suite_is_cut_by_time(pytester):
    """Four checks take their time at the end and four take none: cut by number, two of the slow ones or more can meet; cut by time, each worker gets two."""
    pytester.makeconftest(
        "import pytest\nfrom test_split import gates\n\n@pytest.hookimpl(hookwrapper=True, tryfirst=True)\ndef pytest_collection_modifyitems(items):\n"
        "    gates.share_out(items)\n    yield\n    gates.keep_selected(items)\n"
    )
    body = ["import os, time\nfrom py_ci_shared._core.lockstep import SharedPass\n\ngates = SharedPass()\n"]
    for number, seconds in enumerate([0.4, 0.4, 0.4, 0.4, 0, 0, 0, 0]):
        body.append(
            f"def _run{number}():  # gate-rule-ok: it judges nothing, it takes its time\n    time.sleep({seconds})\n    with open('ran.txt', 'a') as out:\n        out.write(os.environ['PYTEST_XDIST_WORKER'] + ' {number}\\n')\n\n"
            f"check{number} = gates.add(_run{number})\n\ndef test_{number}():\n    check{number}()\n"
        )
    pytester.makepyfile(test_split="\n".join(body))
    for _ in range(2):
        ran = pytester.path / "ran.txt"
        ran.unlink(missing_ok=True)
        pytester.runpytest_subprocess("-n2", "--dist", "loadgroup", "-p", "no:randomly", "--no-cov").assert_outcomes(passed=8 + 1)  # and the rules for gates, which the plugin adds
    pairs = [line.split() for line in ran.read_text(encoding="utf-8").splitlines()]
    assert sorted(number for _, number in pairs) == [str(number) for number in range(8)]
    slow = [worker for worker, number in pairs if int(number) < 4]
    assert sorted(map(slow.count, set(slow))) == [2, 2]
