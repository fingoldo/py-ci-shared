"""Live load of this machine: how much Windows commit is still free, and how many cores are busy.

WHY. The limit that kills heavy processes on Windows is the commit limit (RAM plus page file), not free physical RAM. Every process
reserves commit for its whole address space, so several concurrent test runs exhaust it while ``psutil`` still reports tens of GB free.
A one-off snapshot of free RAM therefore sizes a run wrongly, and the failure then looks like a crash of the editor
(``STATUS_STACK_BUFFER_OVERRUN``, exit code 3221226505) rather than an out-of-memory error. The readings here are taken when a run
starts, not once per session.

HOW. Commit is read from ``GetPerformanceInfo`` on Windows and from ``/proc/meminfo`` on Linux, with a ``psutil`` estimate elsewhere.
The CPU reading is a short sample of ``psutil.cpu_percent``. Each reader is a plain function so the planning logic can be tested with
injected numbers and no real machine.
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

__all__ = ["HEADROOM_WAIT_S", "MIN_GAIN_BYTES", "STALL_S", "CommitReading", "cpu_busy_cores", "read_commit", "wait_for_headroom"]

GIB = 1024**3
#: The longest a heavy run waits for commit headroom before it runs anyway and says so: a gate must not hang for hours on a busy host.
HEADROOM_WAIT_S = 600.0
#: Without growth of the free commit by MIN_GAIN_BYTES for STALL_S seconds the wait for headroom ends early: other processes hold that memory and it does not come back by waiting.
STALL_S = 90.0
MIN_GAIN_BYTES = 256 * 1024 * 1024


@dataclass(frozen=True)
class CommitReading:
    """The commit state at one instant: the limit (RAM plus page file) and how much of it is in use."""

    limit_bytes: int
    committed_bytes: int

    @property
    def headroom_bytes(self) -> int:
        """Commit still available before the next allocation fails."""
        return max(self.limit_bytes - self.committed_bytes, 0)


def read_commit() -> Optional[CommitReading]:
    """The current commit state, or None when no reader works on this platform (the caller then stays serial)."""
    try:
        if sys.platform == "win32":
            return _read_commit_windows()
        if sys.platform.startswith("linux"):
            return _read_commit_linux()
        return _read_commit_psutil()
    except (OSError, ValueError, ImportError, AttributeError) as exc:
        logger.warning("commit reading unavailable (%s: %s); the run is planned without it", type(exc).__name__, exc)
        return None


def _read_commit_windows() -> CommitReading:
    import ctypes
    from ctypes import wintypes

    class PerformanceInformation(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("CommitTotal", ctypes.c_size_t),
            ("CommitLimit", ctypes.c_size_t),
            ("CommitPeak", ctypes.c_size_t),
            ("PhysicalTotal", ctypes.c_size_t),
            ("PhysicalAvailable", ctypes.c_size_t),
            ("SystemCache", ctypes.c_size_t),
            ("KernelTotal", ctypes.c_size_t),
            ("KernelPaged", ctypes.c_size_t),
            ("KernelNonpaged", ctypes.c_size_t),
            ("PageSize", ctypes.c_size_t),
            ("HandleCount", wintypes.DWORD),
            ("ProcessCount", wintypes.DWORD),
            ("ThreadCount", wintypes.DWORD),
        ]

    info = PerformanceInformation()
    info.cb = ctypes.sizeof(info)
    if not ctypes.WinDLL("psapi").GetPerformanceInfo(ctypes.byref(info), info.cb):  # type: ignore[attr-defined,unused-ignore]  # WinDLL exists only in the Windows ctypes stubs
        raise OSError("GetPerformanceInfo failed")
    page = int(info.PageSize)
    return CommitReading(limit_bytes=int(info.CommitLimit) * page, committed_bytes=int(info.CommitTotal) * page)


def _read_commit_linux() -> CommitReading:
    fields: dict[str, int] = {}
    with open("/proc/meminfo", encoding="ascii") as handle:
        for line in handle:
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts:
                fields[key] = int(parts[0]) * 1024
    # CommitLimit and Committed_AS are Linux's own commit accounting, the same notion as Windows commit.
    return CommitReading(limit_bytes=fields["CommitLimit"], committed_bytes=fields["Committed_AS"])


def _read_commit_psutil() -> CommitReading:
    import psutil

    memory = psutil.virtual_memory()
    swap = psutil.swap_memory()
    return CommitReading(limit_bytes=int(memory.total + swap.total), committed_bytes=int(memory.total - memory.available + swap.used))


def cpu_busy_cores(physical_cores: int, interval_s: float = 0.5) -> float:
    """How many physical cores are busy right now, sampled over *interval_s*. Zero when psutil is absent."""
    try:
        import psutil  # optional-import-ok: a load reading; without it the run assumes an idle CPU
    except ImportError:
        return 0.0
    percent = float(psutil.cpu_percent(interval=interval_s))
    return max(0.0, min(percent / 100.0, 1.0)) * max(physical_cores, 0)


def wait_for_headroom(
    min_bytes: int,
    timeout_s: float,
    *,
    poll_s: float = 5.0,
    reader: Callable[[], Optional[CommitReading]] = read_commit,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    cap_fraction_of_limit: float = 0.5,
    stall_s: float = STALL_S,
    min_gain_bytes: int = MIN_GAIN_BYTES,
) -> bool:
    """Block until at least *min_bytes* of commit is free, or *timeout_s* passes, or the headroom stops growing. True when the headroom was reached.

    The wait ends early (False, and a warning) when the free commit has not grown by *min_gain_bytes* for *stall_s* seconds: memory that other processes hold does not come back by waiting, and a
    gate that waits the whole *timeout_s* on every run (five gates of a push, ten minutes each) only delays the work it is serialised to protect. The lock still keeps the heavy gates one at a time.

    The requirement is capped at *cap_fraction_of_limit* of the commit limit, so a fixed request such as 30 GiB cannot be unreachable on
    a machine whose whole limit is smaller: a 16 GiB box then needs at most half of its own limit, not a number it can never have.
    A platform with no reader returns True at once: the gate then has nothing to wait for, and it does not block the run.
    """
    started = clock()
    last_note = None
    best = -1
    progress_at = started
    while True:
        reading = reader()
        if reading is None:
            return True
        needed = min(min_bytes, int(reading.limit_bytes * cap_fraction_of_limit))
        if reading.headroom_bytes >= needed:
            return True
        waited = clock() - started
        if best < 0 or reading.headroom_bytes >= best + min_gain_bytes:
            best, progress_at = reading.headroom_bytes, clock()
        elif clock() - progress_at >= stall_s:
            logger.warning(
                "commit headroom %.1f GiB (the run asks for %.1f GiB) has not grown for %.0f s: waiting longer does not help, running anyway",
                reading.headroom_bytes / GIB,
                needed / GIB,
                clock() - progress_at,
            )
            return False
        if waited >= timeout_s:
            logger.warning(
                "commit headroom %.1f GiB is below the %.1f GiB this run needs after %.0f s; running anyway",
                reading.headroom_bytes / GIB,
                needed / GIB,
                waited,
            )
            return False
        if last_note is None or waited - last_note >= 60:
            last_note = waited
            logger.info("waiting for commit headroom: %.1f GiB free, %.1f GiB needed", reading.headroom_bytes / GIB, needed / GIB)
        sleep(poll_s)
