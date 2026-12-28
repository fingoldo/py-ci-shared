"""Run several gates over one corpus in step, so that each file is parsed once for all of them and its tree can be dropped right after.

Every gate walks its files in its own loop. Here each gate runs in a greenlet and :func:`paced`, which every ``for parsed in scan`` goes through, hands control to the
gate that is furthest behind. The gates therefore ask for the same file one after another, while the parse cache still holds it. There are no threads: one gate runs at a
time and it is switched only between files. Nothing depends on the order for correctness: a gate that walks in another order parses a file again.

``greenlet`` is optional. Without it the gates run one after another, as they would by themselves.
"""

from __future__ import annotations

import functools
import heapq
import inspect
import itertools
import logging
import os
import traceback
import types
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Optional, TypeVar, cast

try:
    import greenlet
except ImportError:  # optional: without it run_in_step runs the gates one by one
    greenlet = None  # type: ignore[assignment]

_T = TypeVar("_T")
logger = logging.getLogger(__name__)


@dataclass
class Outcome:
    """What one gate of a shared pass returned, or raised."""

    value: Any = None
    error: Optional[BaseException] = None

    def result(self) -> Any:
        """The return value; what the gate raised is raised here."""
        if self.error is not None:
            raise self.error
        return self.value


# One Path object per file while a shared pass runs: every gate lists the corpus itself and keeps the list in its result.
_shared_paths: "dict[str, Any]" = {}


def shared_path(path: "_T") -> "_T":
    """The object every gate of the running pass uses for *path*; *path* itself outside a pass."""
    return _shared_paths.setdefault(str(path), path) if in_step() else path


# What the gates of the running pass would each work out for themselves, such as the files below a folder.
_shared_answers: "dict[Any, Any]" = {}


def once_in_step(key: Any, compute: "Callable[[], _T]") -> "_T":
    """``compute()``, asked once for all gates of the running pass, which must not change it; asked every time outside a pass, where files come and go."""
    if not in_step():
        return compute()
    if key not in _shared_answers:
        _shared_answers[key] = compute()
    return cast("_T", _shared_answers[key])


def in_step() -> bool:
    """Whether the caller is a gate of a running :func:`run_in_step`."""
    return greenlet is not None and hasattr(greenlet.getcurrent(), "enter_loop")


def paced(files: "Iterable[_T]", path_of: "Callable[[_T], Any]" = lambda item: item.path) -> Iterator[_T]:  # type: ignore[attr-defined]
    """Yield *files*; inside :func:`run_in_step`, wait before each one until no other gate is waiting for an earlier path."""
    enter = None if greenlet is None else getattr(greenlet.getcurrent(), "enter_loop", None)
    wait = None if enter is None else enter()
    for item in files:
        if wait is not None:
            wait(os.path.normcase(os.fspath(path_of(item))).split(os.sep))
        yield item


def _run_one(call: Callable[[], Any]) -> Outcome:
    try:
        return Outcome(value=call())
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:  # pytest.fail raises outside Exception; the caller of this gate gets it from Outcome.result
        traceback.clear_frames(exc.__traceback__)  # the locals of a failed gate hold its trees until its test reports
        return Outcome(error=exc)


class _Steps:
    """The gates of one pass that wait for their turn; the one furthest behind goes first."""

    def __init__(self) -> None:
        # (position waited for, arrival, gate). A position is (number of the gate's file loop, path parts), so a gate that starts its second loop waits for the gates
        # still in their first one instead of running the whole corpus alone.
        self._queue: "list[tuple[tuple[int, list[str]], int, Any]]" = []
        self._arrival = itertools.count()
        self._hub = greenlet.getcurrent()

    def start(self, call: "Callable[[], Any]", done: "Callable[[Outcome], None]") -> None:
        """Make *call* a gate of the pass; *done* gets its outcome."""
        gate = greenlet.greenlet(lambda: done(_run_one(call)), parent=self._hub)
        loops = itertools.count(1)

        def enter_loop() -> "Callable[[list[str]], None]":
            number = next(loops)

            def wait_for(parts: "list[str]") -> None:
                position = (number, parts)
                if self._queue and self._queue[0][0] < position:
                    self._wait(position, gate)
                    self._hub.switch()

            return wait_for

        gate.enter_loop, gate.steps = enter_loop, self
        self._wait((0, []), gate)

    def _wait(self, position: "tuple[int, list[str]]", gate: Any) -> None:
        heapq.heappush(self._queue, (position, next(self._arrival), gate))

    def run(self) -> None:
        """Give the gates their turns until every one is over."""
        while self._queue:
            heapq.heappop(self._queue)[2].switch()

    def join(self, calls: "Mapping[str, Callable[[], Any]]") -> "dict[str, Outcome]":
        """Run *calls* as more gates of this pass, for the gate that asks for it, which goes on when all of them are over."""
        gate, outcomes = greenlet.getcurrent(), {}

        def keep(name: str, outcome: Outcome) -> None:
            outcomes[name] = outcome
            if len(outcomes) == len(calls):
                self._wait((0, []), gate)

        for name, call in calls.items():
            self.start(call, functools.partial(keep, name))
        if calls:
            self._hub.switch()
        return outcomes


