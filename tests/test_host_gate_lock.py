"""Behaviour of py_ci_shared.host_gate_lock: FIFO, stale recovery, bounded wait, re-entrancy. Fake clock and fake PIDs, no real sleeping or processes."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from py_ci_shared import host_gate_lock as hgl


class World:
    """A fake clock and a set of live pids shared by every lock under test."""

    def __init__(self) -> None:
        self.now = 1_000_000.0
        self.live: set[int] = set()
        self.said: list[str] = []

    def lock(self, tmp: Path, pid: int, label: str = "g", **kw: float) -> "hgl.HostGateLock":
        self.live.add(pid)
        return hgl.HostGateLock(lock_dir=tmp, label=label, pid=pid, clock=lambda: self.now, sleep=self._sleep, alive=lambda p, _c: p in self.live,
                                say=self.said.append, start_heartbeat=False, **kw)

    def _sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def _no_inherited_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(hgl.ENV_TICKET, raising=False)


def _enqueue_only(lock: "hgl.HostGateLock") -> None:
    lock._ticket = lock._enqueue()


def test_free_lock_is_acquired_and_released(tmp_path: Path) -> None:
    w = World()
    a = w.lock(tmp_path, 11)
    a.acquire()
    assert [t.pid for t in a.tickets()] == [11]
    a.release()
    assert a.tickets() == []


def test_fifo_order_and_position_message(tmp_path: Path) -> None:
    w = World()
    a, b, c = w.lock(tmp_path, 11, "a"), w.lock(tmp_path, 12, "b"), w.lock(tmp_path, 13, "c")
    a.acquire()
    _enqueue_only(b)
    w.now += 1
    _enqueue_only(c)
    assert [t.pid for t in a.tickets()] == [11, 12, 13]
    a.release()
    assert [t.pid for t in b.tickets()] == [12, 13]
    # b is head now; c still waits behind it and is told its position and the holder
    c_probe = w.lock(tmp_path, 13, "c")
    c_probe._ticket = c._ticket
    queue = c_probe._prune()
    assert queue[0].pid == 12 and queue[1].pid == 13
    b.acquire()  # head already: returns at once, never queues a second ticket
    assert len(b.tickets()) == 2


def test_a_second_acquire_of_one_object_does_not_wait_for_its_own_ticket(tmp_path: Path) -> None:
    w = World()
    a = w.lock(tmp_path, 11, "a")
    a.acquire()
    held, started = a.ticket_name, w.now
    a.acquire()
    assert (a.ticket_name, w.now, len(a.tickets())) == (held, started, 1)
    a.release()
    assert a.tickets() == []


def test_waiter_reports_position_then_times_out_without_running(tmp_path: Path) -> None:
    w = World()
    holder = w.lock(tmp_path, 11, "meta-tests")
    holder.acquire()
    waiter = w.lock(tmp_path, 12, "mypy", wait_s=100.0, poll_s=10.0, report_s=30.0, stale_s=10_000.0)
    # the holder's heartbeat must stay fresh while the fake clock advances
    real_sleep = waiter.sleep
    waiter.sleep = lambda s: (holder.beat(), real_sleep(s))[1]
    with pytest.raises(hgl.GateLockTimeoutError, match="did NOT run"):
        waiter.acquire()
    assert any("position 1 of 1" in m and "meta-tests" in m for m in w.said)
    assert [t.pid for t in holder.tickets()] == [11], "the timed-out waiter withdrew its ticket and the holder was not touched"


def test_dead_holder_pid_is_recovered(tmp_path: Path) -> None:
    w = World()
    dead = w.lock(tmp_path, 11)
    dead.acquire()
    w.live.discard(11)
    nxt = w.lock(tmp_path, 12)
    nxt.acquire()
    assert [t.pid for t in nxt.tickets()] == [12]
    assert any("removing stale ticket" in m for m in w.said)


def test_silent_holder_heartbeat_is_recovered_but_beating_holder_is_not(tmp_path: Path) -> None:
    w = World()
    silent = w.lock(tmp_path, 11, stale_s=60.0)
    silent.acquire()
    beating = w.lock(tmp_path, 12, stale_s=60.0)
    _enqueue_only(beating)
    w.now += 50
    silent.beat()
    assert [t.pid for t in beating._prune()] == [11, 12], "within the threshold the holder keeps the lock"
    w.now += 61  # pid 11 is alive but has not beaten for 61s
    assert [t.pid for t in beating._prune()] == [12]


def test_pid_reuse_with_other_create_time_is_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hgl, "_process_create_time", lambda _pid: 100.0)
    w = World()
    a = w.lock(tmp_path, 11)
    a.acquire()
    b = w.lock(tmp_path, 12)
    t = a.tickets()[0]
    assert t.create_time == 100.0
    b.alive = lambda pid, started: (pid, started) != (11, 100.0)  # pid 11 now belongs to another process
    assert b.is_stale(t)
    b.alive = lambda pid, started: (pid, started) == (11, 100.0)
    assert not b.is_stale(t)


def test_nested_acquire_passes_through_when_env_names_live_head(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World()
    outer = w.lock(tmp_path, 11)
    outer.acquire()
    monkeypatch.setenv(hgl.ENV_TICKET, outer.ticket_name or "")
    inner = w.lock(tmp_path, 12)
    inner.acquire()  # would deadlock behind its own parent without re-entrancy
    assert [t.pid for t in inner.tickets()] == [11]
    inner.release()
    assert [t.pid for t in inner.tickets()] == [11]


def test_stale_env_ticket_does_not_bypass_the_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World()
    holder = w.lock(tmp_path, 11)
    holder.acquire()
    monkeypatch.setenv(hgl.ENV_TICKET, "q-00000000000000000001-99-dead.ticket")
    other = w.lock(tmp_path, 12, wait_s=5.0, poll_s=1.0, stale_s=10_000.0)
    with pytest.raises(hgl.GateLockTimeoutError):
        other.acquire()


def test_held_context_manager_releases_on_error(tmp_path: Path) -> None:
    w = World()
    a = w.lock(tmp_path, 11)
    with pytest.raises(RuntimeError):
        with a.held():
            raise RuntimeError("gate failed")
    assert a.tickets() == []


def test_cli_runs_command_returns_its_code_and_releases(tmp_path: Path) -> None:
    env = {**os.environ, hgl.ENV_DIR: str(tmp_path)}
    env.pop(hgl.ENV_TICKET, None)
    probe = f"import os,sys; sys.exit(3 if os.environ.get('{hgl.ENV_TICKET}') else 9)"
    done = subprocess.run([sys.executable, "-m", "py_ci_shared.host_gate_lock", "--label", "t", "--", sys.executable, "-c", probe], env=env, check=False)
    assert done.returncode == 3, "the child must see the held ticket in its environment"
    assert list(tmp_path.glob("q-*.ticket")) == []


def test_cli_timeout_exit_code_is_75_and_command_never_runs(tmp_path: Path) -> None:
    env = {**os.environ, hgl.ENV_DIR: str(tmp_path)}
    env.pop(hgl.ENV_TICKET, None)
    holder = hgl.HostGateLock(lock_dir=tmp_path, label="holder", start_heartbeat=False)
    holder.acquire()
    try:
        marker = tmp_path / "ran"
        code = f"open(r'{marker}','w').close()"
        done = subprocess.run([sys.executable, "-m", "py_ci_shared.host_gate_lock", "--wait-s", "1", "--", sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False)
        assert done.returncode == hgl.EXIT_TIMEOUT
        assert "did NOT run" in done.stderr and not marker.exists()
    finally:
        holder.release()


def _fake_psutil(monkeypatch: pytest.MonkeyPatch, statuses: list[Any] | None = None, missing: tuple[int, ...] = ()) -> None:
    """Install a fake ``psutil``: each ``status()`` call pops the next item (an exception is raised, a string is returned) and reads
    "running" once the list is exhausted; pids in *missing* do not exist. Every process has create_time 1.0."""
    queue = list(statuses or [])

    class Error(Exception):
        pass

    class NoSuchProcess(Error):  # noqa: N818 -- mirrors psutil.NoSuchProcess, which the lock looks up by this name
        pass

    class Process:
        def __init__(self, pid: int) -> None:
            if pid in missing:
                raise NoSuchProcess(pid)
            self.pid = pid

        def status(self) -> str:
            item = queue.pop(0) if queue else "running"
            if isinstance(item, BaseException):
                raise item
            return str(item)

        def create_time(self) -> float:
            return 1.0

    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(Process=Process, NoSuchProcess=NoSuchProcess, Error=Error, STATUS_ZOMBIE="zombie"))


def _real_lock(tmp: Path, w: World, pid: int, label: str = "g", **kw: float) -> "hgl.HostGateLock":
    """A lock with the REAL liveness probe (psutil faked via ``_fake_psutil``) and the fake clock."""
    return hgl.HostGateLock(lock_dir=tmp, label=label, pid=pid, clock=lambda: w.now, sleep=w._sleep, say=w.said.append, start_heartbeat=False, **kw)


def test_psutil_memoryerror_on_holder_check_keeps_the_ticket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World()
    _fake_psutil(monkeypatch, statuses=[MemoryError("commit limit")] * 200)
    holder = _real_lock(tmp_path, w, 11)
    _enqueue_only(holder)
    waiter = _real_lock(tmp_path, w, 12, "mypy", wait_s=10.0, poll_s=1.0, report_s=5.0, stale_s=60.0)
    with pytest.raises(hgl.GateLockTimeoutError, match="did NOT run"):
        waiter.acquire()
    assert [t.pid for t in holder.tickets()] == [11], "an inconclusive probe must never prune a holder"
    assert any("liveness of pid 11 inconclusive after 3 attempts" in m and "NOT verified" in m for m in w.said)
    assert not any("removing stale ticket" in m for m in w.said)


def test_transient_probe_errors_are_retried_and_the_verdict_comes_from_the_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World()
    calls: list[int] = []

    def probe(pid: int, create_time: float | None) -> bool | None:
        calls.append(pid)
        return None if len(calls) < 3 else True  # two inconclusive reads, then the holder is confirmed alive

    lock = hgl.HostGateLock(lock_dir=tmp_path, label="g", pid=12, clock=lambda: w.now, sleep=w._sleep, say=w.said.append, start_heartbeat=False, alive=probe)
    _enqueue_only(lock)
    t = lock.tickets()[0]
    assert lock._liveness(t) is True and len(calls) == 3
    assert lock.is_stale(t) is False


def test_real_probe_retries_past_a_transient_memoryerror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World()
    _fake_psutil(monkeypatch, statuses=[MemoryError(), OSError("transient"), "running"])
    holder = _real_lock(tmp_path, w, 11)
    _enqueue_only(holder)
    t = holder.tickets()[0]
    assert _real_lock(tmp_path, w, 12, retry_s=0.0)._liveness(t) is True


def test_persistent_unknown_keeps_the_ticket_and_the_wait_is_bounded(tmp_path: Path) -> None:
    w = World()
    holder = w.lock(tmp_path, 11)
    _enqueue_only(holder)
    w.now += 100_000  # a heartbeat far older than stale_s must still not prune an UNKNOWN holder
    waiter = hgl.HostGateLock(lock_dir=tmp_path, label="g", pid=12, clock=lambda: w.now, sleep=w._sleep, say=w.said.append, start_heartbeat=False,
                              alive=lambda p, c: None, wait_s=20.0, poll_s=2.0, stale_s=60.0)
    start = w.now
    with pytest.raises(hgl.GateLockTimeoutError, match=r"holder NOT verified|did NOT run"):
        waiter.acquire()
    assert w.now - start >= 20.0, "the wait ran its full bound and then stopped"
    assert [t.pid for t in holder.tickets()] == [11]


def test_truly_dead_pid_is_still_pruned_with_the_real_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World()
    _fake_psutil(monkeypatch, missing=(11,))
    _enqueue_only(_real_lock(tmp_path, w, 11))
    nxt = _real_lock(tmp_path, w, 12)
    nxt.acquire()
    assert [t.pid for t in nxt.tickets()] == [12]
    assert any("removing stale ticket" in m for m in w.said)


def test_transient_listing_failure_is_retried_then_reported_unknown(tmp_path: Path) -> None:
    w = World()
    lock = _real_lock(tmp_path, w, 12, retry_s=0.0)
    attempts: list[int] = []

    def flaky() -> str:
        attempts.append(1)
        if len(attempts) < 3:
            raise OSError("listing glitch")
        return "ok"

    assert lock._retry(flaky, "x") == "ok" and len(attempts) == 3

    def denied() -> str:
        raise PermissionError("denied")

    with pytest.raises(hgl._UnknownError):
        lock._retry(denied, "list the queue")


def test_the_headroom_wait_is_bounded_whatever_the_lock_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A three-hour lock wait must not become a three-hour headroom wait: the headroom wait is capped at ``HEADROOM_WAIT_S``."""
    from py_ci_shared import host_load

    seen: dict[str, float] = {}

    def fake_wait(min_bytes: int, timeout_s: float, **_kw: Any) -> bool:
        seen["timeout_s"] = timeout_s
        return True

    monkeypatch.setenv(hgl.ENV_DIR, str(tmp_path))
    monkeypatch.delenv(hgl.ENV_TICKET, raising=False)
    monkeypatch.setattr(host_load, "wait_for_headroom", fake_wait)
    code = hgl.main(["--wait-s", "10800", "--min-headroom-gib", "30", "--", sys.executable, "-c", "pass"])
    assert code == 0
    assert seen["timeout_s"] == host_load.HEADROOM_WAIT_S


