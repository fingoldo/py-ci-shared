"""Tests for py_ci_shared.option_effects."""

from __future__ import annotations

import logging
import warnings

import pytest

from py_ci_shared.option_effects import Variant, assert_option_effects, find_options_without_effect


def build(table, limit=None, quiet=False, order=None, _private=1):
    text = f"SELECT * FROM {table}"
    if order is not None:
        text += f" ORDER BY {order}"
        if limit is not None:  # the defect: without an order the limit is dropped
            text += f" LIMIT {limit}"
    return text


def test_an_option_that_is_read_on_another_path_only_is_reported():
    found = find_options_without_effect(build, {"table": "t"}, {"limit": 5, "quiet": True, "order": "a"})
    assert [line.split(":")[1].strip().split("=")[0] for line in found] == ["limit", "quiet"]


def test_a_companion_gives_the_option_its_path():
    assert_option_effects(build, {"table": "t"}, {"limit": Variant(5, base={"order": "a"}), "order": "a"}, not_tested={"quiet": "it only mutes the log"})


def test_an_option_left_out_and_a_name_that_is_no_parameter_are_reported():
    found = find_options_without_effect(build, {"table": "t"}, {"order": "a", "gone": 1}, not_tested={"quiet": " "})
    assert found == [
        "build: limit is in neither the variants nor not_tested",
        "build: gone is listed and is no parameter",
        "build: quiet is not tested without a reason",
    ]


@pytest.mark.parametrize("how", ["raise", "warn", "log"])
def test_refusing_or_naming_the_option_counts(how):
    def load(path, mode=None):
        if mode and how == "raise":
            raise TypeError("no")
        if mode and how == "warn":
            warnings.warn("mode has no effect here", stacklevel=1)
        if mode and how == "log":
            logging.getLogger("x").warning("mode is ignored")
        return path

    assert_option_effects(load, {"path": "p"}, {"mode": "r"})


def test_a_failing_assertion_names_the_option():
    with pytest.raises(AssertionError, match="quiet=True"):
        assert_option_effects(build, {"table": "t"}, {"quiet": True, "order": "a", "limit": Variant(1, base={"order": "a"})})
