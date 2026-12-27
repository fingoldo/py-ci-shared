"""A memory budget for every meta-test: the one that needs more than it fails and is named.

A static rule cannot see every way of holding a corpus (a list of trees, a module-level cache), so this measures. In the ``conftest.py`` of the meta-tests::

    from py_ci_shared.meta_memory_budget import memory_budget_fixture

    meta_memory_budget = memory_budget_fixture(limit_mb=256, shared_pass_limit_mb=1024)

What counts is how far the process's private bytes (the resident size where the system reports no private ones) rose above their value at the start of the test. The test
that happens to start a shared pass pays for every check of it, so it gets *shared_pass_limit_mb*. ``@pytest.mark.memory_budget(mb)`` gives one test its own limit.
Needs ``psutil``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from typing import Any, Optional

import pytest

from ._core import lockstep

_SAMPLE_SECONDS = 0.05


def _private_bytes(process: Any) -> int:
    info = process.memory_info()
    return int(getattr(info, "private", info.rss))


class PeakSampler:
    """The highest value of *read* between entering and leaving, sampled from a thread, above the value at entry."""

    def __init__(self, read: "Callable[[], int]") -> None:
        self._read = read
        self._stop = threading.Event()
        self._start = self._peak = 0
        self.grown = 0

    def __enter__(self) -> "PeakSampler":
        self._start = self._peak = self._read()
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()
        return self

    def _watch(self) -> None:
        while not self._stop.wait(_SAMPLE_SECONDS):
            self._peak = max(self._peak, self._read())

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join()
        self.grown = max(self._peak, self._read()) - self._start


def over_budget(grown: int, limit_mb: float, test: str) -> Optional[str]:
    """The message for a test that grew *grown* bytes against *limit_mb*, or ``None`` within it."""
    used = grown / 2**20
    if used <= limit_mb:
        return None
    return (
        f"{test} raised the process's memory by {used:.0f} MB, over its budget of {limit_mb:.0f} MB. Read the corpus as a FileCheck of the shared pass "
        "and keep facts, not trees; a test that has to hold more says how much with @pytest.mark.memory_budget(mb)."
    )


def memory_budget_fixture(limit_mb: float, shared_pass_limit_mb: Optional[float] = None) -> Any:
    """The autouse fixture that fails a test whose memory growth passes its budget."""

    @pytest.fixture(autouse=True)
    def meta_memory_budget(request: "pytest.FixtureRequest") -> "Iterator[None]":
        import psutil

        process = psutil.Process()
        passes = lockstep.passes_run()
        with PeakSampler(lambda: _private_bytes(process)) as sampler:
            yield
        marker = request.node.get_closest_marker("memory_budget")
        limit = limit_mb
        if marker is not None:
            limit = float(marker.args[0])
        elif shared_pass_limit_mb is not None and lockstep.passes_run() > passes:
            limit = shared_pass_limit_mb
        message = over_budget(sampler.grown, limit, request.node.nodeid)
        if message is not None:
            pytest.fail(message, pytrace=False)

    return meta_memory_budget
