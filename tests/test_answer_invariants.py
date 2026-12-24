"""Tests for py_ci_shared.answer_invariants."""

from __future__ import annotations

import logging
import warnings

import pytest

from py_ci_shared.answer_invariants import (
    answer_differences,
    assert_equal_key_equal_answer,
    assert_every_category_decides,
    assert_input_never_logged,
    assert_names_agree,
    assert_same_answer_in_every_language,
    assert_states_are_told_apart,
    logged_inputs,
    request_variants,
    silent_categories,
)

EN = {"rows": [{"id": "D:1", "name": "Flu", "p": 0.5, "seen": True}], "note": "Rest", "at": 1}
RU = {"rows": [{"id": "D:1", "name": "Грипп", "p": 0.5, "seen": True}], "note": "Покой", "at": 2}


def test_the_language_changes_words_only():
    assert_same_answer_in_every_language({"en": EN, "ru": RU}.__getitem__, ["en", "ru"], ignore=["at"])
    broken = {**RU, "rows": [{"id": "D:2", "name": "", "p": 0.4}], "extra": []}
    assert list(answer_differences(EN, broken)) == [
        "at is 1 and 2",
        "extra is there in one answer only",
        "rows[0].id is 'D:1' and 'D:2'",
        "rows[0].name has words in one answer only",
        "rows[0].p is 0.5 and 0.4",
        "rows[0].seen is there in one answer only",
    ]
    assert list(answer_differences({"a": [1, 2]}, {"a": [1]})) == ["a has 2 entries and 1"]
    assert list(answer_differences({"a": "Flu"}, {"a": "Cold"}, prose=lambda path: path != "a")) == ["a is 'Flu' and 'Cold'"]
    with pytest.raises(AssertionError, match="more than the words"):
        assert_same_answer_in_every_language({"en": EN, "ru": broken}.__getitem__, ["en", "ru"])
    with pytest.raises(AssertionError, match="nothing was compared"):
        assert_same_answer_in_every_language(lambda _: {}, ["en", "ru"])
    with pytest.raises(AssertionError, match="two languages"):
        assert_same_answer_in_every_language(lambda _: EN, ["en"])


def test_names_of_one_thing():
    known = {"glucose": 1, "blood sugar": 1, "сахар": 1}
    assert_names_agree({"glucose": list(known)}, {"code": known.__getitem__})
    with pytest.raises(AssertionError, match="'sugar' gives 'raises KeyError'"):
        assert_names_agree({"glucose": ["glucose", "sugar"]}, {"code": known.__getitem__})
    with pytest.raises(AssertionError, match="could not run"):
        assert_names_agree({"x": ["x", "y"]}, {"code": known.__getitem__})
    with pytest.raises(AssertionError, match="fewer than two names"):
        assert_names_agree({"x": ["x"]}, {"code": known.get})
    with pytest.raises(AssertionError, match="no group"):
        assert_names_agree({}, {"code": known.get})


ROWS = [{"key": "pulse", "sex": "f", "population": "adult", "limit": 100}, {"key": "pulse", "sex": "m", "population": "child", "limit": 90}]


def _limits(rows):
    if any(row["sex"] not in ("f", "m") for row in rows):
        raise ValueError(rows)
    return [row["limit"] < 95 for row in rows]


def test_a_category_that_no_code_reads():
    assert silent_categories(ROWS, _limits) == [("population", "adult"), ("population", "child")]
    assert_every_category_decides(ROWS, _limits, not_read={"population": "every row is for one population"})
    with pytest.raises(AssertionError, match="population = 'adult' is read by nothing"):
        assert_every_category_decides(ROWS, _limits, not_read={"population": " "})
    assert silent_categories(ROWS, _limits, columns=["key"]) == [("key", "pulse")]
    with pytest.raises(AssertionError, match="empty"):
        silent_categories([], _limits)


def test_states_that_read_alike():
    states = {"used": {"name": "Flu", "state": "used"}, "denied": {"name": "Flu", "state": "denied"}}
    assert_states_are_told_apart(lambda row: f"{row['name']}: {row['state']}", states)
    with pytest.raises(AssertionError, match="used and denied both read 'Flu'"):
        assert_states_are_told_apart(lambda row: row["name"] + " \n", states)
    with pytest.raises(AssertionError, match="two states"):
        assert_states_are_told_apart(str, {"used": 1})


def test_one_key_one_answer():
    sample = {"findings": ["cough", "fever"], "text": "Pain"}
    names = [name for name, _ in request_variants(sample)]
    assert names[0] == "findings reversed"
    assert {"text with spaces", "text in other letters", "findings[0] with spaces"} <= set(names)

    def key(request):
        return sorted(f.strip().lower() for f in request["findings"]), request["text"]

    assert_equal_key_equal_answer(key, lambda r: len(r["findings"]), sample)
    with pytest.raises(AssertionError, match="findings reversed: the same key"):
        assert_equal_key_equal_answer(key, lambda r: r["findings"][0].strip().lower(), sample)
    with pytest.raises(AssertionError, match="nothing was compared"):
        assert_equal_key_equal_answer(repr, repr, sample)


def test_what_is_typed_and_comes_out_in_a_log():
    log = logging.getLogger("seed")

    def quiet(request):
        log.debug("got %d fields", len(request))

    def loud(request):
        log.debug("got %s", request["text"])
        if "zqx" in request["code"]["value"]:
            warnings.warn("odd: " + request["code"]["value"], stacklevel=2)
            try:
                raise KeyError(request["code"]["value"])
            except KeyError as exc:
                raise ValueError("bad code") from exc

    sample = {"text": "Pain", "code": {"value": "A1"}, "n": 3}
    level = logging.getLogger().level
    assert_input_never_logged(quiet, sample)
    found = logged_inputs(loud, sample)
    assert [line.split(" at ")[0].split(" in ")[0] for line in found] == ["text comes out", "code.value comes out", "code.value comes out"]
    assert "the exception ValueError" in " ".join(found)
    assert logging.getLogger().level == level
    with pytest.raises(AssertionError, match="is logged"):
        assert_input_never_logged(loud, sample)
    with pytest.raises(AssertionError, match="no text"):
        logged_inputs(quiet, {"n": 1})