# -- a command that outlives its wrapper, a machine that slept, files left behind -------------------------------------------
def test_a_command_that_outlives_its_killed_wrapper_keeps_the_queue_closed(tmp_path: Path) -> None:
    w = World()
    wrapper = w.lock(tmp_path, 11, "meta-tests")
    wrapper.acquire()
    wrapper.record_child(99)
    ticket = wrapper.tickets()[0]
    assert ticket.child_pid == 99
    path = tmp_path / ticket.name
    path.write_text(path.read_text(encoding="utf-8").replace("child=99 None", "child=99 5.0"), encoding="utf-8")  # pid 99 is not a real process with a start time
    os.utime(path, (w.now, w.now))
    w.live = {99}
    waiter = w.lock(tmp_path, 12, wait_s=1000.0, poll_s=10.0, stale_s=60.0)
    with pytest.raises(hgl.GateLockTimeoutError, match="command pid 99"):
        waiter.acquire()
    assert [m for m in w.said if "still runs" in m] == ["[gate-lock] the wrapper of 'meta-tests' (pid 11) is gone but its command (pid 99) still runs; the queue waits for it"]
    w.live.discard(99)
    waiter.acquire()
    assert [t.pid for t in waiter.tickets()] == [12]


def test_a_command_without_a_known_start_time_is_trusted_only_while_the_heartbeat_is_recent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its pid may be reused by an unrelated process, which would otherwise close the queue for as long as that process lives."""
    monkeypatch.setattr(hgl, "_process_create_time", lambda _pid: None)  # pid 99 is a real process on some machines
    w = World()
    wrapper = w.lock(tmp_path, 11)
    wrapper.acquire()
    wrapper.record_child(99)
    w.live = {99}
    waiter = w.lock(tmp_path, 12, stale_s=60.0)
    assert waiter.is_stale(waiter.tickets()[0]) is False
    w.now += 61
    assert waiter.is_stale(waiter.tickets()[0]) is True


def test_a_torn_command_line_leaves_the_ticket_valid(tmp_path: Path) -> None:
    w = World()
    holder = w.lock(tmp_path, 11)
    holder.acquire()
    with (tmp_path / str(holder.ticket_name)).open("a", encoding="utf-8") as ticket:
        ticket.write("child=12child=13 4.0\n")
    assert [(t.pid, t.child_pid) for t in holder.tickets()] == [(11, None)]


def test_recording_the_command_of_a_removed_ticket_says_so_and_creates_no_file(tmp_path: Path) -> None:
    w = World()
    holder = w.lock(tmp_path, 11)
    holder.acquire()
    (tmp_path / str(holder.ticket_name)).unlink()
    holder.record_child(99)
    assert list(tmp_path.iterdir()) == []
    assert any("could not be recorded" in m for m in w.said)
    assert sum("was removed while it held the lock" in m for m in w.said) == 1
    holder.beat()
    assert sum("was removed while it held the lock" in m for m in w.said) == 1, "said once"


def test_a_waiter_whose_machine_slept_lets_the_holder_beat_before_it_judges(tmp_path: Path) -> None:
    w = World()
    holder = w.lock(tmp_path, 11)
    holder.acquire()
    waiter = w.lock(tmp_path, 12, wait_s=100_000.0, poll_s=2.0, stale_s=180.0)
    polls: list[float] = []

    def sleep(seconds: float) -> None:
        polls.append(w.now)
        w.now += 7200.0 if len(polls) == 2 else seconds  # the second poll spans two hours of sleep
        if len(polls) in (1, 6):
            holder.beat()  # the holder beats again ten seconds after the machine woke up
        if len(polls) == 60:
            holder.release()

    waiter.sleep = sleep
    waiter.acquire()
    assert len(polls) == 60, "the lock was taken only after the holder released it"
    assert not any("removing stale ticket" in m for m in w.said)


def test_a_holder_that_stays_silent_after_the_machine_woke_up_is_still_recovered(tmp_path: Path) -> None:
    w = World()
    w.lock(tmp_path, 11).acquire()
    w.now += 7200.0
    waiter = w.lock(tmp_path, 12, wait_s=100_000.0, poll_s=2.0, stale_s=180.0)
    start = w.now
    waiter.acquire()
    assert 2 * hgl.HEARTBEAT_S <= w.now - start <= 2 * hgl.HEARTBEAT_S + 2.0


def test_a_nested_acquire_right_after_a_sleep_keeps_the_enclosing_ticket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World()
    outer = w.lock(tmp_path, 11)
    outer.acquire()
    monkeypatch.setenv(hgl.ENV_TICKET, outer.ticket_name or "")
    w.now += 7200.0
    inner = w.lock(tmp_path, 12)
    inner.acquire()
    assert inner.ticket_name is None and [t.pid for t in inner.tickets()] == [11]


def test_an_interrupted_wait_withdraws_the_ticket_and_stops_the_heartbeat(tmp_path: Path) -> None:
    w = World()
    w.lock(tmp_path, 11).acquire()
    waiter = w.lock(tmp_path, 12)
    waiter.start_heartbeat = True

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    waiter.sleep = interrupt
    with pytest.raises(KeyboardInterrupt), waiter.held():
        raise AssertionError("never reached")
    assert [t.pid for t in waiter.tickets()] == [11]
    assert waiter._beat_stop is None


def test_a_failed_heartbeat_write_while_queueing_leaves_one_ticket_and_no_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World()
    lock = w.lock(tmp_path, 11)
    real, calls = os.utime, []

    def flaky(*args: Any, **kwargs: Any) -> None:
        calls.append(args)
        if len(calls) == 1:
            raise PermissionError("held by a virus scanner")
        real(*args, **kwargs)

    monkeypatch.setattr(hgl.os, "utime", flaky)
    lock.acquire()
    assert len(calls) == 2
    assert [p.name for p in tmp_path.iterdir()] == [lock.ticket_name]


def _temp_file(tmp: Path, w: World, pid: int, age: float = 0.0) -> Path:
    """The temp file of a gate that is just joining the queue."""
    path = tmp / f".tmp-q-{pid}-aaaaaa.ticket"
    path.write_text(f"pid={pid}\n", encoding="utf-8")
    os.utime(path, (w.now - age, w.now - age))
    return path


def test_temp_files_that_a_killed_gate_left_behind_are_removed(tmp_path: Path) -> None:
    w = World()
    w.live.add(5)
    old, of_a_dead_process = _temp_file(tmp_path, w, 5, age=181.0), _temp_file(tmp_path, w, 6, age=1.0)
    lock = w.lock(tmp_path, 11)
    started = w.now
    lock.acquire()
    assert not old.exists() and not of_a_dead_process.exists()
    assert w.now == started, "nobody is joining, so nothing to wait for"


def test_the_first_in_the_queue_waits_while_another_gate_is_joining(tmp_path: Path) -> None:
    w = World()
    w.live.add(5)
    joining = _temp_file(tmp_path, w, 5)
    lock = w.lock(tmp_path, 11, wait_s=5.0)
    with pytest.raises(hgl.GateLockTimeoutError, match="another gate is joining the queue"):
        lock.acquire()
    assert joining.exists() and lock.tickets() == []


class _WaitsError(Exception):
    """A lock that would have to wait."""


def _attempt(tmp: Path, w: World, pid: int) -> bool:
    """One try of a gate: True when it holds the lock now, False when it would wait."""

    def no_wait(_seconds: float) -> None:
        raise _WaitsError

    lock = w.lock(tmp, pid)
    lock.sleep = no_wait
    try:
        lock.acquire()
    except _WaitsError:
        return False
    return True


@pytest.mark.parametrize("nth", range(3))
@pytest.mark.parametrize("owner, operation", [(Path, "write_text"), (Path, "replace"), (os, "utime"), (Path, "glob"), (Path, "read_text")])
def test_two_gates_never_hold_the_lock_together(owner: Any, operation: str, nth: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A whole second gate runs just before the nth *operation* of the first one."""
    w, real, calls, second = World(), getattr(owner, operation), [], []

    def interleaved(*args: Any, **kwargs: Any) -> Any:
        calls.append(operation)
        if len(calls) == nth + 1:
            w.now += 0.01
            second.append(None)  # its own calls pass through
            second[0] = _attempt(tmp_path, w, 12)
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, operation, interleaved)
    first = _attempt(tmp_path, w, 11)
    assert not (first and second and second[0])
    assert first or (second and second[0]), "one of the two gets it"


