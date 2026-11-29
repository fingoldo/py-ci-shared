"""Host-wide FIFO lock so that only ONE heavy gate (pre-push tests, mypy, a heavy pytest run) runs at a time on this machine.

WHY. On 2026-11-18 about nine agents ran pre-push gates and pytest runs at once in separate worktrees. Free RAM was 44-55 GB, yet
gates died with ``MemoryError`` (autopsia/_json.py), ``Windows error 1455`` while loading CUDA DLLs, and bash fork failures: the limit
that was hit is the Windows *commit limit* (RAM + page file), not physical memory. Every process reserves commit for its whole address
space, so N concurrent heavy processes exhaust it long before RAM runs out. Serialising the heavy work removes the cause.

HOW. A queue of ticket files in one durable host-wide directory (``~/.cache/autopsia/locks``; override ``AUTOPSIA_GATE_LOCK_DIR``).

* ``q-<enqueue ns>-<pid>-<rand>.ticket`` is a ticket, created atomically (write a temp file, ``os.replace`` it into place). Tickets sort by
  name, so the order is FIFO by enqueue time; the live ticket that sorts first HOLDS the lock, the others wait and are told their position.
* A ticket's mtime is its heartbeat; a daemon thread refreshes it every ``HEARTBEAT_S``. A ticket is STALE (and any waiter deletes it) when
  its owner process is gone (pid missing, or the pid was reused by a process with another create time) or its heartbeat is older than
  ``STALE_S``. A crashed or killed holder therefore frees the queue without a human.
* The wait is bounded (``WAIT_S``). On expiry the caller gets ``GateLockTimeoutError`` / exit code 75 and a message naming the current holder.
  The gate is NEVER skipped and the lock is NEVER broken while its owner is alive and beating.
* Re-entrancy: the wrapper exports ``AUTOPSIA_GATE_LOCK_TICKET``; a nested acquire inside the held lock (a gate that calls a heavy pytest
  helper) sees its own live head ticket and passes through instead of queueing behind itself.
* No deadlock with git: wrap ONLY pre-push hooks and standalone heavy runs. A ``git commit`` holds ``.git/index.lock`` for the whole
  pre-commit stage, so waiting on this queue inside a pre-commit hook would block every other session's git; the pre-push stage runs
  before git takes any ref lock. This module never touches ``.git``.

Usage::

    python -m host_gate_lock --label meta-tests -- python -m pytest <paths> ...
    python -m host_gate_lock --label pytest -- python -m py_ci_shared.pytest_run OUT.txt <paths> -n 2
    python -m host_gate_lock --status

Exit code: the wrapped command's, 75 when the wait expired, 2 on a usage error. Stdlib only (``psutil`` is used for liveness when present).

Two copies are kept byte for byte equal (``tests/test_host_gate_lock_package.py``): this module, and the standalone ``host-gate-lock`` package
in ``packages/host_gate_lock`` that a machine installs once with ``pip install -e``. The hooks run ``python -m host_gate_lock``, so another session's
``pip install`` of an older py-ci-shared into the shared interpreter cannot take the lock away.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

__all__ = ["GateLockTimeoutError", "HostGateLock", "Ticket", "default_lock_dir", "main"]

ENV_DIR = "AUTOPSIA_GATE_LOCK_DIR"
ENV_TICKET = "AUTOPSIA_GATE_LOCK_TICKET"
ENV_WAIT_S = "AUTOPSIA_GATE_LOCK_WAIT_S"
ENV_STALE_S = "AUTOPSIA_GATE_LOCK_STALE_S"
HEARTBEAT_S = 15.0
STALE_S = 180.0
WAIT_S = 3 * 3600.0
POLL_S = 2.0
REPORT_S = 30.0
EXIT_TIMEOUT = 75
RETRIES = 3
RETRY_S = 0.25
_T = TypeVar("_T")
_REQUEUED = "requeued"


def _write(stream: Any, text: str) -> None:
    """One line to a stream, flushed: the lock reports its state to the console while another run may hold the queue."""
    stream.write(text + "\n")
    stream.flush()


class GateLockTimeoutError(RuntimeError):
    """The bounded wait for the host gate lock expired; the gate did NOT run."""


def default_lock_dir() -> Path:
    """The durable host-wide lock directory (never Temp, never inside a repo)."""
    override = os.environ.get(ENV_DIR, "").strip()
    return Path(override) if override else Path.home() / ".cache" / "autopsia" / "locks"


def _process_create_time(pid: int) -> float | None:
    try:
        import psutil

        return float(psutil.Process(pid).create_time())
    except Exception:  # best-effort: no create time means the pid-reuse check is skipped, which is the documented fallback
        return None


class _UnknownError(Exception):
    """A queue read or liveness probe failed transiently: the state is UNKNOWN, never a verdict that the holder is dead."""


_TRANSIENT = (_UnknownError, MemoryError, OSError)


def _probe_pid(pid: int, create_time: float | None) -> bool | None:
    """True when *pid* is the process that took the ticket, False when it is gone (or was reused, or is a zombie), None when the probe
    itself failed transiently (MemoryError, PermissionError, any psutil or OS error). Callers must never read None as dead."""
    try:
        import psutil
    except ImportError:
        return _probe_os(pid)
    return _probe_psutil(psutil, pid, create_time)


def _probe_psutil(psutil: Any, pid: int, create_time: float | None) -> bool | None:
    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:  # best-effort: a process that no longer exists is the False verdict itself
        return False
    except Exception:  # best-effort: None is the "unknown" verdict; the caller logs it and keeps the ticket
        return None
    try:
        if proc.status() == psutil.STATUS_ZOMBIE:
            return False
        return create_time is None or abs(proc.create_time() - create_time) < 2.0
    except psutil.NoSuchProcess:  # best-effort: it exited between the two reads, which is the False verdict
        return False
    except Exception:  # best-effort: None is the "unknown" verdict; the caller logs it and keeps the ticket
        return None


def _probe_os(pid: int) -> bool | None:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:  # best-effort: no such process is the False verdict itself
        return False
    except OSError as exc:  # best-effort: Windows "no such process" (WinError 87) is False; any other OS error is unknown (None)
        return False if getattr(exc, "winerror", None) == 87 else None
    except Exception:  # best-effort: None is the "unknown" verdict; the caller logs it and keeps the ticket
        return None
    return True


@dataclass(frozen=True)
class Ticket:
    """One queue entry as read from disk."""

    name: str
    pid: int
    create_time: float | None
    label: str
    worktree: str
    enqueued: float
    heartbeat: float


@dataclass
class HostGateLock:
    """The FIFO host lock. Every time source and the liveness probe are injectable so the tests need no real clock, sleep or process."""

    lock_dir: Path = field(default_factory=default_lock_dir)
    label: str = "gate"
    wait_s: float = WAIT_S
    stale_s: float = STALE_S
    poll_s: float = POLL_S
    report_s: float = REPORT_S
    heartbeat_s: float = HEARTBEAT_S
    pid: int = field(default_factory=os.getpid)
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    retry_s: float = RETRY_S
    attempts: int = RETRIES
    alive: Callable[[int, float | None], bool | None] = _probe_pid
    say: Callable[[str], None] = lambda text: _write(sys.stderr, text)
    start_heartbeat: bool = True
    _ticket: str | None = field(default=None, init=False, repr=False)
    _beat_stop: threading.Event | None = field(default=None, init=False, repr=False)

    # -- ticket files -------------------------------------------------------------------------------------------------------
    def _path(self, name: str) -> Path:
        return self.lock_dir / name

    def _enqueue(self) -> str:
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        now = self.clock()
        name = f"q-{int(now * 1e9):020d}-{self.pid}-{uuid.uuid4().hex[:6]}.ticket"
        body = {"pid": self.pid, "create_time": _process_create_time(self.pid), "label": self.label, "worktree": os.getcwd(), "enqueued": now}
        tmp = self._path(f".tmp-{name}")
        lines = [f"{k}={' '.join(str(v).splitlines())}" for k, v in body.items()]
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.replace(self._path(name))
        os.utime(self._path(name), (now, now))
        return name

    def beat(self) -> None:
        """Refresh this ticket's heartbeat (its mtime). A transient error is not fatal: the next beat retries within ``stale_s``."""
        if self._ticket is None:
            return
        now = self.clock()
        try:
            os.utime(self._path(self._ticket), (now, now))
        except Exception:
            pass

    def _retry(self, op: Callable[[], _T], what: str) -> _T:
        """Run *op*, retrying transient failures (OSError, MemoryError) with short backoff. FileNotFoundError passes straight through: it
        means the ticket vanished, which is a fact, not a fault. After ``attempts`` tries the state is UNKNOWN and ``_UnknownError`` is raised."""
        last: BaseException | None = None
        for attempt in range(self.attempts):
            try:
                return op()
            except FileNotFoundError:  # noqa: PERF203 -- the retry loop is the point: a transient error is retried with backoff
                raise
            except Exception as exc:
                last = exc
                if attempt + 1 < self.attempts:
                    self.sleep(self.retry_s * (attempt + 1))
        raise _UnknownError(f"{what} failed {self.attempts} times, last {type(last).__name__}: {last}")

    def _read(self, path: Path) -> Ticket | None:
        try:
            heartbeat, text = self._retry(lambda: (path.stat().st_mtime, path.read_text(encoding="utf-8")), f"read {path.name}")
        except FileNotFoundError:
            return None  # released or pruned between listing and reading
        try:
            body = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
            create_time = body.get("create_time", "None")
            return Ticket(path.name, int(body["pid"]), None if create_time == "None" else float(create_time), body.get("label", "?"), body.get("worktree", "?"),
                          float(body.get("enqueued", heartbeat)), heartbeat)
        except (ValueError, KeyError):  # best-effort: a corrupt ticket is skipped, as before
            return None

    def tickets(self) -> list[Ticket]:
        """Every ticket on disk in FIFO order (stale ones included; ``_prune`` removes those). Raises ``_UnknownError`` when the directory
        cannot be listed: an unreadable queue must never read as an empty one."""
        names = self._retry(lambda: sorted(p.name for p in self.lock_dir.glob("q-*.ticket")), "list the queue")
        found = (self._read(self._path(n)) for n in names)
        return [t for t in found if t is not None]

    def _liveness(self, ticket: Ticket) -> bool | None:
        """The probe's verdict, re-asked while it is inconclusive. None when every attempt was inconclusive."""
        for attempt in range(self.attempts):
            try:
                state = self.alive(ticket.pid, ticket.create_time)
            except Exception as exc:
                state = None
                self.say(f"[gate-lock] liveness check of pid {ticket.pid} raised {type(exc).__name__} (attempt {attempt + 1} of {self.attempts})")
            if state is not None:
                return state
            if attempt + 1 < self.attempts:
                self.sleep(self.retry_s * (attempt + 1))
        self.say(f"[gate-lock] liveness of pid {ticket.pid} inconclusive after {self.attempts} attempts; keeping its ticket, holder NOT verified as alive or dead")
        return None

    def is_stale(self, ticket: Ticket) -> bool:
        """Stale when the owner is definitively gone, or is alive but its heartbeat is older than ``stale_s``. An UNKNOWN liveness is never
        stale: the ticket is kept, and the caller's bounded wait still ends the wait if it never resolves."""
        state = self._liveness(ticket)
        if state is False:
            return True
        if state is None:
            return False
        return self.clock() - ticket.heartbeat > self.stale_s

    def _prune(self) -> list[Ticket]:
        """Delete stale tickets (never our own) and return the live queue in FIFO order. Raises ``_UnknownError`` / ``MemoryError`` / ``OSError``
        when the queue cannot be read; the caller must then wait without acquiring."""
        live: list[Ticket] = []
        for t in self.tickets():
            if t.name != self._ticket and self.is_stale(t):
                self.say(f"[gate-lock] removing stale ticket {t.name} (pid {t.pid}, label {t.label}, heartbeat {self.clock() - t.heartbeat:.0f}s old)")
                try:
                    self._path(t.name).unlink()
                except Exception:
                    pass
                continue
            live.append(t)
        return live

    # -- acquire / release --------------------------------------------------------------------------------------------------
    def _describe(self, ticket: Ticket) -> str:
        return f"{ticket.label} (pid {ticket.pid}, since {self.clock() - ticket.enqueued:.0f}s, in {ticket.worktree})"

    def acquire(self) -> None:
        """Block until this process is first in the live queue. Raises ``GateLockTimeoutError`` after ``wait_s`` (the ticket is withdrawn first)."""
        try:
            if self.nested():
                return
            self._ticket = self._retry(self._enqueue, "enqueue")
        except _TRANSIENT as exc:
            raise GateLockTimeoutError(
                f"host gate lock could not be queued for '{self.label}' ({type(exc).__name__}: {exc}). "
                "The gate did NOT run and was NOT skipped: retry later."
            ) from None
        if self.start_heartbeat:
            self._start_heartbeat()
        started, last_report = self.clock(), None
        while True:
            waited = self.clock() - started
            acquired, status = self._queue_status()
            if acquired:
                if last_report is not None:
                    self.say(f"[gate-lock] acquired after {self.clock() - started:.0f}s")
                return
            if status == _REQUEUED:
                continue
            if waited >= self.wait_s:
                self.release()
                raise GateLockTimeoutError(
                    f"host gate lock not acquired within {self.wait_s:.0f}s for '{self.label}' ({status}). "
                    "The gate did NOT run and was NOT skipped: retry later, or inspect with `python -m host_gate_lock --status`."
                )
            if last_report is None or self.clock() - last_report >= self.report_s:
                last_report = self.clock()
                self.say(f"[gate-lock] '{self.label}' waiting: {status}, waited {waited:.0f}s of {self.wait_s:.0f}s")
            self.sleep(self.poll_s)

    def _start_heartbeat(self) -> None:
        self._beat_stop = threading.Event()
        threading.Thread(target=self._beat_loop, args=(self._beat_stop,), daemon=True, name="gate-lock-heartbeat").start()

    def _queue_status(self) -> tuple[bool, str]:
        """One look at the queue: ``(True, "")`` when this ticket is the live head, else ``(False, status text)``.

        A ticket that vanished is re-queued and reported as ``_REQUEUED``. A transient read error is reported as an unverified status,
        never as a holder that is alive or dead.
        """
        try:
            queue = self._prune()
            names = [t.name for t in queue]
            if self._ticket not in names:  # our ticket was deleted under us (clock jump / manual cleanup): re-queue, keep waiting
                self._ticket = self._enqueue()
                return False, _REQUEUED
            if names[0] == self._ticket:
                return True, ""
            return False, f"position {names.index(self._ticket)} of {len(queue) - 1} queued, holder {self._describe(queue[0])}"
        except _TRANSIENT as exc:
            # Not acquired, nothing pruned on this error: the queue is unknown, so the holder cannot honestly be named
            return False, f"queue state unreadable this round ({type(exc).__name__}: {exc}), holder NOT verified"

    def _beat_loop(self, stop: threading.Event) -> None:
        while not stop.wait(self.heartbeat_s):
            self.beat()

    def nested(self) -> bool:
        """True when an enclosing wrapper of this very process tree already holds the lock (live head ticket named by the env var)."""
        name = os.environ.get(ENV_TICKET, "")
        if not name:
            return False
        head = next(iter(self._prune()), None)
        return head is not None and head.name == name

    def release(self) -> None:
        """Withdraw the ticket (idempotent)."""
        if self._beat_stop is not None:
            self._beat_stop.set()
            self._beat_stop = None
        if self._ticket is not None:
            try:
                self._path(self._ticket).unlink()
            except OSError:
                pass
            self._ticket = None

    @property
    def ticket_name(self) -> str | None:
        """The held ticket's file name, exported to children as ``AUTOPSIA_GATE_LOCK_TICKET``."""
        return self._ticket

    @contextmanager
    def held(self) -> Iterator[HostGateLock]:
        """``with lock.held():`` - acquire, yield, always release."""
        self.acquire()
        try:
            yield self
        finally:
            self.release()


