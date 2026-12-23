"""A typo in an environment variable is reported with its name, wherever the package reads one."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from py_ci_shared import worker_budget
from py_ci_shared._core import env_values, gate_cache, memory, refresh, runner, source
from py_ci_shared._core.env_values import env_flag, env_number
from py_ci_shared.code_audit import registry


@pytest.fixture(autouse=True)
def _say_it_again():
    env_values._say_once.cache_clear()


@pytest.mark.parametrize(("word", "on"), [*((w, True) for w in ("1", "true", " YES ", "On")), *((w, False) for w in ("0", "false", "no", "off", ""))])
def test_a_switch_knows_the_usual_words_and_says_nothing(caplog, word: str, on: bool):
    assert env_flag("X_SWITCH", {"X_SWITCH": word}) is on
    assert env_flag("X_SWITCH", {}) is False
    assert caplog.messages == []


def test_a_switch_with_another_word_is_off_and_reported(caplog):
    assert env_flag("X_SWITCH", {"X_SWITCH": "ja"}) is False
    assert caplog.messages == ["X_SWITCH='ja' is neither on (1, true, yes, on) nor off (0, false, no, off); it counts as off"]


@pytest.mark.parametrize("text, value", [("4", 4), (" 4 ", 4), ("0", 0), ("", None)])
def test_a_number_is_read_and_an_empty_text_is_no_number(caplog, text: str, value):
    assert env_number("X_N", int, least=0, environ={"X_N": text}) == value
    assert env_number("X_N", int, environ={}) is None
    assert caplog.messages == []


@pytest.mark.parametrize("text", ["one", "4 GB", "-1", "1.5"])
def test_a_text_that_is_no_usable_number_is_reported(caplog, text: str):
    assert env_number("X_N", int, least=0, instead="nothing is limited", environ={"X_N": text}) is None
    assert caplog.messages == [f"X_N={text!r} is not a whole number >= 0; nothing is limited"]


@pytest.mark.parametrize("text", ["nan", "inf", "0"])
def test_a_decimal_number_has_to_be_finite_and_in_range(caplog, text: str):
    assert env_number("X_F", float, least=0.5, unit="a number", environ={"X_F": text}) is None
    assert env_number("X_F", float, least=0.5, environ={"X_F": "2.5"}) == 2.5
    assert caplog.messages == [f"X_F={text!r} is not a number >= 0.5; the default is used"]


def test_a_very_long_number_is_a_number():
    assert env_number("X_N", int, environ={"X_N": "9" * 400}) == int("9" * 400)


def test_the_process_environment_is_reported_once(monkeypatch, caplog):
    """The size limit is asked for every file; a caller that hands a mapping over gets its answer each time."""
    monkeypatch.setenv("X_N", "many")
    assert [env_number("X_N", int) for _ in range(3)] == [None] * 3
    assert len(caplog.messages) == 1
    assert [env_number("X_N", int, environ={"X_N": "many"}) for _ in range(3)] == [None] * 3
    assert len(caplog.messages) == 4


_READERS = {
    "PY_CI_SHARED_PARSE_CACHE_MB": lambda: memory.parse_cache_budget_bytes(),
    "PY_CI_SHARED_MAX_SCANNED_BYTES": lambda: source.read_source(Path(__file__)) and None,
    "PY_CI_SHARED_AUDIT_POOL_MIN_BYTES": registry._pool_min_source_bytes,
    "PY_CI_SHARED_AUDIT_MAX_WORKERS": lambda: registry._workers_for_memory(1, Path(__file__).parent, frozenset()),
    "PY_CI_WORKERS": lambda: worker_budget.available_workers(sample_seconds=0.0) and None,
    "PY_CI_SHARED_NO_CACHE": gate_cache.enabled,
    "PY_CI_SHARED_REFRESH_ALLOW_GROW": refresh.grow_requested,
    "PY_CI_SHARED_TRACEBACK": lambda: runner._crash_message(ValueError("x")),
}


@pytest.mark.parametrize("name", _READERS)
def test_a_typo_changes_nothing_and_is_named(monkeypatch, caplog, name: str):
    """PY_CI_SHARED_AUDIT_MAX_WORKERS=one limited nothing, PY_CI_SHARED_NO_CACHE=on left the cache on, neither with a word."""
    monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "argv", ["pytest"])
    without = _READERS[name]()
    monkeypatch.setenv(name, "12oops")
    assert _READERS[name]() == without
    assert [m for m in caplog.messages if m.startswith(f"{name}='12oops' is ")], caplog.messages


@pytest.mark.parametrize("word", ["1", "true", "on"])
def test_each_switch_of_the_package_takes_every_spelling_of_on(monkeypatch, word: str):
    monkeypatch.setattr(sys, "argv", ["pytest"])
    for name in ("PY_CI_SHARED_NO_CACHE", "PY_CI_SHARED_REFRESH_ALLOW_GROW", "PY_CI_SHARED_TRACEBACK"):
        monkeypatch.setenv(name, word)
    assert not gate_cache.enabled()
    assert refresh.grow_requested()
    assert "Traceback" in runner._crash_message(ValueError("x")) or "ValueError: x\n" in runner._crash_message(ValueError("x"))


def test_the_size_limit_is_the_one_that_is_set(tmp_path: Path, monkeypatch):
    big = tmp_path / "big.py"
    big.write_text("x = 1  # " + "." * 100 + "\n", encoding="utf-8")
    monkeypatch.setenv("PY_CI_SHARED_MAX_SCANNED_BYTES", "50")
    with pytest.raises(source.SourceReadError, match=r"larger than 50 bytes, not scanned \(PY_CI_SHARED_MAX_SCANNED_BYTES sets the limit\)"):
        source.read_source(big)
    monkeypatch.setenv("PY_CI_SHARED_MAX_SCANNED_BYTES", "500")
    assert source.read_source(big).startswith("x = 1")


def test_a_typo_in_the_size_limit_does_not_stop_the_import():
    """The pytest plugin loads this module in every project of the environment, also where no gate is enabled."""
    run = subprocess.run(
        [sys.executable, "-c", "import py_ci_shared._core.source"],
        env={**__import__("os").environ, "PY_CI_SHARED_MAX_SCANNED_BYTES": "16MB", "PYTHONPATH": str(Path(source.__file__).parents[2])},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert run.returncode == 0, run.stderr
