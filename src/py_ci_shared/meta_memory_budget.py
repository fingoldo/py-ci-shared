"""Budgets for every meta-test: of memory, of files parsed outside the shared pass, of files that one line of code asks the disk about, and of checks that see every
file again in every run. The test that needs more fails and is named.

A static rule cannot see every way of holding a corpus (a list of trees, a module-level cache), so this measures. In the ``conftest.py`` of the meta-tests::

    from py_ci_shared.meta_memory_budget import disk_budget_fixture, memory_budget_fixture, parse_budget_fixture, remembered_checks_fixture

    meta_memory_budget = memory_budget_fixture(limit_mb=256, shared_pass_limit_mb=1024)
    meta_parse_budget = parse_budget_fixture(limit=20)
    meta_disk_budget = disk_budget_fixture(REPO_ROOT)
    meta_remembered_checks = remembered_checks_fixture()

The parse budget counts the files that this package really parses while a test and its fixtures run, whichever gate asks for them. Files that the parse cache answers
for and files parsed by a shared pass are free. ``@pytest.mark.parse_budget(n)`` gives one test its own limit.

The disk budget finds ``path.is_file()`` or ``open(path)`` in a loop over the repository: a line outside the core of this package that asks about more files than the
limit, or opens them. Each such line costs a slow disk a seek for every file in every run, where a listing of each folder answers for all of them. It holds in the
shared pass and outside, with a cold cache and a warm one: what a remembered visit reads is free, for the next run does not read it. ``@pytest.mark.disk_budget(n)`` gives one test its own limit.

The last one fails the test that ran the shared pass when a check of it cannot be remembered from run to run, and says where the check is made and why: its visit reads a
second file, or takes from an ``lru_cache`` what was read from one before the walk. Such a check parses every file in every run, however few of them changed. Work out
before the walk what comes from other files, and let the visit hold only that. *allowed* names a place (the end of ``file``) with the reason why it has to be so.

What counts for the memory budget is how far the process's private bytes (the resident size where the system reports no private ones) rose above their value at the start of the test. The test
that happens to start a shared pass pays for every check of it, so it gets *shared_pass_limit_mb*. ``@pytest.mark.memory_budget(mb)`` gives one test its own limit.
Needs ``psutil``.
"""

from __future__ import annotations

import functools
import os
import sys
import sysconfig
import threading
from collections.abc import Callable, Generator, Iterator, Mapping
from pathlib import Path
from typing import Any, Optional

import pytest

from ._core import lockstep, source, visit_cache
from ._core.paths import os_functions, replace_function

__all__ = [
    "DiskBudget",
    "DiskQuestions",
    "MemoryBudget",
    "ParseBudget",
    "PeakSampler",
    "RememberedChecks",
    "disk_budget_fixture",
    "memory_budget_fixture",
    "over_budget",
    "over_disk_budget",
    "over_parse_budget",
    "parse_budget_fixture",
    "remembered_checks_fixture",
]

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


class _Budget:
    """A limit that holds for one test at a time: :meth:`around` goes over its setup, call and teardown, and says what was wrong."""

    def around(self, item: Any) -> "Generator[None, None, Optional[str]]":
        raise NotImplementedError

    def fixture(self, name: str) -> Any:
        """The autouse fixture *name*, which fails the test with what :meth:`around` says."""

        def budget(request: "pytest.FixtureRequest") -> "Iterator[None]":
            message = yield from self.around(request.node)
            if message:
                pytest.fail(message, pytrace=False)

        budget.__name__ = name
        return pytest.fixture(autouse=True, name=name)(budget)


class MemoryBudget(_Budget):
    """How far the memory of the process may grow in one test."""

    def __init__(self, limit_mb: float, shared_pass_limit_mb: Optional[float] = None) -> None:
        self._limit, self._pass_limit = limit_mb, shared_pass_limit_mb

    def around(self, item: Any) -> "Generator[None, None, Optional[str]]":
        import psutil

        process = psutil.Process()
        passes = lockstep.passes_run()
        with PeakSampler(lambda: _private_bytes(process)) as sampler:
            yield
        marker = item.get_closest_marker("memory_budget")
        limit = self._limit
        if marker is not None:
            limit = float(marker.args[0])
        elif self._pass_limit is not None and lockstep.passes_run() > passes:
            limit = self._pass_limit
        return over_budget(sampler.grown, limit, item.nodeid)