def run_in_step(calls: Mapping[str, Callable[[], Any]]) -> dict[str, Outcome]:
    """Run every call of *calls* to its end, keeping their file loops in step, and return each one's :class:`Outcome` under its name.

    Called by a gate of a running pass, it adds the calls to that pass."""
    if greenlet is None:
        return {name: _run_one(call) for name, call in calls.items()}
    if in_step():
        outcomes = greenlet.getcurrent().steps.join(calls)
        return {name: outcomes[name] for name in calls}
    outcomes = {}
    steps = _Steps()
    for name, call in calls.items():
        steps.start(call, functools.partial(outcomes.__setitem__, name))
    try:
        steps.run()
    finally:
        _shared_paths.clear()
        _shared_answers.clear()
    return {name: outcomes[name] for name in calls}


def _run_batch(batch: "Mapping[str, Callable[[], Any]]", per_file: "Mapping[str, Callable[[], Any]]") -> "dict[str, Outcome]":
    """Run the calls that have a per-file form over one walk of their files, in step with the others."""
    from .perfile import run_checks  # perfile reads scan, which imports this module

    checks = {name: per_file[name] for name in batch if name in per_file}
    others = {name: call for name, call in batch.items() if name not in per_file}
    if not others:
        return run_checks(checks)
    walk = "the per-file checks"  # no check has this name: they are numbers
    outcomes = run_in_step({walk: lambda: run_checks(checks), **others})
    return {**outcomes.pop(walk).result(), **outcomes}


_passes = [0]


def passes_run() -> int:
    """How many batches of shared checks this process has run."""
    return _passes[0]


_running = [False]


def pass_is_running() -> bool:
    """Whether a shared pass is walking its files now."""
    return _running[0]


class SharedPass:
    """Gates registered up front and run together, in step, the first time any of their results is asked for.

    A test module registers its calls when it is imported, and each test takes its own result, so every gate stays a test of its own::

        checks = SharedPass()
        no_hashes = checks.add(assert_no_array_copy_hash, SRC)

        def test_no_array_copy_hash():
            no_hashes()
    """

    def __init__(self) -> None:
        self._pending: "dict[str, Callable[[], Any]]" = {}
        self._done: "dict[str, Outcome]" = {}
        self._per_file: "dict[str, Callable[[], Any]]" = {}
        self._names = itertools.count()
        self._wanted: "Optional[set[str]]" = None
        self._weight: "dict[str, int]" = {}
        self._part: "dict[str, int]" = {}  # check -> the part of the pass that runs it, when pytest-xdist splits the pass over its workers

    def add(self, call: "Callable[..., _T]", *args: Any, **kwargs: Any) -> "Callable[[], _T]":
        """Register ``call(*args, **kwargs)``; returns a function that gives its result, or raises what it raised.

        A gate that is many checks in one has a ``pass_weight``: called with the same arguments, it says how many, so that :meth:`share_out` makes even parts."""
        name = str(next(self._names))
        weigh = getattr(call, "pass_weight", None)
        self._weight[name] = weigh(*args, **kwargs) if weigh is not None else 1
        self._pending[name] = lambda: call(*args, **kwargs)
        factory = getattr(call, "per_file", None)
        if factory is not None:
            self._per_file[name] = lambda: factory(*args, **kwargs)

        def result() -> "_T":
            if name not in self._done:
                wanted = self._wanted
                if wanted is not None and name not in wanted:
                    logger.warning("no selected test is seen to use this check of the shared pass, so it walks its files alone: %s", getattr(call, "__qualname__", call))
                here = self._part.get(name)
                batch = {
                    key: self._pending.pop(key)
                    for key in list(self._pending)
                    if key == name or ((wanted is None or key in wanted) and self._part.get(key) == here)
                }
                _passes[0] += 1
                _running[0] = wanted is None or name in wanted  # a check that walks alone is no shared pass
                try:
                    self._done.update(_run_batch(batch, self._per_file))
                finally:
                    _running[0] = False
            return cast("_T", self._done[name].result())

        result.shared_pass, result.check_name = self, name  # type: ignore[attr-defined]
        return result

    def keep_selected(self, items: "Iterable[Any]") -> None:
        """Run together only the checks that the selected tests use: call it from ``pytest_collection_modifyitems`` with the items left after selection.

        A test uses a check when it names the module-level handle that :meth:`add` returned, itself or through functions of its own module. A handle inside
        another object counts when the object has its ``shared_pass`` and ``check_name``. A check that no selected test is seen to use still runs when it is
        asked for, over a walk of its own, which is logged.
        """
        uses = self._uses(items)
        self._wanted = {name for _, names in uses for name in names}
        self._warn_of_split_parts(uses)

    def _warn_of_split_parts(self, uses: "list[tuple[Any, set[str]]]") -> None:
        """Say when the tests of one part went to more than one group of xdist: each worker that gets one of the groups runs the whole part again.

        That is what a hook does that gives an ``xdist_group`` to some of them after :meth:`share_out`: xdist joins the names of all groups of a test."""
        groups: "dict[int, dict[str, str]]" = {}
        for item, names in uses:
            if self._part:
                groups.setdefault(self._part[min(names)], {}).setdefault("_".join(sorted(_groups_of(item))), item.nodeid)
        for of_part in groups.values():
            if len(of_part) > 1:
                warnings.warn(
                    "the tests of one part of the shared pass are in several xdist groups, so more than one worker runs the part: "
                    + "; ".join(f"{group} ({nodeid})" for group, nodeid in sorted(of_part.items())),
                    stacklevel=3,
                )

    def share_out(self, items: "Iterable[Any]") -> None:
        """Under ``pytest -n N --dist loadgroup``, cut the pass into N parts, one for each worker; otherwise do nothing.

        Every worker has the whole suite collected, so without this each one that got a test of the pass would run all of the checks. xdist reads the groups of
        the tests in ``pytest_collection_modifyitems``, and ``-k`` and ``-m`` take tests away later in the same hook: call this first and :meth:`keep_selected` last::

            @pytest.hookimpl(hookwrapper=True, tryfirst=True)
            def pytest_collection_modifyitems(items):
                gates.share_out(items)
                yield
                gates.keep_selected(items)
        """
        workers = int(os.environ.get("PYTEST_XDIST_WORKER_COUNT", "1"))
        uses = self._uses(items) if workers > 1 else []
        if uses and getattr(uses[0][0].config.option, "loadgroup", False):
            self._part = _parts([names for _, names in uses], workers, self._weight)
            _keep_together([(item, self._part[min(names)]) for item, names in uses])

    def _uses(self, items: "Iterable[Any]") -> "list[tuple[Any, set[str]]]":
        """The tests that use checks of this pass, each with the names of its checks."""
        uses: "list[tuple[Any, set[str]]]" = []
        for item in items:
            names = {handle.check_name for handle in _globals_reached(getattr(item, "function", None), getattr(item, "module", None)) if self._is_handle(handle)}
            if names:
                uses.append((item, names))
        return uses

    def _is_handle(self, value: Any) -> bool:
        return getattr(value, "shared_pass", None) is self and hasattr(value, "check_name")


