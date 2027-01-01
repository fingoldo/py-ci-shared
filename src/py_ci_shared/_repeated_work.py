"""Work that a gate of a repository does twice, seen while its tests run: the fifth budget of :mod:`py_ci_shared.meta_memory_budget`.

A function that is called again with what it was given before works out what is known already: a memo beside the caller is the remedy. The watch is on the functions
of the gates alone (``sys.monitoring``, Python 3.12 and later; an older one watches nothing), and lets go of a function after :data:`_ENOUGH` calls, so that it costs
a run next to nothing. What counts is the share of the time since the watch began, which a busy machine changes little, and at least :data:`_LEAST_SECONDS`.
"""

from __future__ import annotations

import linecache
import logging
import os
import sys
import time
import types
import weakref
from collections.abc import Generator, Iterable, Iterator
from pathlib import PurePath
from types import CodeType, FrameType
from typing import Any, Optional

from ._core.markers import has_marker
from ._core.perfile import visited_file

__all__ = ["CallWatch", "codes_of"]

logger = logging.getLogger(__name__)

#: ``# repeats-ok: <reason>`` at the function.
MARKER = "repeats-ok"
_ENOUGH = 20_000  # calls of one function
_LEAST_SECONDS = 0.25
_MOST = 0.08  # of the time, what one function may do again
_PLAIN = (str, bytes, int, float, bool, type(None))
_LARGEST = 1_000  # items: to compare a larger collection costs more than most functions
_TOOLS = (4, 3)  # ids that sys.monitoring leaves to anyone
_GENERATES = 0x20 | 0x80 | 0x200  # CO_GENERATOR, CO_COROUTINE, CO_ASYNC_GENERATOR: these return at each yield


class _NotComparableError(Exception):
    """An argument that cannot be told from that of another call."""


def codes_of(module: Any) -> "Iterator[CodeType]":
    """The code of each function that *module* defines, the inner ones too, but not of its tests."""
    file = getattr(module, "__file__", None)
    pending: "list[Any]" = [value for name, value in vars(module).items() if not name.startswith("test")]
    seen: "set[int]" = set()
    while pending:
        value = pending.pop()
        if id(value) in seen:
            continue
        seen.add(id(value))
        if isinstance(value, type):
            if value.__module__ == module.__name__:
                pending.extend(vars(value).values())
        elif isinstance(value, CodeType):
            if value.co_filename == file:
                if not value.co_flags & _GENERATES and not value.co_name.startswith("<"):
                    yield value
                pending.extend(value.co_consts)
        else:
            value = getattr(value, "__wrapped__", None) or getattr(value, "__func__", None) or getattr(value, "fget", None) or value
            code = getattr(value, "__code__", None)
            if isinstance(code, CodeType):
                pending.append(code)
            elif isinstance(value, types.FunctionType):
                pending.append(value)


def _is_accepted(code: CodeType) -> bool:
    return has_marker([line.rstrip("\n") for line in linecache.getlines(code.co_filename)], MARKER, code.co_firstlineno)


class _Function:
    """What is known of one watched function."""

    __slots__ = ("again", "calls", "seen", "times", "until")

    def __init__(self) -> None:
        self.seen: "set[int]" = set()
        self.calls = self.times = 0
        self.again = 0.0  # seconds in calls that had been made before
        self.until: "Optional[float]" = None  # when the watch let go of it


