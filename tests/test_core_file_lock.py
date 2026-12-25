"""``_core.file_lock``: one holder at a time, and a holder that was killed holds nothing."""

from __future__ import annotations

import errno
import logging
import subprocess
import sys
import threading

import pytest

from py_ci_shared._core import file_lock as module
from py_ci_shared._core.file_lock import file_lock

HOLDER = """
import sys
from py_ci_shared._core.file_lock import file_lock
with file_lock(sys.argv[1], 0, lambda: None) as held:
    print(held, flush=True)
    sys.stdin.read()
"""


def _nobody_waits() -> None:
    raise AssertionError("the lock is free, so there is nothing to wait for")


def test_a_free_lock_is_taken_without_a_wait_and_again_afterwards(tmp_path):
    for _ in range(2):
        with file_lock(tmp_path / "lock", 5, _nobody_waits) as held:
            assert held
    assert (tmp_path / "lock").is_file(), "the file stays: a second process that has it open must not end up with another one"


def test_the_second_one_waits_and_then_goes_on_without_it(tmp_path):
    calls: "list[str]" = []
    with file_lock(tmp_path / "lock", 0, _nobody_waits) as first:
        with file_lock(tmp_path / "lock", 0.2, lambda: calls.append("waiting")) as second:
            assert first and not second
        with file_lock(tmp_path / "lock", 0, lambda: calls.append("again")) as third:
            assert not third, "the one that gave up must not have freed the lock of the holder"
    assert calls == ["waiting", "again"], "said once, however often the lock is tried"


def test_the_second_one_gets_it_as_soon_as_the_first_is_done(tmp_path):
    waiting, got = threading.Event(), []

    def second() -> None:
        with file_lock(tmp_path / "lock", 60, waiting.set) as held:
            got.append(held)

    thread = threading.Thread(target=second)
    with file_lock(tmp_path / "lock", 0, _nobody_waits):
        thread.start()
        assert waiting.wait(30) and not got
    thread.join(30)
    assert got == [True]


def test_an_error_in_the_block_frees_the_lock(tmp_path):
    with pytest.raises(ZeroDivisionError), file_lock(tmp_path / "lock", 0, _nobody_waits):
        raise ZeroDivisionError
    with file_lock(tmp_path / "lock", 0, _nobody_waits) as held:
        assert held


def test_a_killed_holder_holds_nothing(tmp_path):
    child = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp_path / "lock")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout is not None and child.stdout.readline().strip() == "True"
        with file_lock(tmp_path / "lock", 0, lambda: None) as held:
            assert not held
    finally:
        child.kill()
        child.communicate(timeout=30)
    with file_lock(tmp_path / "lock", 30, lambda: None) as held:
        assert held


def test_a_lock_that_cannot_be_opened_keeps_nobody_waiting(tmp_path, caplog):
    with caplog.at_level(logging.WARNING), file_lock(tmp_path / "missing" / "lock", 60, _nobody_waits) as held:
        assert held
    assert "cannot be opened" in caplog.text


def test_a_file_system_without_locks_keeps_nobody_waiting(tmp_path, monkeypatch, caplog):
    def no_locks(_fd: int, _take: bool) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(module, "_lock", no_locks)
    with caplog.at_level(logging.WARNING), file_lock(tmp_path / "lock", 60, _nobody_waits) as held:
        assert held
    assert "no locks on this file system" in caplog.text