def memory_budget_fixture(limit_mb: float, shared_pass_limit_mb: Optional[float] = None) -> Any:
    """The autouse fixture that fails a test whose memory growth passes its budget."""
    return MemoryBudget(limit_mb, shared_pass_limit_mb).fixture("meta_memory_budget")


def over_parse_budget(parsed: "list[str]", limit: int, what: str) -> Optional[str]:
    """The message for *what* (a test, or the collection) that parsed the files *parsed* outside a shared pass, or ``None`` within *limit*."""
    if len(parsed) <= limit:
        return None
    return (
        f"{what} parsed {len(parsed)} files outside the shared pass, over the budget of {limit} (first: {', '.join(parsed[:3])}). Register the gate with "
        "SharedPass.add and give it a per-file form, so that the files are parsed once for all gates; a test that has to parse more says how many with "
        "@pytest.mark.parse_budget(n)."
    )


class ParseBudget(_Budget):
    """How many files one test may parse outside a shared pass."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._parsed: "dict[str, list[str]]" = {}  # the files of each running test, those of its module and session fixtures too; of the collection under ""
        source._on_parse.append(self._note)

    def _note(self, path: Path) -> None:
        if not lockstep.pass_is_running():
            self._parsed.setdefault(_running_test(), []).append(str(path))

    def around(self, item: Any) -> "Generator[None, None, Optional[str]]":
        collected = over_parse_budget(self._parsed.pop("", []), self._limit, "importing the test modules")
        yield
        marker = item.get_closest_marker("parse_budget")
        own = over_parse_budget(self._parsed.pop(_running_test(), []), int(marker.args[0]) if marker is not None else self._limit, item.nodeid)
        return "\n".join(text for text in (collected, own) if text is not None)


def parse_budget_fixture(limit: int) -> Any:
    """The autouse fixture that fails a test which parses more than *limit* files outside a shared pass."""
    return ParseBudget(limit).fixture("meta_parse_budget")


_QUESTIONS = ("stat", "lstat", "access")
_PATH_QUESTIONS = ("exists", "isfile", "isdir", "islink", "getsize", "getmtime")


def _folder(path: str) -> str:
    return os.path.normcase(os.path.join(path, ""))


_PACKAGE = _folder(os.path.dirname(os.path.abspath(__file__)))
_CORE = _PACKAGE + _folder("_core")
_LIBRARY = tuple({_folder(sysconfig.get_path(name)) for name in ("stdlib", "purelib", "platlib")})


class DiskQuestions:
    """For each line of code outside the core of this package: the files below *root* that it opened or asked the disk about while :attr:`noting`."""

    def __init__(self, root: "str | os.PathLike[str]") -> None:
        self._root = _folder(os.path.abspath(root))
        self.noting = False
        self.files: "dict[str, set[str]]" = {}
        for owner, name in [*os_functions(_QUESTIONS), *((os.path, name) for name in _PATH_QUESTIONS)]:
            replace_function(owner, name, self._noted(getattr(owner, name)))
        sys.addaudithook(lambda event, args: self._note(args[0]) if self.noting and event == "open" else None)

    def _noted(self, real: "Callable[..., Any]") -> "Callable[..., Any]":
        @functools.wraps(real)
        def asked(*args: Any, **kwargs: Any) -> Any:
            if self.noting and args:
                self._note(args[0])
            return real(*args, **kwargs)

        return asked

    def _note(self, path: Any) -> None:
        if not isinstance(path, (str, os.PathLike)) or visit_cache.visit_is_running():
            return
        name = os.path.normcase(os.path.abspath(path))
        if name.startswith(self._root) and not name.endswith(".pyc"):
            line = _asking_line()
            if line is not None:
                self.files.setdefault(line, set()).add(name)


#: The functions of the standard library that list folders, which is what the budget asks for: they look at each folder on the way.
_LISTING_FUNCTIONS = frozenset({"walk", "_walk", "glob", "rglob", "iglob", "_glob1", "_glob2", "_iterdir", "_rlistdir", "_select_from", "_iterate_directories", "_select_recursive", "iterdir", "select_recursive", "rmtree"})


def _asking_line() -> Optional[str]:
    """``file:line`` of the code that asks, None when that is a library or the core of this package, which asks once for everybody."""
    frame = sys._getframe(2)
    while frame is not None:
        written = frame.f_code.co_filename
        file = os.path.normcase(written)
        if file.startswith("<"):  # the interpreter's own modules, ``os`` among them, or generated code
            if frame.f_code.co_name in _LISTING_FUNCTIONS:
                return None
        elif file != _THIS_FILE:
            if file.startswith(_CORE):
                return None
            if file.startswith(_PACKAGE) or not file.startswith(_LIBRARY):
                return f"{written}:{frame.f_lineno}"
            if "site-packages" in file or frame.f_code.co_name in _LISTING_FUNCTIONS:
                return None
        frame = frame.f_back  # type: ignore[assignment]
    return None


_THIS_FILE = os.path.normcase(os.path.abspath(__file__))


def over_disk_budget(files: "dict[str, set[str]]", limit: int, test: str) -> Optional[str]:
    """The message for *test* when a line of *files* asked about more than *limit* of them, or ``None``."""
    over = sorted(((len(asked), line) for line, asked in files.items() if len(asked) > limit), reverse=True)
    if not over:
        return None
    lines = "\n".join(f"  {line}: {count} files" for count, line in over)
    return (
        f"{test} asks the disk about more than {limit} files one by one:\n{lines}\nList each folder once instead: iter_files() for a corpus, files_there() or Listing of "
        "py_ci_shared._core.folders for what is there and how big it is; read files in the visit of a FileCheck. A test that has to ask says how often with "
        "@pytest.mark.disk_budget(n)."
    )


class DiskBudget(_Budget):
    """About how many files below *root* one line of code may ask the disk in one test."""

    def __init__(self, root: "str | os.PathLike[str]", limit: int = 100) -> None:
        self._questions, self._limit = DiskQuestions(root), limit

    def around(self, item: Any) -> "Generator[None, None, Optional[str]]":
        questions = self._questions
        questions.files, questions.noting = {}, visit_cache.cache_enabled()  # without the cache every visit reads its file in every run
        try:
            yield
        finally:
            questions.noting = False
        marker = item.get_closest_marker("disk_budget")
        return over_disk_budget(questions.files, int(marker.args[0]) if marker is not None else self._limit, item.nodeid)


def disk_budget_fixture(root: "str | os.PathLike[str]", limit: int = 100) -> Any:
    """The autouse fixture that fails a test in which one line of code asks the disk about more than *limit* files below *root*."""
    return DiskBudget(root, limit).fixture("meta_disk_budget")


class RememberedChecks(_Budget):
    """No walk over at least *min_files* files has a check that sees each of them again in every run."""

    def __init__(self, allowed: "Optional[Mapping[str, str]]" = None, min_files: int = 100) -> None:
        self._refused: "list[tuple[str, str]]" = []
        self._exempt = tuple(name.replace("\\", "/") for name in allowed or {})
        self._min_files = min_files
        visit_cache.on_refused.append(self._note)

    def _note(self, place: str, why: str, files: int) -> None:
        if files >= self._min_files and not place.replace("\\", "/").rpartition(":")[0].endswith(self._exempt):
            self._refused.append((place, why))

    def around(self, item: Any) -> "Generator[None, None, Optional[str]]":
        self._refused.clear()
        yield
        if not self._refused:
            return None
        lines = "\n".join(f"  {place}: {why}" for place, why in sorted(set(self._refused)))
        return f"{item.nodeid} ran checks that see every file again in every run:\n{lines}\nWork out before the walk what comes from other files."


def remembered_checks_fixture(allowed: "Optional[Mapping[str, str]]" = None, min_files: int = 100) -> Any:
    """The autouse fixture that fails a test whose walk over at least *min_files* files had a check that sees each of them again in every run.

    *allowed* is ``{end of the path of the file that makes the check: reason}``."""
    return RememberedChecks(allowed, min_files).fixture("meta_remembered_checks")


def _running_test() -> str:
    """The id of the test whose setup, call or teardown is running, ``""`` outside of one."""
    return os.environ.get("PYTEST_CURRENT_TEST", "").rpartition(" (")[0]