class CallWatch:
    """The calls of some functions, with the seconds spent in those that repeat an earlier one."""

    def __init__(self) -> None:
        self._functions: "dict[CodeType, _Function]" = {}
        self._open: "dict[int, list[tuple[int, int, float, int]]]" = {}  # by greenlet: frame, call, start, turn
        self._serials: "dict[int, tuple[Any, int]]" = {}  # an object lives shorter than the watch, and another one gets its address
        self._serial = self._turn = self._last = 0
        self._began = 0.0
        self._tool: "Optional[int]" = None

    @property
    def active(self) -> bool:
        return self._tool is not None

    def start(self, codes: "Iterable[CodeType]") -> bool:
        """Watch the functions with these *codes*; False when this Python cannot."""
        monitoring: Any = getattr(sys, "monitoring", None)
        if monitoring is None:
            logger.info("repeated work of the gates is not watched: it needs Python 3.12")
            return False
        free = [tool for tool in _TOOLS if monitoring.get_tool(tool) is None]
        if not free:
            logger.info("repeated work of the gates is not watched: sys.monitoring has no free tool id")
            return False
        self._tool = free[0]
        monitoring.use_tool_id(self._tool, "py-ci-shared")
        events = monitoring.events
        monitoring.register_callback(self._tool, events.PY_START, self._started)
        monitoring.register_callback(self._tool, events.PY_RETURN, self._returned)
        self._began = time.perf_counter()
        for code in codes:
            if code not in self._functions:
                self._functions[code] = _Function()
                monitoring.set_local_events(self._tool, code, events.PY_START | events.PY_RETURN)
        return True

    def stop(self) -> None:
        if self._tool is not None:
            monitoring = sys.monitoring  # type: ignore[attr-defined,unused-ignore]
            for code in self._functions:
                monitoring.set_local_events(self._tool, code, 0)
            monitoring.free_tool_id(self._tool)
            self._tool = None

    def _mine(self) -> "list[tuple[int, int, float, int]]":
        """The open calls of the greenlet that runs: the gates of a pass take turns in the middle of theirs."""
        greenlet = sys.modules.get("greenlet")
        here = id(greenlet.getcurrent()) if greenlet is not None else 0
        if here != self._last:
            self._last = here
            self._turn += 1
        return self._open.setdefault(here, [])

    def _started(self, code: CodeType, _offset: int) -> None:
        function = self._functions.get(code)
        if function is None or function.until is not None:
            return
        function.calls += 1
        if function.calls > _ENOUGH:
            function.until = time.perf_counter()
            function.seen.clear()
            sys.monitoring.set_local_events(self._tool, code, 0)  # type: ignore[attr-defined,unused-ignore]
            return
        frame = sys._getframe(1)
        key = self._call_of(code, frame)
        if key is not None:
            self._mine().append((id(frame), key, time.perf_counter(), self._turn))

    def _returned(self, code: CodeType, _offset: int, _answer: Any) -> None:
        ended, frame, open_calls = time.perf_counter(), id(sys._getframe(1)), self._mine()
        if not any(entry[0] == frame for entry in open_calls):
            return
        while True:  # those above it ended with an exception, of which nobody tells
            at, key, started, turn = open_calls.pop()
            if at == frame:
                break
        function = self._functions[code]
        if key in function.seen and turn == self._turn:  # else the time holds that of other gates
            function.times += 1
            function.again += ended - started
        function.seen.add(key)

    def _call_of(self, code: CodeType, frame: FrameType) -> "Optional[int]":
        count = code.co_argcount + code.co_kwonlyargcount + bool(code.co_flags & 0x04) + bool(code.co_flags & 0x08)
        given = frame.f_locals
        try:
            told = tuple(self._told(given.get(name)) for name in (*code.co_varnames[:count], *code.co_freevars))
            return hash((visited_file[0], told))
        except (_NotComparableError, TypeError):  # best-effort: a call that cannot be compared is never counted as repeated
            return None

    def _told(self, value: Any) -> Any:
        """*value* as something to compare: what it says for plain values and small collections of them, itself for an object."""
        if isinstance(value, _PLAIN):
            return type(value).__name__, value
        if isinstance(value, PurePath):
            return "path", os.fspath(value)
        if type(value) in (list, tuple, set, frozenset, dict):
            if len(value) > _LARGEST:
                raise _NotComparableError
            if type(value) is dict:
                return "dict", tuple((self._told(key), self._told(item)) for key, item in value.items())
            told = map(self._told, value)
            return type(value).__name__, frozenset(told) if isinstance(value, (set, frozenset)) else tuple(told)
        if hasattr(type(value), "__next__"):
            raise _NotComparableError  # another one each time
        return "object", self._number(value)

    def _number(self, value: Any) -> int:
        address = id(value)
        known = self._serials.get(address)
        if known is not None and known[0]() is value:
            return known[1]
        self._serial += 1
        self._serials[address] = weakref.ref(value, lambda _gone: self._forget(address, _gone)), self._serial
        return self._serial

    def _forget(self, address: int, gone: Any) -> None:
        known = self._serials.get(address)
        if known is not None and known[0] is gone:
            del self._serials[address]

    def wasted(self) -> "dict[CodeType, tuple[int, float, float]]":
        """``(repeated calls, their seconds, share of the time)`` of each function that is over the limit."""
        now, found = time.perf_counter(), {}
        for code, function in self._functions.items():
            share = function.again / max((function.until or now) - self._began, 1e-9)
            if function.again >= _LEAST_SECONDS and share > _MOST and not _is_accepted(code):
                found[code] = function.times, function.again, share
        return found


def over_repeated_work(wasted: "dict[CodeType, tuple[int, float, float]]", test: str) -> "Optional[str]":
    """The message for *test* when functions of the gates did *wasted* work, or ``None``."""
    if not wasted:
        return None
    lines = "\n".join(
        f"  {code.co_filename}:{code.co_firstlineno} {code.co_name}: {times} calls again, {seconds:.1f} s, {share:.0%} of the time"
        for code, (times, seconds, share) in sorted(wasted.items(), key=lambda entry: -entry[1][1])
    )
    return (
        f"{test}: these functions of the gates were called again with the arguments of an earlier call:\n{lines}\nKeep the answer where it is asked for: "
        "a dictionary of the run, functools.lru_cache for plain arguments, tree_memo of py_ci_shared._core for one tree. A function that has to do it says why at its head: `# repeats-ok: <reason>`."
    )


def watch_one_test(watch: CallWatch, item: Any, told: "set[CodeType]") -> "Generator[None, None, Optional[str]]":
    """Around one test: what its run brought over the limit. *told* holds the functions of which an earlier test has said it."""
    yield
    new = {code: found for code, found in watch.wasted().items() if code not in told}
    told.update(new)
    return over_repeated_work(new, item.nodeid)
