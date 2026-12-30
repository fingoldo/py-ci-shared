"""What the result of a visit can depend on besides the file it visits, written down as one digest: the values the check holds and the code it comes from.

:mod:`.visit_cache` keeps what a visit gave under this digest, so a check that was edited, or set otherwise, is another check."""

from __future__ import annotations

import enum
import functools
import hashlib
import logging
import os
import re
import sys
import sysconfig
import types
from collections.abc import Callable, Iterable, Mapping
from pathlib import PurePath
from typing import Any, Optional

from .visit_state import AskedNames, Collected, NotSeparable, has_state, state_of

__all__ = ["INSTALLED", "CodeDigests", "Identity"]

_PACKAGE = __name__.partition(".")[0]
#: The folders of the standard library and of installed packages.
INSTALLED = tuple({os.path.normcase(sysconfig.get_path(name)) + os.sep for name in ("stdlib", "platstdlib", "purelib", "platlib")})

_CALLABLE = (
    types.FunctionType,
    types.MethodType,
    functools.partial,
    types.BuiltinFunctionType,
    types.MethodDescriptorType,
    types.WrapperDescriptorType,
    types.GetSetDescriptorType,
)


def _spelled(value: Any) -> str:
    """What puts the members of a set in the same order in every process, in which the hash of a text is another one; empty for a value whose text may hold an address."""
    if value is None or isinstance(value, (bool, int, float, str, bytes, PurePath, enum.Enum)):
        return f"{type(value).__name__} {value!r}"
    return " ".join(map(_spelled, value)) if isinstance(value, tuple) else ""


class Identity:
    """Writes down what the result of a visit can depend on besides the file. ``NotSeparable`` for a value that cannot be compared between two runs."""

    def __init__(self, collected: Collected, code: "CodeDigests") -> None:
        self._collected = collected
        self._code = code
        self._digest = hashlib.sha256()
        self._open: "dict[int, int]" = {}
        self._keep: "list[Any]" = []  # an id stays taken as long as its object lives
        self.modules: "set[str]" = set()
        self.asked: "list[AskedNames]" = []  # what is in them is not written down, see there
        self.memos: "list[Any]" = []  # the ``lru_cache`` functions of the project that the visit can call: an answer from before the walk hides what it was read from

    def of(self, value: Any) -> str:
        self._write(value)
        for name in sorted(self.modules):
            self._say("module", name, self._code.digest_of(name))
        return self._digest.hexdigest()

    def _say(self, *words: object) -> None:
        self._digest.update(("\x1f".join(map(str, words)) + "\x1e").encode("utf-8", "surrogatepass"))

    def _write(self, value: Any) -> None:
        kind = type(value)
        if value is None or kind in (bool, int, float, complex, str, bytes):
            return self._say(kind.__name__, repr(value))
        if self._collected.holds(value):
            return self._say("collected in")
        if id(value) in self._open:
            return self._say("again", self._open[id(value)])
        self._open[id(value)] = len(self._open)
        self._keep.append(value)
        self._content(value)
        return None

    def _content(self, value: Any) -> None:
        kind = type(value)
        if isinstance(value, PurePath):
            self._say("path", os.fspath(value))
        elif isinstance(value, AskedNames):
            self._say("names that are asked for", value.about)
            self.asked.append(value)
        elif isinstance(value, enum.Enum):
            self._say("enum", kind.__qualname__, value.name)
        elif isinstance(value, re.Pattern):
            self._say("pattern", repr(value.pattern), value.flags)
        elif isinstance(value, (tuple, list)):
            self._say(kind.__qualname__, len(value))
            for item in value:
                self._write(item)
        elif isinstance(value, (set, frozenset)):
            self._unordered(kind.__name__, sorted(value, key=_spelled))
        elif isinstance(value, Mapping):
            self._unordered(kind.__name__, sorted(value.items(), key=lambda item: _spelled(item[0])))
        else:
            self._object(value)

    def _unordered(self, name: str, items: "Iterable[Any]") -> None:
        """*items* come in an order that does not change from run to run: what was met before is written down as its number."""
        mine, found = self._digest, []
        for item in items:
            self._digest = hashlib.sha256()
            self._write(item)
            found.append(self._digest.hexdigest())
        self._digest = mine
        self._say(name, *sorted(found))

    def _object(self, value: Any) -> None:
        if isinstance(value, _CALLABLE):
            self._callable(value)
        elif isinstance(value, types.ModuleType):
            self._module(value.__name__)
        elif isinstance(value, type):
            self._say("class", value.__module__, value.__qualname__)
            self._module(value.__module__)
        elif isinstance(value, logging.Logger):
            self._say("logger", value.name)
        elif hasattr(value, "__wrapped__") and callable(value):  # an ``lru_cache``: the same answers as the function in it
            if hasattr(value, "cache_info"):
                self.memos.append(value)
            self._write(value.__wrapped__)
        elif has_state(value):
            self._say("object", type(value).__module__, type(value).__qualname__)
            self._module(type(value).__module__)
            self._unordered("state", sorted(state_of(value).items()))
        else:
            raise NotSeparable(f"nobody can tell whether two values of the type {type(value).__module__}.{type(value).__qualname__} are the same")

    def _callable(self, value: Any) -> None:
        if isinstance(value, types.FunctionType):
            self._function(value)
        elif isinstance(value, types.MethodType):
            self._write(value.__func__)
            self._write(value.__self__)
        elif isinstance(value, functools.partial):
            self._say("partial")
            for part in (value.func, value.args, value.keywords):
                self._write(part)
        else:
            owner = getattr(value, "__self__", None)
            self._say("builtin", getattr(value, "__qualname__", value))
            if owner is not None and not isinstance(owner, types.ModuleType):
                self._write(owner)

    def _function(self, function: types.FunctionType) -> None:
        code = function.__code__
        self._say("function", function.__module__, function.__qualname__, code.co_firstlineno)
        self._module(function.__module__)
        for given in (function.__defaults__, function.__kwdefaults__):
            self._write(given)
        for name, cell in zip(code.co_freevars, function.__closure__ or ()):
            if self._collected.holds(cell):
                self._say("collects in", name)
                continue
            try:
                value = cell.cell_contents
            except ValueError:  # best-effort: a name that is not bound yet
                self._say("unbound", name)
                continue
            self._write(value)
        if function.__module__.partition(".")[0] != _PACKAGE:  # in this package a global is what the source says, and its source is part of every key
            for name in sorted(_names_in(code)):
                if name in function.__globals__:
                    self._say("global", name)
                    self._write(function.__globals__[name])

    def _module(self, name: str) -> None:
        self.modules.add(name)