@pytest.mark.parametrize("step", [-3600.0, -5.0, 0.0, 5.0])
def test_a_wall_clock_that_moves_does_not_put_a_newcomer_before_the_holder(step: float, tmp_path: Path) -> None:
    w = World()
    assert _attempt(tmp_path, w, 11)
    w.now += step
    assert not _attempt(tmp_path, w, 12)


def test_a_ticket_in_front_of_the_wrapper_does_not_make_its_own_command_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World()
    outer = w.lock(tmp_path, 11)
    outer.acquire()
    monkeypatch.setenv(hgl.ENV_TICKET, outer.ticket_name or "")
    w.live.add(5)
    (tmp_path / "q-00000000000000000001-5-aaaaaa.ticket").write_text(f"pid=5\nenqueued={w.now}\n", encoding="utf-8")  # an older version took its number too early
    os.utime(tmp_path / "q-00000000000000000001-5-aaaaaa.ticket", (w.now, w.now))
    assert _attempt(tmp_path, w, 12)


def test_an_interrupt_while_the_ticket_is_withdrawn_does_not_leave_it_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World()
    lock = w.lock(tmp_path, 11)
    lock.acquire()
    real, calls = Path.unlink, []

    def interrupted_once(self: Path, *args: Any, **kwargs: Any) -> None:
        calls.append(self.name)
        if len(calls) == 1:
            raise KeyboardInterrupt
        real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", interrupted_once)
    with pytest.raises(KeyboardInterrupt):
        lock.release()
    assert lock.tickets() == []


