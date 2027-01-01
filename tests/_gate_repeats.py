"""Work that a gate does twice, for :mod:`test_gates_do_work_once`: the functions of the package that are called again with the same arguments, and what each
such call costs, counted in calls and not in seconds, so that the load of the machine decides nothing."""

from __future__ import annotations

import contextlib
import os
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path, PurePath
from types import CodeType, FrameType
from typing import Any

import greenlet

import py_ci_shared
from py_ci_shared._core import perfile
from py_ci_shared._core.packed import FactLog

_PACKAGE = os.path.normcase(str(Path(py_ci_shared.__file__).parent)) + os.sep
_VISIT = perfile._Walk._visit.__code__
_READING = FactLog.__iter__.__code__
_PLAIN = (str, bytes, int, float, bool, type(None))
_WORTH_KEEPING = 4  # calls: an answer that costs less is one that is kept already
_ONE_SHOT = ("__next__",)  # an iterator is another one each time
#: The code of pathlib that takes a spelling apart; its name depends on the version of Python.
_PARSES_A_PATH = frozenset({"_parse_args", "_parse_path"})


class _NotComparableError(Exception):
    """An argument that cannot be compared with that of another call."""


class Repeats:
    """While :meth:`watching`: every call of a package function by its arguments, and how many calls it made in its turn."""

    def __init__(self) -> None:
        self.again: "Counter[CodeType]" = Counter()  # function -> calls made by its calls with arguments that it had been given before
        self.times: "Counter[CodeType]" = Counter()  # how many such calls
        self.total = 0
        self.paths = 0  # how often pathlib took a path apart
        self.readings: "Counter[int]" = Counter()  # log of facts -> how often it was read, which unpacks it each time
        self._read_at: "dict[int, str]" = {}
        self._readers: "set[int]" = set()
        self._seen: "set[Any]" = set()
        self._answered: "set[Any]" = set()  # (function, arguments, answer) of the methods, whichever object was asked
        self._held: "list[Any]" = []  # an object that is told by its identity has to live on, or another one gets the same
        self._open: "dict[int, list[tuple[Any, int]]]" = {}  # by greenlet: the gates of a pass take turns in the middle of their calls
        self._file: Any = None  # that is being visited: what two files make a gate do is no repetition, though copies of a canary say the same
        self._ours: "dict[str, bool]" = {}

    def _event(self, frame: FrameType, event: str, given: Any) -> None:
        if event == "c_call":
            self.total += 1
        elif event == "call":
            self.total += 1
            code = frame.f_code
            if code.co_name in _PARSES_A_PATH and "pathlib" in code.co_filename:
                self.paths += 1
            if code is _VISIT:
                self._file = frame.f_locals["place"]
            elif code is _READING and id(frame) not in self._readers and len(frame.f_locals["self"]):
                self._note_a_reading(frame)
            self._mine().append((self._call_of(frame) if self._is_ours(code) else None, self.total))
        elif event == "return" and self._mine():
            if frame.f_code is _VISIT:
                self._file = None
            key, before = self._mine().pop()
            if key is not None:
                self._over(key, frame.f_code, self.total - before, given)

    def _note_a_reading(self, frame: FrameType) -> None:
        log, around = frame.f_locals["self"], frame.f_back
        self._held += [log, frame]
        self._readers.add(id(frame))  # it is called again for each item
        self.readings[id(log)] += 1
        while around is not None and not (self._is_ours(around.f_code) and "packed.py" not in around.f_code.co_filename):
            around = around.f_back
        self._read_at[id(log)] = "?" if around is None else f"{os.path.basename(around.f_code.co_filename)}:{around.f_lineno}"

    def read_again(self) -> "list[str]":
        """Where a log of facts was read a second time."""
        return sorted({self._read_at[log] for log, times in self.readings.items() if times > 1})

    def _mine(self) -> "list[tuple[Any, int]]":
        return self._open.setdefault(id(greenlet.getcurrent()), [])

    def _is_ours(self, code: CodeType) -> bool:
        name = code.co_filename
        if name not in self._ours:
            self._ours[name] = os.path.normcase(name).startswith(_PACKAGE)
        return self._ours[name] and not code.co_flags & 0x20 and not code.co_name.startswith("<")  # a generator returns at each of its yields

    def _call_of(self, frame: FrameType) -> Any:
        code = frame.f_code
        count = code.co_argcount + code.co_kwonlyargcount + bool(code.co_flags & 0x04) + bool(code.co_flags & 0x08)
        try:
            names = (*code.co_varnames[:count], *code.co_freevars)  # what an inner function takes from around it is an argument too
            return code, self._file, tuple(self._told(frame.f_locals.get(name)) for name in names)
        except _NotComparableError:
            return None

    def _told(self, value: Any) -> Any:
        """*value* as something to compare: what it says for plain values and collections of them, itself for an object."""
        if isinstance(value, _PLAIN):
            return value
        if isinstance(value, PurePath):
            return "path", os.fspath(value)
        if type(value) in (list, tuple):
            return type(value).__name__, tuple(map(self._told, value))
        if type(value) in (set, frozenset):
            return "set", frozenset(map(self._told, value))
        if type(value) is dict:
            return "dict", tuple((self._told(key), self._told(item)) for key, item in value.items())
        if any(hasattr(type(value), name) for name in _ONE_SHOT):
            raise _NotComparableError
        self._held.append(value)
        return id(value)

    def _over(self, key: Any, code: CodeType, cost: int, answer: Any) -> None:
        if cost >= _WORTH_KEEPING and (key in self._seen or self._said_by_another(key, answer)):
            self.times[code] += 1
            self.again[code] += cost
        self._seen.add(key)

    def _said_by_another(self, key: Any, answer: Any) -> bool:
        """Did another object of the same class give this *answer* to the same arguments? Then the objects should share what does not depend on them."""
        code, file, args = key
        if len(args) < 2 or code.co_varnames[0] != "self" or not isinstance(answer, (*_PLAIN, PurePath, tuple, list, dict, set, frozenset)) or not answer or answer is True:
            return False  # "nothing", "yes" and an object of its own say little about how it was found out
        try:
            said = code, file, args[1:], self._told(tuple(answer) if isinstance(answer, tuple) else answer)
        except _NotComparableError:
            return False
        if said in self._answered:
            return True
        self._answered.add(said)
        return False

    @contextlib.contextmanager
    def watching(self) -> "Iterator[None]":
        before = sys.getprofile()
        sys.setprofile(self._event)
        try:
            yield
        finally:
            sys.setprofile(before)

    def worst(self, count: int = 4) -> "list[tuple[str, int, int]]":
        """``(function, repeated calls, what they cost)``, the dearest first."""
        found = self.again.most_common(count)
        return [(f"{os.path.basename(code.co_filename)}:{code.co_firstlineno} {getattr(code, 'co_qualname', code.co_name)}", self.times[code], cost) for code, cost in found]

    def by_function(self) -> "dict[str, int]":
        """The repeated work of each function, by a name that is the same in another run."""
        return {f"{os.path.basename(code.co_filename)}:{code.co_firstlineno} {getattr(code, 'co_qualname', code.co_name)}": cost for code, cost in self.again.items()}


_JOBS = """name: ordinary {n}
on: [push]
jobs:
  tests:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    strategy:
      matrix:
        shard: [1, 2, 3, 4, 5, 6, 7, 8]
    steps:
      - uses: actions/checkout@v4
      - run: pip install -e .
      - run: python -m pytest --shard-id ${{{{ matrix.shard }}}}
      - run: python -m pytest
        env:
          PYTHONPATH: another_folder_{n}
"""


def with_jobs_that_start_the_same(corpus: Path) -> None:
    """Two workflows with a matrix, beside those of *corpus*, all of which run its tests: the jobs of a repository start the same files many times over."""
    folder = corpus / ".github" / "workflows"
    if folder.is_dir():
        for n in range(2):
            (folder / f"ordinary_{n}.yml").write_bytes(_JOBS.format(n=n).encode())