def _globals_reached(function: Any, module: Any) -> "Iterator[Any]":
    """The values of the globals that *function* names, and those named by the functions it reaches in *module* or in another module of the same folder."""
    folder = getattr(module, "__name__", "").rpartition(".")[0]
    pending, seen = [function], set()
    while pending:
        current = inspect.unwrap(pending.pop())
        names = getattr(current, "__globals__", {})
        codes = [getattr(current, "__code__", None)]
        for code in codes:  # grows while it is read: a comprehension or a nested function is a code object among the constants of its owner
            if code is None:
                continue
            codes.extend(constant for constant in code.co_consts if isinstance(constant, types.CodeType))
            for name in code.co_names:
                value = names.get(name)
                if value is None or id(value) in seen:
                    continue
                seen.add(id(value))
                yield value
                home = getattr(value, "__module__", None) or ""
                if callable(value) and (home == getattr(module, "__name__", "") or (folder and home.rpartition(".")[0] == folder)):
                    pending.append(value)


def _parts(together: "list[set[str]]", count: int, weight: "Mapping[str, int]") -> "dict[str, int]":
    """The number of a part, below *count*, for every check: about the same weight (1 when it is not in *weight*) in each, and the checks of one test (an entry of *together*) in the same one."""
    clusters: "list[set[str]]" = []
    for names in together:
        joined = set(names).union(*(cluster for cluster in clusters if cluster & names))
        clusters = [cluster for cluster in clusters if not cluster & names] + [joined]
    parts: "list[set[str]]" = [set() for _ in range(count)]

    def heavy(names: "set[str]") -> int:
        return sum(weight.get(name, 1) for name in names)

    for cluster in sorted(clusters, key=lambda cluster: (-heavy(cluster), min(cluster))):
        min(parts, key=heavy).update(cluster)
    return {name: number for number, part in enumerate(parts) for name in part}


def _keep_together(items: "list[tuple[Any, int]]") -> None:
    """Give the tests of one part of the pass the same ``xdist_group``. A group that one of them already has is the group of them all: xdist joins the names."""
    groups: "dict[int, set[str]]" = {}
    for item, part in items:
        groups.setdefault(part, set()).update(_groups_of(item))
    for item, part in items:
        for group in sorted(groups[part]) or [f"shared-pass-{part}"]:
            item.add_marker(_xdist_group(group))


def _groups_of(item: Any) -> "set[str]":
    """The names of the xdist groups that a test has."""
    return {str(mark.args[0] if mark.args else mark.kwargs.get("name", "default")) for mark in item.iter_markers("xdist_group")}


def _xdist_group(name: str) -> Any:
    """``pytest.mark.xdist_group(name)``; pytest is imported here because the gates themselves run without it."""
    import pytest

    return pytest.mark.xdist_group(name)