def test_release_retries_while_a_waiter_reads_the_ticket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World()
    lock = w.lock(tmp_path, 11)
    lock.acquire()
    real, calls = Path.unlink, []

    def busy_once(self: Path, *args: Any, **kwargs: Any) -> None:
        calls.append(self.name)
        if len(calls) == 1:
            raise PermissionError("the file is in use")
        real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", busy_once)
    lock.release()
    assert len(calls) == 2 and lock.tickets() == []


# -- liveness and process handling without psutil: real processes ------------------------------------------------------------
@pytest.fixture
def _no_psutil(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "psutil", None)  # ``import psutil`` now raises ImportError


def _sleeper(code: str = "import time; print('up', flush=True); time.sleep(120)") -> "subprocess.Popen[str]":
    """A real process with a console of its own, as another session's gate has; returned once it runs."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, creationflags=flags)
    assert proc.stdout is not None and proc.stdout.readline().strip()
    return proc


def _ticket_of(proc: "subprocess.Popen[str]", lock_dir: Path) -> Path:
    path = lock_dir / f"q-{1:020d}-{proc.pid}-aaaaaa.ticket"
    path.write_text(f"pid={proc.pid}\ncreate_time={hgl._process_create_time(proc.pid)}\nlabel=other-session\n", encoding="utf-8")
    return path


def test_a_waiter_without_psutil_neither_ends_the_holder_nor_takes_its_lock(tmp_path: Path) -> None:
    """On Windows ``os.kill(pid, 0)`` is a Ctrl+C. Asked about a process of another console, Python 3.9 to 3.11 ended that process and 3.12 and later
    called it dead, so the waiter took the lock. The waiter has to be a process of its own: nothing happens to a child of the caller."""
    holder = _sleeper()
    try:
        ticket = _ticket_of(holder, tmp_path)
        code = "import runpy, sys; sys.modules['psutil'] = None; del sys.argv[0]; runpy.run_path(sys.argv[0], run_name='__main__')"
        waiter = [sys.executable, "-c", code, hgl.__file__, "--wait-s", "1", "--", sys.executable, "-c", "raise SystemExit(9)"]
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        env = {**os.environ, hgl.ENV_DIR: str(tmp_path)}
        done = subprocess.run(waiter, env=env, capture_output=True, text=True, check=False, timeout=60, creationflags=flags)
        assert holder.poll() is None, "the question ended the holder"
        assert done.returncode == hgl.EXIT_TIMEOUT and "other-session" in done.stderr, done.stderr
        assert ticket.exists()
    finally:
        holder.kill()
        holder.communicate(timeout=30)


@pytest.mark.usefixtures("_no_psutil")
def test_an_ended_holder_whose_handle_is_still_open_is_dead(tmp_path: Path) -> None:
    """``holder`` keeps a handle to the ended process, so Windows still finds the pid; the lock must be recovered nevertheless."""
    holder = _sleeper()
    ticket = _ticket_of(holder, tmp_path)
    holder.kill()
    holder.communicate(timeout=30)
    waiter = hgl.HostGateLock(lock_dir=tmp_path, wait_s=2.0, poll_s=0.1, say=lambda _text: None)
    waiter.acquire()
    waiter.release()
    assert not ticket.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="asks the Windows process API")
def test_the_windows_probe_reads_the_start_time_and_notices_a_reused_pid() -> None:
    psutil = pytest.importorskip("psutil")
    state, started = hgl._windows_process(os.getpid())
    assert state is True and started == pytest.approx(psutil.Process().create_time(), abs=1.0)
    assert hgl._probe_os(os.getpid(), started) is True
    assert hgl._probe_os(os.getpid(), 1.0) is False, "another process had this pid when the ticket was written"
    assert hgl._windows_process(0) == (False, None)


@pytest.mark.usefixtures("_no_psutil")
def test_an_interrupted_command_is_ended_with_its_children() -> None:
    child = "import time; time.sleep(120)"
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    start = f"c = subprocess.Popen([sys.executable, '-c', {child!r}], stdout=sys.stdout)"
    code = f"import subprocess, sys, time; {start}; print(c.pid, flush=True); time.sleep(120)"
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, creationflags=flags)
    assert proc.stdout is not None
    grandchild = int(proc.stdout.readline())
    assert hgl._probe_os(grandchild) is True
    hgl._kill_tree(proc)
    proc.communicate(timeout=15)  # the command and its child both hold the pipe, so this ends when both are gone and raises TimeoutExpired otherwise


# -- the command line --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", [hgl.ENV_WAIT_S, hgl.ENV_STALE_S])
@pytest.mark.parametrize("value", ["three hours", "nan", "inf", "-1"])
def test_a_wrong_number_in_the_environment_is_a_usage_error(name: str, value: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv(name, value)
    assert hgl.main(["--", sys.executable, "-c", "raise SystemExit(5)"]) == 2
    assert name in capsys.readouterr().err


def test_an_empty_number_in_the_environment_means_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(hgl.ENV_WAIT_S, " ")
    opts = hgl._parse_options([])
    assert opts is not None and opts.wait_s == hgl.WAIT_S


def test_a_command_that_does_not_exist_is_reported_and_the_lock_is_free_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv(hgl.ENV_DIR, str(tmp_path))
    assert hgl.main(["--", "no-such-command-7391"]) == hgl.EXIT_NOT_STARTED
    err = capsys.readouterr().err
    assert "no-such-command-7391" in err and "did NOT run" in err
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows needs the PATH lookup for a .cmd shim")
def test_without_a_home_directory_the_message_names_the_variable(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A traceback with exit code 1 looks like a gate that has found something."""

    def nobody(_cls: type) -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr("pathlib.Path.home", classmethod(nobody))
    monkeypatch.delenv(hgl.ENV_DIR, raising=False)
    assert hgl.main(["--", sys.executable, "-c", "raise SystemExit(0)"]) == hgl.EXIT_NOT_STARTED
    assert hgl.ENV_DIR in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows starts a .cmd shim by its bare name")
