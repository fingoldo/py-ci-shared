"""measured_choices: each fact that an entry has to carry, and the two ages."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from pathlib import Path

import pytest

from py_ci_shared.measured_choices import MeasuredChoice, assert_choices_carry_their_measurement, find_choice_problems

DAY = dt.date(2027, 1, 1)
GOOD = MeasuredChoice("off", "2026-12-01", "python -m bench.rank run --out OUT", "the graph is built again", "two cases lost their place")


@pytest.fixture(name="root")
def _root(tmp_path: Path) -> Path:
    (tmp_path / "bench").mkdir()
    (tmp_path / "bench" / "rank.py").write_text("", encoding="utf-8")
    return tmp_path


def _rules(root: Path, **change: object) -> list[str]:
    found = find_choice_problems({"X": replace(GOOD, **change)}, expected=["X"], root=root, today=DAY)  # type: ignore[arg-type]
    return [line.split("[", 1)[1].split("]", 1)[0] for line in found]


@pytest.mark.parametrize(
    ("change", "rules"),
    [
        ({}, []),
        ({"date": "2026-07-05"}, []),
        ({"date": "2026-07-04"}, ["choice-old"]),
        ({"date": "2027-01-02"}, ["choice-date"]),
        ({"date": ""}, ["choice-date"]),
        ({"measured": False, "found": "", "date": "2026-11-02"}, []),
        ({"measured": False, "date": "2026-11-01"}, ["choice-waits"]),
        ({"command": "run the benchmark"}, ["choice-program"]),
        ({"command": "python -m bench.gone"}, ["choice-program"]),
        ({"again_when": "later"}, ["choice-condition"]),
        ({"found": ""}, ["choice-condition"]),
    ],
)
def test_each_fact_is_asked_for(root: Path, change: dict[str, object], rules: list[str]) -> None:
    assert _rules(root, **change) == rules


def test_the_names_are_held_against_the_project(root: Path) -> None:
    found = find_choice_problems({"GONE": GOOD}, expected={"NEW"}, root=root, today=DAY)
    assert [line.split(":")[0] for line in found] == ["GONE", "NEW"]
    with pytest.raises(AssertionError, match="choice-gone"):
        assert_choices_carry_their_measurement({"GONE": GOOD}, expected={"NEW"}, root=root, today=DAY)
    with pytest.raises(AssertionError, match="came out empty"):
        assert_choices_carry_their_measurement({}, expected=[], root=root)
