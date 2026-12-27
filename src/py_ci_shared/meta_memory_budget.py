"""Budgets for every meta-test: of memory, and of files parsed outside the shared pass. The test that needs more fails and is named.

A static rule cannot see every way of holding a corpus (a list of trees, a module-level cache), so this measures. In the ``conftest.py`` of the meta-tests::

    from py_ci_shared.meta_memory_budget import memory_budget_fixture, parse_budget_fixture

    meta_memory_budget = memory_budget_fixture(limit_mb=256, shared_pass_limit_mb=1024)
    meta_parse_budget = parse_budget_fixture(limit=20)

The parse budget counts the files that this package really parses while a test and its fixtures run, whichever gate asks for them. Files that the parse cache answers
for and files parsed by a shared pass are free. ``@pytest.mark.parse_budget(n)`` gives one test its own limit.

What counts for the memory budget is how far the process's private bytes (the resident size where the system reports no private ones) rose above their value at the start of the test. The test
that happens to start a shared pass pays for every check of it, so it gets *shared_pass_limit_mb*. ``@pytest.mark.memory_budget(mb)`` gives one test its own limit.
Needs ``psutil``.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Optional

import pytest

from ._core import lockstep, source

__all__ = ["PeakSampler", "memory_budget_fixture", "over_budget", "over_parse_budget", "parse_budget_fixture"]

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


def over_parse_budget(parsed: "list[str]", limit: int, what: str) -> Optional[str]:
    """The message for *what* (a test, or the collection) that parsed the files *parsed* outside a shared pass, or ``None`` within *limit*."""
    if len(parsed) <= limit:
        return None
    return (
        f"{what} parsed {len(parsed)} files outside the shared pass, over the budget of {limit} (first: {', '.join(parsed[:3])}). Register the gate with "
        "SharedPass.add and give it a per-file form, so that the files are parsed once for all gates; a test that has to parse more says how many with "
        "@pytest.mark.parse_budget(n)."
    )


def parse_budget_fixture(limit: int) -> Any:
    """The autouse fixture that fails a test which parses more than *limit* files outside a shared pass."""
    parsed: "dict[str, list[str]]" = {}  # the files of each running test, those of its module and session fixtures too; of the collection under ""

    def note(path: Path) -> None:
        if not lockstep.pass_is_running():
            parsed.setdefault(_running_test(), []).append(str(path))

    source._on_parse.append(note)

    @pytest.fixture(autouse=True)
    def meta_parse_budget(request: "pytest.FixtureRequest") -> "Iterator[None]":
        collected = over_parse_budget(parsed.pop("", []), limit, "importing the test modules")
        yield
        marker = request.node.get_closest_marker("parse_budget")
        own = over_parse_budget(parsed.pop(_running_test(), []), int(marker.args[0]) if marker is not None else limit, request.node.nodeid)
        message = "\n".join(text for text in (collected, own) if text is not None)
        if message:
            pytest.fail(message, pytrace=False)

    return meta_parse_budget


def _running_test() -> str:
    """The id of the test whose setup, call or teardown is running, ``""`` outside of one."""
    return os.environ.get("PYTEST_CURRENT_TEST", "").rpartition(" (")[0]