def test_a_cmd_shim_on_the_path_is_started_by_its_bare_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "shim7391.cmd").write_text("@exit /b 7\r\n", encoding="ascii")
    monkeypatch.setenv(hgl.ENV_DIR, str(tmp_path / "locks"))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert hgl.main(["--", "shim7391"]) == 7


def test_the_command_is_named_in_the_ticket_while_it_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    locks, out = tmp_path / "locks", tmp_path / "seen"
    monkeypatch.setenv(hgl.ENV_DIR, str(locks))
    code = (
        "import os, pathlib, sys, time\n"
        f"ticket = pathlib.Path(sys.argv[1]) / os.environ['{hgl.ENV_TICKET}']\n"
        "end = time.monotonic() + 10\n"
        "while 'child=' not in ticket.read_text() and time.monotonic() < end: time.sleep(0.05)\n"
        "pathlib.Path(sys.argv[2]).write_text(f'{os.getpid()} {os.getppid()}\\n' + ticket.read_text())\n"
    )
    assert hgl.main(["--", sys.executable, "-c", code, str(locks), str(out)]) == 0
    pids, *ticket = out.read_text(encoding="utf-8").splitlines()
    named = next(line for line in ticket if line.startswith("child="))[len("child=") :].split(" ")
    assert named[0] in pids.split(), "the ticket names the started process (the venv launcher of the interpreter, or the interpreter itself)"
    assert named[1] != "None" or sys.platform != "win32"


