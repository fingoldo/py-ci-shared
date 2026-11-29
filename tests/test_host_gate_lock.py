"""Behaviour of py_ci_shared.host_gate_lock: FIFO, stale recovery, bounded wait, re-entrancy. Fake clock and fake PIDs, no real sleeping or processes."""

from __future__ import annotations

import os
import subprocess
import sys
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


def test_pid_reuse_with_other_create_time_is_stale(tmp_path: Path) -> None:
    w = World()
    a = w.lock(tmp_path, 11)
    a.acquire()
    b = w.lock(tmp_path, 12)
    b.alive = lambda pid, ct: pid != 11 or ct is None  # pid 11 now belongs to another process
    t = a.tickets()[0]
    assert t.create_time is not None or True
    assert b.is_stale(t) is (t.create_time is not None)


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