# -- command line -----------------------------------------------------------------------------------------------------------
def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        import psutil

        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            child.kill()
        parent.kill()
    except Exception:
        proc.kill()


def _status(lock: HostGateLock) -> int:
    queue = lock.tickets()
    if not queue:
        _write(sys.stdout, f"gate lock idle ({lock.lock_dir})")
        return 0
    for i, t in enumerate(queue):
        role = "HOLDER" if i == 0 else f"waiting #{i}"
        stale = " STALE" if lock.is_stale(t) else ""
        _write(sys.stdout, f"{role}{stale}: {lock._describe(t)}, heartbeat {lock.clock() - t.heartbeat:.0f}s ago")
    return 0


@dataclass
class _Options:
    label: str = "gate"
    wait_s: float = WAIT_S
    stale_s: float = STALE_S
    min_headroom_gib: float = 0.0
    status: bool = False


def _set_text(opts: _Options, field_name: str, value: str) -> None:
    setattr(opts, field_name, value)


def _set_float(opts: _Options, field_name: str, value: str) -> None:
    setattr(opts, field_name, float(value))


_VALUE_FLAGS: dict[str, tuple[str, Callable[[_Options, str, str], None]]] = {
    "--label": ("label", _set_text),
    "--wait-s": ("wait_s", _set_float),
    "--stale-s": ("stale_s", _set_float),
    "--min-headroom-gib": ("min_headroom_gib", _set_float),
}


