"""Tests for py_ci_shared.banned_names_exist."""

from __future__ import annotations

import pytest

from py_ci_shared.banned_names_exist import assert_banned_names_exist, assert_guard_greps_tell_an_error, find_blind_greps

API = "class AuthRepository\nfinal authProvider\n"


def test_names_that_forbid_nothing():
    assert_banned_names_exist(["AuthRepository", "authProvider", "oldProvider"], API, {"oldProvider": "0.7.0"})
    with pytest.raises(AssertionError, match="forbids nothing: authRepository"):
        assert_banned_names_exist(["authRepository"], API)
    with pytest.raises(AssertionError, match="oldProvider"):
        assert_banned_names_exist(["oldProvider"], API, {"oldProvider": " "})
    with pytest.raises(AssertionError, match="still there: authProvider"):
        assert_banned_names_exist(["AuthRepository"], API, {"authProvider": "0.7.0"})
    for names, source in (([], API), (["a"], " ")):
        with pytest.raises(AssertionError, match="nothing was compared"):
            assert_banned_names_exist(names, source)


FAILS = "; then\n  echo found\n  exit 1\nfi\n"


@pytest.mark.parametrize(
    ("condition", "why"),
    [
        ('if hits=$(grep -rnE "a|b" "$target" 2>/dev/null)' + FAILS, "thrown away"),
        ("if grep -rs name lib" + FAILS, "thrown away"),
        ("if grep -r -e name lib/" + FAILS, "nothing asks whether lib/ exists"),
        ("if grep -q name lib/a.dart; then bad=1; fi\n", "nothing asks whether lib/a.dart exists"),
    ],
)
def test_a_grep_that_could_not_look(tmp_path, condition, why):
    (tmp_path / "check.sh").write_text("#!/bin/sh\n" + condition, encoding="utf-8")
    found = find_blind_greps(tmp_path, use_git=False)
    assert len(found) == 1
    assert why in found[0].message
    (tmp_path / "check.sh").write_text("#!/bin/sh\n# grep accepts: the file is made above\n" + condition, encoding="utf-8")
    assert_guard_greps_tell_an_error(tmp_path, use_git=False)


@pytest.mark.parametrize(
    "script",
    [
        "[ -d lib ] || exit 2\nif grep -r name lib" + FAILS,
        "if git diff | grep -q name" + FAILS,
        "if ! grep -q name lib/a.dart" + FAILS,
        "if grep -q name lib/a.dart; then echo there; fi\n",
        "if hits=$(git ls-files | grep name)" + FAILS,
    ],
)
def test_left_alone(tmp_path, script):
    (tmp_path / "pre-push").write_text("#!/bin/sh\n" + script, encoding="utf-8")
    (tmp_path / "notes").write_text("if grep -r name lib" + FAILS, encoding="utf-8")
    assert find_blind_greps(tmp_path, use_git=False) == []


def test_the_gate_fails_and_needs_a_script(tmp_path):
    with pytest.raises(pytest.fail.Exception):
        assert_guard_greps_tell_an_error(tmp_path, use_git=False)
    (tmp_path / "check.sh").write_text("if grep -r name lib" + FAILS, encoding="utf-8")
    with pytest.raises(pytest.fail.Exception, match="look at the exit code"):
        assert_guard_greps_tell_an_error(tmp_path, use_git=False)
