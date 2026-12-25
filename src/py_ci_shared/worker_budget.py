"""How many test or scan workers this machine can spare right now.

A fixed ``-n 2`` is wrong on a machine another job is already saturating, and ``-n auto`` is wrong on one shared
with other sessions. The budget is a share of the *free* physical cores: a core counts as free in proportion to the
CPU that is idle, and hyperthreads do not count, because a second logical core on a busy physical core gives almost
no extra throughput for CPU-bound work.

``psutil`` is optional. Without it the budget falls back to half of the physical cores, measured as if idle, so a
checkout without ``psutil`` still gets a sensible value and never fewer than one worker.
"""

from __future__ import annotations
from ._core.console import write_text
from ._core.env_values import env_number

import argparse
import logging
import math
import os

__all__ = ["ENV_OVERRIDE", "RAM_PER_WORKER_BYTES", "available_workers", "main", "worker_count_by_memory", "worker_count_from"]

logger = logging.getLogger(__name__)

ENV_OVERRIDE = "PY_CI_WORKERS"
#: Free memory a worker needs. A worker loads the package under test with its numeric and GPU libraries (torch alone maps several GB of DLLs), so
#: a worker that starts on a machine with less than this free starts paging, and the DLL loads of the next worker fail with a misleading error.
RAM_PER_WORKER_BYTES = 4 * 2**30


def worker_count_from(physical_cores: int, busy_percent: float, share: float = 0.5) -> int:
    """The worker count for ``physical_cores`` of which ``busy_percent`` is in use: ``share`` of the free ones, never below one.

    The share is rounded half up, not truncated: truncation turned 1.65 free-core-shares into one worker on a 4-core machine that was
    17.5% busy, which is the case this budget exists for. Pure, so the arithmetic is testable without a live machine. ``busy_percent``
    is clamped to [0, 100].
    """
    if physical_cores < 1:
        return 1
    busy = min(100.0, max(0.0, busy_percent))
    free = physical_cores * (100.0 - busy) / 100.0
    return max(1, int(free * share + 0.5))


def _physical_cores() -> int:
    try:
        import psutil  # type: ignore[import-not-found]

        cores = psutil.cpu_count(logical=False)
        if cores:
            return int(cores)
    except ImportError:
        pass
    logical = os.cpu_count() or 2
    return max(1, logical // 2)


def _busy_percent(interval: float) -> float:
    try:
        import psutil  # type: ignore[import-not-found]

        return float(psutil.cpu_percent(interval=interval))
    except ImportError as exc:
        logger.debug("psutil is not installed, busy percent is 0: %s", type(exc).__name__)
        return 0.0


def worker_count_by_memory(workers: int, free_bytes: "int | None", per_worker_bytes: int = RAM_PER_WORKER_BYTES) -> int:
    """*workers* capped so each has *per_worker_bytes* of free memory, never below one. ``free_bytes=None`` (no measurement) leaves the count as it is.

    Pure, so the cap is testable without a live machine.
    """
    if free_bytes is None or per_worker_bytes <= 0:
        return max(1, workers)
    return max(1, min(workers, int(free_bytes // per_worker_bytes)))


def _free_memory_bytes() -> "int | None":
    try:
        import psutil  # type: ignore[import-not-found]

        return int(psutil.virtual_memory().available)
    except ImportError as exc:
        logger.debug("psutil is not installed, free memory is not measured: %s", type(exc).__name__)
        return None


def available_workers(share: float = 0.5, sample_seconds: float = 0.5, ram_per_worker_bytes: int = RAM_PER_WORKER_BYTES) -> int:
    """The worker count to use now, honouring the ``PY_CI_WORKERS`` override when it is set to a positive integer.

    The CPU share gives the first count; it is then capped so each worker has *ram_per_worker_bytes* of free memory (a repository sets its own
    figure: a suite that loads little needs less than the default), never below one.
    Samples the CPU for ``sample_seconds``, so call it once per run, not once per test.
    """
    override = env_number(ENV_OVERRIDE, int, least=1, instead="the count is measured")
    if override is not None:
        return override
    by_cpu = worker_count_from(_physical_cores(), _busy_percent(sample_seconds), share)
    return worker_count_by_memory(by_cpu, _free_memory_bytes(), ram_per_worker_bytes)


def _share(text: str) -> float:
    share = float(text)
    if not (math.isfinite(share) and share > 0):
        raise argparse.ArgumentTypeError(f"{text} is no share of the free cores: give a number above 0")
    return share


def main(argv: list[str] | None = None) -> int:
    """Print the worker count for this machine, for use in shell commands and hook entries."""
    parser = argparse.ArgumentParser(prog="python -m py_ci_shared.worker_budget", description="Print how many workers this machine can spare now.")
    parser.add_argument("share", nargs="?", type=_share, default=0.5, help="the share of the free physical cores to use (default: 0.5)")
    write_text(str(available_workers(parser.parse_args(argv).share)) + "\n")
    return 0


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