def _parse_options(args: list[str]) -> _Options | None:
    """The options from *args*, or None after reporting a usage error."""
    opts = _Options(wait_s=float(os.environ.get(ENV_WAIT_S, WAIT_S)), stale_s=float(os.environ.get(ENV_STALE_S, STALE_S)))
    it = iter(args)
    for a in it:
        if a == "--status":
            opts.status = True
        elif a in _VALUE_FLAGS:
            field_name, setter = _VALUE_FLAGS[a]
            try:
                setter(opts, field_name, next(it, ""))
            except ValueError:
                _write(sys.stderr, f"host_gate_lock: {a} needs a number or a name, not the value given")
                return None
        else:
            _write(sys.stderr, f"host_gate_lock: unknown argument {a!r}")
            return None
    return opts


def _run_locked(lock: HostGateLock, cmd: list[str], min_headroom_gib: float) -> int:
    """Hold the lock while *cmd* runs, after waiting for commit headroom when asked. The lock is always released."""
    try:
        lock.acquire()
    except GateLockTimeoutError as exc:
        _write(sys.stderr, f"[gate-lock] ERROR: {exc}")
        return EXIT_TIMEOUT
    try:
        if min_headroom_gib > 0:
            # Holding the lock makes this run the only heavy one on the host, but other processes may still hold commit.
            try:
                from .host_load import GIB, HEADROOM_WAIT_S, wait_for_headroom
            except ImportError:  # run as the top-level module of the standalone package, which has no parent package to be relative to
                from host_load import GIB, HEADROOM_WAIT_S, wait_for_headroom  # type: ignore[no-redef,import-not-found,unused-ignore]

            wait_for_headroom(int(min_headroom_gib * GIB), timeout_s=min(lock.wait_s, HEADROOM_WAIT_S))
        env = dict(os.environ)
        if lock.ticket_name:
            env[ENV_TICKET] = lock.ticket_name
        proc = subprocess.Popen(cmd, env=env)
        try:
            return proc.wait()
        except KeyboardInterrupt:
            _kill_tree(proc)
            return 130
    finally:
        lock.release()


def _safe_stdio() -> None:
    """Make the standard streams write an unencodable character as an escape, not raise (stdlib twin of ``py_ci_shared._core.console.safe_stdio``)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")


def main(argv: list[str] | None = None) -> int:
    """Run ``-- cmd...`` while holding the host gate lock; ``--status`` lists the queue. See the module docstring."""
    _safe_stdio()
    args = list(sys.argv[1:] if argv is None else argv)
    cmd: list[str] = []
    if "--" in args:
        split = args.index("--")
        args, cmd = args[:split], args[split + 1 :]
    opts = _parse_options(args)
    if opts is None:
        return 2
    lock = HostGateLock(label=opts.label, wait_s=opts.wait_s, stale_s=opts.stale_s)
    if opts.status:
        return _status(lock)
    if not cmd:
        _write(sys.stderr, "host_gate_lock: no command after `--`")
        return 2
    return _run_locked(lock, cmd, opts.min_headroom_gib)


if __name__ == "__main__":
    raise SystemExit(main())
