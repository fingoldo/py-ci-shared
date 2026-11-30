"""Commit headroom and busy cores decide how many workers a run gets, and a gate waits for headroom instead of starting into a full commit limit."""

from __future__ import annotations

import sys
from typing import Callable

import pytest

from py_ci_shared import host_load
from py_ci_shared._pytest_workers import plan_workers
from py_ci_shared.host_load import GIB, CommitReading, wait_for_headroom


def test_headroom_is_the_limit_minus_the_committed_bytes() -> None:
    assert CommitReading(limit_bytes=100 * GIB, committed_bytes=90 * GIB).headroom_bytes == 10 * GIB


def test_headroom_never_goes_negative() -> None:
    assert CommitReading(limit_bytes=10 * GIB, committed_bytes=12 * GIB).headroom_bytes == 0


def test_read_commit_reports_a_consistent_reading_on_this_machine() -> None:
    reading = host_load.read_commit()
    assert reading is not None, "every supported platform has a commit reader"
    assert reading.limit_bytes > 0
    assert 0 <= reading.committed_bytes <= reading.limit_bytes * 2  # committed may briefly exceed the limit on a busy box; never wildly


def test_busy_cores_scale_with_the_sampled_cpu_percent(monkeypatch: pytest.MonkeyPatch) -> None:
    import psutil

    monkeypatch.setattr(psutil, "cpu_percent", lambda interval: 50.0)
    assert host_load.cpu_busy_cores(8, interval_s=0.0) == pytest.approx(4.0)


def test_a_full_commit_limit_makes_the_run_serial_even_with_ram_free() -> None:
    # The incident this guards: psutil saw tens of GB of RAM free while the commit limit was used up.
    assert plan_workers(0, 255 * GIB, physical_cores=16, env={}) == 0


def test_busy_cores_reduce_the_worker_cap() -> None:
    # 16 physical cores, 1 for the parent, 6 busy with other sessions: 9 idle, so 9 workers, not 15.
    assert plan_workers(200 * GIB, 256 * GIB, physical_cores=16, env={}, busy_cores=6.0) == 9


def test_no_busy_cores_keeps_the_previous_cap() -> None:
    assert plan_workers(200 * GIB, 256 * GIB, physical_cores=16, env={}) == 15


def test_wait_returns_at_once_when_the_headroom_is_there() -> None:
    calls: list[float] = []
    ok = wait_for_headroom(10 * GIB, 60.0, reader=lambda: CommitReading(100 * GIB, 50 * GIB), sleep=calls.append, clock=lambda: 0.0)
    assert ok and calls == []


def test_wait_polls_until_the_headroom_appears() -> None:
    readings = iter([CommitReading(100 * GIB, 99 * GIB), CommitReading(100 * GIB, 95 * GIB), CommitReading(100 * GIB, 60 * GIB)])
    slept: list[float] = []
    now = [0.0]

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    ok = wait_for_headroom(20 * GIB, 600.0, reader=lambda: next(readings), sleep=sleep, clock=lambda: now[0], poll_s=5.0)
    assert ok
    assert slept == [5.0, 5.0]


def test_wait_gives_up_after_the_timeout_and_still_returns(caplog: pytest.LogCaptureFixture) -> None:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    with caplog.at_level("WARNING", logger="py_ci_shared.host_load"):
        ok = wait_for_headroom(50 * GIB, 20.0, reader=lambda: CommitReading(100 * GIB, 99 * GIB), sleep=sleep, clock=lambda: now[0], poll_s=5.0)
    assert ok is False
    assert "running anyway" in caplog.text, "a gate that gives up must say so in the log"


def test_no_reader_means_nothing_to_wait_for() -> None:
    assert wait_for_headroom(50 * GIB, 60.0, reader=lambda: None, sleep=lambda s: None, clock=lambda: 0.0) is True


@pytest.mark.skipif(sys.platform != "win32", reason="the GetPerformanceInfo reader is Windows-only")
def test_the_windows_reader_matches_psutil_within_a_gib() -> None:
    import psutil

    reading = host_load._read_commit_windows()
    assert abs(reading.limit_bytes - psutil.virtual_memory().total - psutil.swap_memory().total) < 2 * GIB


def test_a_request_above_a_small_machines_limit_is_capped_to_half_of_it() -> None:
    # A 16 GiB machine can never have 30 GiB free: the request is capped at half of its limit (8 GiB), and 10 GiB free is enough.
    slept: list[float] = []
    ok = wait_for_headroom(30 * GIB, 600.0, reader=lambda: CommitReading(16 * GIB, 6 * GIB), sleep=slept.append, clock=lambda: 0.0)
    assert ok and slept == []


def test_a_small_machine_that_is_really_full_still_waits_then_gives_up() -> None:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    ok = wait_for_headroom(30 * GIB, 20.0, reader=lambda: CommitReading(16 * GIB, 12 * GIB), sleep=sleep, clock=lambda: now[0], poll_s=5.0)
    assert ok is False and now[0] >= 20.0


def _clock() -> "tuple[list[float], Callable[[float], None]]":
    """A fake clock and the sleep that advances it."""
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    return now, sleep


def test_a_flat_headroom_ends_the_wait_after_the_stall_window_not_the_timeout() -> None:
    # 5 GiB free of the 11 GiB the run asks for, and nothing frees it: the wait stops after stall_s, far before the 600 s timeout.
    now, sleep = _clock()
    ok = wait_for_headroom(30 * GIB, 600.0, reader=lambda: CommitReading(22 * GIB, 17 * GIB), sleep=sleep, clock=lambda: now[0], poll_s=5.0, stall_s=60.0)
    assert ok is False
    assert 60.0 <= now[0] < 90.0


def test_a_growing_headroom_keeps_waiting_until_it_is_reached() -> None:
    # Memory comes back 1 GiB every 30 s: no stall (each step is above min_gain_bytes), and the 8 GiB the run needs is reached.
    now, sleep = _clock()

    def reader() -> CommitReading:
        return CommitReading(100 * GIB, 100 * GIB - int((1 + now[0] // 30) * GIB))

    ok = wait_for_headroom(8 * GIB, 600.0, reader=reader, sleep=sleep, clock=lambda: now[0], poll_s=5.0, stall_s=60.0)
    assert ok is True and now[0] >= 30.0 * 7


def test_the_timeout_still_ends_a_slow_but_steady_growth() -> None:
    # Growth of just above min_gain_bytes every 50 s never stalls, and never reaches 30 GiB: the timeout ends it.
    now, sleep = _clock()

    def reader() -> CommitReading:
        return CommitReading(100 * GIB, 100 * GIB - (1 * GIB + int(now[0] // 50) * 300 * 1024 * 1024))

    ok = wait_for_headroom(60 * GIB, 300.0, reader=reader, sleep=sleep, clock=lambda: now[0], poll_s=5.0, stall_s=60.0)
    assert ok is False and now[0] >= 300.0