@pytest.mark.parametrize("fault", [PermissionError, KeyboardInterrupt], ids=["fails", "interrupted"])
@pytest.mark.parametrize("nth", range(3))
@pytest.mark.parametrize(
    "owner, operation",
    [(Path, "mkdir"), (Path, "write_text"), (os, "utime"), (Path, "replace"), (Path, "glob"), (Path, "stat"), (Path, "read_text"), (Path, "unlink")],
    ids=["mkdir", "write", "utime", "rename", "list", "stat", "read", "remove"],
)
def test_one_fault_at_a_file_operation_leaves_no_ticket_and_no_heartbeat(
    owner: Any, operation: str, nth: int, fault: type[BaseException], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = World()
    lock = w.lock(tmp_path, 11)
    lock.start_heartbeat = True
    real = getattr(owner, operation)
    seen: list[object] = []

    def faulty(target: Any, *args: Any, **kwargs: Any) -> Any:
        if str(target).startswith(str(tmp_path)):
            seen.append(target)
            if len(seen) == nth + 1:
                raise fault("injected")
        return real(target, *args, **kwargs)

    monkeypatch.setattr(owner, operation, faulty)
    before = w.now
    try:
        with lock.held():
            pass
    except (KeyboardInterrupt, hgl.GateLockTimeoutError):
        pass
    monkeypatch.undo()
    assert nth or seen or operation == "stat"  # the first call of each operation is made, so the fault was injected; an empty queue has no file to stat
    for thread in threading.enumerate():
        if thread.name == "gate-lock-heartbeat":
            thread.join(5)
            assert not thread.is_alive()
    assert [p.name for p in tmp_path.iterdir()] == []
    assert w.now - before < lock.stale_s  # an empty queue never makes it wait for something of its own to age out
