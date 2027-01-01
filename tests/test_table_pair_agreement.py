"""table_pair_agreement: what counts as one answer, and how the reasons are kept."""

from __future__ import annotations

import pytest

from py_ci_shared.table_pair_agreement import MIN_REASON, TablePair, assert_tables_agree, find_table_disagreements

WHY = "x" * MIN_REASON


def _rules(pair: TablePair) -> list[str]:
    """The rule of every line found, in order."""
    return [line.split("[", 1)[1].split("]", 1)[0] for line in find_table_disagreements(pair)]


def test_a_different_answer_is_reported_and_an_equal_one_is_not() -> None:
    (line,) = find_table_disagreements(TablePair("t", left={"a": 1, "b": 2}, right=lambda: {"a": 1, "b": 3}))
    assert line == "t: [tables-disagree] 'b': 2 against 3"


@pytest.mark.parametrize(("left", "right", "rules"), [("x", {"x", "y"}, []), (["x", "z"], ("z",), []), ("x", {"y"}, ["tables-disagree"]), ([], [], []), ([], {"x"}, ["tables-disagree"])])
def test_one_shared_answer_is_enough(left: object, right: object, rules: list[str]) -> None:
    assert _rules(TablePair("t", left={"k": left}, right={"k": right})) == rules


def test_a_missing_answer_counts_only_for_a_complete_pair() -> None:
    assert _rules(TablePair("t", left={"a": 1, "b": 1}, right={"a": 1})) == []
    assert _rules(TablePair("t", left={"a": 1, "b": 1}, right={"a": 1}, complete=True)) == ["answer-missing"]
    assert _rules(TablePair("t", left={"a": 1, "b": 1}, right={"a": 1}, complete=True, reasons={"b": WHY})) == []


def test_the_reasons_are_kept_short_of_nothing_and_needed() -> None:
    tables = {"left": {"a": 1, "b": 2}, "right": {"a": 9, "b": 2}}
    assert _rules(TablePair("t", **tables, reasons={"a": WHY})) == []
    assert _rules(TablePair("t", **tables, reasons={"a": WHY[1:]})) == ["reason-too-short"]
    assert _rules(TablePair("t", **tables, reasons={"a": WHY, "b": WHY, "gone": WHY})) == ["reason-not-needed", "reason-not-needed"]


def test_a_comparison_of_nothing_fails() -> None:
    assert _rules(TablePair("t", left={"a": 1}, right={"A": 1})) == ["too-few-shared"]
    assert _rules(TablePair("t", left={"a": 1, "b": 1}, right={"a": 1, "b": 1}, min_shared=2)) == []
    with pytest.raises(pytest.fail.Exception, match="no pair of tables"):
        assert_tables_agree([])


def test_the_assert_names_every_problem() -> None:
    assert_tables_agree([TablePair("t", left={"a": 1}, right={"a": 1})])
    with pytest.raises(pytest.fail.Exception, match=r"(?s)2 problem.*one: .*two: "):
        assert_tables_agree([TablePair("one", left={"a": 1}, right={"a": 2}), TablePair("two", left={"a": 1}, right={"a": 2})])