def _names_in(code: types.CodeType) -> "set[str]":
    names = set(code.co_names)
    for constant in code.co_consts:
        if isinstance(constant, types.CodeType):
            names |= _names_in(constant)
    return names


class CodeDigests:
    """Digests of the modules that checks come from, each with the modules of the same project that it imports."""

    def __init__(self, digest_of_file: "Callable[[str], Optional[str]]") -> None:
        self._file_digest = digest_of_file
        self._known: "dict[str, str]" = {}
        self._stated: "dict[str, tuple[str, tuple[str, ...]]]" = {}

    def digest_of(self, name: str) -> str:
        if name.partition(".")[0] == _PACKAGE:
            return ""  # the whole package is in every key
        if name not in self._known:
            reached, pending = {name}, [name]
            while pending:
                for other in self._look(pending.pop())[1]:
                    if other not in reached:
                        reached.add(other)
                        pending.append(other)
            self._known[name] = hashlib.sha256(repr([(one, self._look(one)[0]) for one in sorted(reached)]).encode()).hexdigest()
        return self._known[name]

    def _look(self, name: str) -> "tuple[str, tuple[str, ...]]":
        """The digest of one module and the modules of the project that its names come from; an installed one is known by its version of Python's packages."""
        if name not in self._stated:
            module = sys.modules.get(name)
            file = getattr(module, "__file__", None)
            if module is None or file is None or os.path.normcase(file).startswith(INSTALLED):
                self._stated[name] = str(getattr(module, "__version__", "")), ()
            else:
                digest = self._file_digest(file)
                if digest is None:
                    raise NotSeparable(f"{file} cannot be read")
                others = {one.__name__ if isinstance(one, types.ModuleType) else getattr(one, "__module__", None) for one in list(vars(module).values())}
                self._stated[name] = digest, tuple(sorted(one for one in others if isinstance(one, str) and one != name and one.partition(".")[0] != _PACKAGE))
        return self._stated[name]
