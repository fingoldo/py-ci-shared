"""Facts a check collects from every file and looks at only once, at the end, kept as compressed bytes.

A check of a shared pass holds what it noted about each of thousands of files until the walk is over, beside a hundred other checks. As objects, the sets and
tuples of a few names per function cost several times the text they hold; packed they cost a fraction of it.
"""

from __future__ import annotations

import copy
import copyreg
import io
import os
import pickle  # nosec B403 -- only bytes this process packed itself are unpacked
import zlib
from collections import ChainMap
from collections.abc import Iterable, Iterator, Mapping, MutableMapping
from pathlib import Path
from typing import Any, Generic, Optional, TypeVar

from .lockstep import known_path

T = TypeVar("T")
K = TypeVar("K")

__all__ = ["FactLog", "FileFacts", "LateDict", "PackedFacts", "dumps", "pack", "unpack"]


_marks: "dict[int, object]" = {}  # the bare objects that were packed, which stand for "no value" and are told by identity


def _mark(number: int) -> object:
    return _marks[number]


def _reduce_mark(mark: object) -> "tuple[Any, tuple[int]]":
    _marks[id(mark)] = mark
    return _mark, (id(mark),)


_paths: "dict[str, Path]" = {}  # the paths that were unpacked and that no listing holds
_MOST_PATHS = 50_000


def _path_at(name: str) -> Path:
    """The one path that is spelled *name*. Making a ``Path`` parses it, and the facts of a pass name the same files hundreds of times."""
    path = known_path(name) or _paths.get(name)
    if path is None:
        if len(_paths) >= _MOST_PATHS:
            _paths.clear()
        path = _paths[name] = Path(name)
    return path


def _reduce_path(path: Path) -> "tuple[Any, tuple[str]]":
    return _path_at, (os.fspath(path),)


#: A path is written as its spelling and not as its parts.
_PATHS: Any = ChainMap({type(Path()): _reduce_path}, copyreg.dispatch_table)
_DISPATCH: Any = _PATHS.new_child({object: _reduce_mark})


def dumps(value: Any, dispatch: Any = _PATHS) -> bytes:
    """*value* pickled so that reading it makes no new object for a path that is known."""
    stream = io.BytesIO()
    pickler = pickle.Pickler(stream, pickle.HIGHEST_PROTOCOL)
    pickler.dispatch_table = dispatch
    pickler.dump(value)
    return stream.getvalue()


def _dumps(value: Any) -> bytes:
    """*value* pickled for this process only: an ``object()`` in it is the same object when it is read again."""
    return dumps(value, _DISPATCH)


def pack(value: Any) -> bytes:
    """*value* as compressed bytes, to be read by this process."""
    return zlib.compress(_dumps(value), 1)


def unpack(data: bytes) -> Any:
    """What :func:`pack` was given, as a new object."""
    return pickle.loads(zlib.decompress(data))  # nosec B301  # deserialize-ok: bytes this process packed itself


class PackedFacts(Mapping[str, T], Generic[T]):
    """``{name: facts}`` with every value packed; reading one makes a new object, so walk ``values()`` once instead of keeping them."""

    def __init__(self) -> None:
        self._packed: "dict[str, bytes]" = {}

    def add(self, name: str, packed: bytes) -> None:
        """Keep what :func:`pack` made of the facts of *name*, unless the name has some already."""
        self._packed.setdefault(name, packed)

    def __getitem__(self, name: str) -> T:
        return unpack(self._packed[name])  # type: ignore[no-any-return]

    def __contains__(self, name: object) -> bool:
        return name in self._packed

    def __iter__(self) -> Iterator[str]:
        return iter(self._packed)

    def __len__(self) -> int:
        return len(self._packed)


class FactLog(Generic[T]):
    """A list that is only appended to and read from the start: its items are packed in blocks, so a name that many files share is stored about once.

    Each reading makes new objects; an item changed after it was appended keeps the value it had."""

    __slots__ = ("_blocks", "_count", "_open")

    _BLOCK_BYTES = 32_768

    def __init__(self, items: "Iterable[T]" = ()) -> None:
        self._blocks: "list[bytes]" = []
        self._open = bytearray()
        self._count = 0
        self.extend(items)

    def append(self, item: T) -> None:
        """Add one item at the end."""
        self.append_packed(1, _dumps(item))

    def append_packed(self, count: int, items: bytes) -> None:
        """Add *count* items that :func:`dumps` made bytes of, one after the other: what an earlier run noted goes in as it was written down."""
        self._open += items
        self._count += count
        if len(self._open) >= self._BLOCK_BYTES:
            self._blocks.append(zlib.compress(self._open, 1))
            self._open = bytearray()

    def extend(self, items: "Iterable[T]") -> None:
        """Add every one of *items* at the end."""
        for item in items:
            self.append(item)

    def __len__(self) -> int:
        return self._count

    def __iter__(self) -> "Iterator[T]":
        for block in (*map(zlib.decompress, self._blocks), bytes(self._open)):
            stream = io.BytesIO(block)
            while stream.tell() < len(block):
                yield pickle.load(stream)  # nosec B301  # deserialize-ok: bytes this process packed itself


class LateDict(MutableMapping[K, T], Generic[K, T]):
    """A dictionary that is filled first and read later: packed while it is only written to, a plain dictionary from the first reading on.

    An object that was put in and changed before the first reading keeps the value it had when it was put in."""

    __slots__ = ("_log", "_read")

    def __init__(self) -> None:
        self._log: "FactLog[tuple[Any, T]]" = FactLog()
        self._read: "Optional[dict[K, T]]" = None

    def _all(self) -> "dict[K, T]":
        if self._read is None:
            self._read = {key: value for key, value in self._log}
            self._log = FactLog()
        return self._read

    def __setitem__(self, key: K, value: T) -> None:
        if self._read is not None:
            self._read[key] = value
        else:
            self._log.append((key, value))

    def update_packed(self, count: int, items: bytes) -> None:
        """Put in *count* ``(key, value)`` pairs that :func:`dumps` made bytes of, one after the other."""
        if self._read is None:
            self._log.append_packed(count, items)
            return
        added: "FactLog[tuple[K, T]]" = FactLog()
        added.append_packed(count, items)
        self._read.update(added)

    def __getitem__(self, key: K) -> T:
        return self._all()[key]

    def __delitem__(self, key: K) -> None:
        del self._all()[key]

    def __contains__(self, key: object) -> bool:
        return key in self._all()

    def __iter__(self) -> "Iterator[K]":
        return iter(self._all())

    def __len__(self) -> int:
        return len(self._all())


class FileFacts(Mapping[Path, T], Generic[T]):
    """``{file: what a check noted about it}`` in the order the files are listed in.

    Most checks note the same empty value about most files; that value is kept once. Reading makes new objects, so go through ``items()`` once."""

    def __init__(self, listed: "Iterable[Path]") -> None:
        self._listed = list({os.fspath(path): path for path in listed}.values())  # by name: a hashed Path keeps a list of its lower-cased parts
        self._noted: "FactLog[tuple[str, T]]" = FactLog()
        self._empty: Optional[T] = None
        self._empties = 0
        self._without: "frozenset[str]" = frozenset()

    def note(self, path: Path, value: T) -> None:
        """Keep *value* for *path*, which is noted once."""
        if not value and (not self._empties or (type(value) is type(self._empty) and value == self._empty)):
            self._empty = value
            self._empties += 1
        else:
            self._noted.append((os.fspath(path), value))

    def leave_out(self, paths: "Iterable[Path]") -> None:
        """Say which of the listed files were never noted, once all the others were."""
        self._without = frozenset(map(os.fspath, paths))

    def as_dict(self) -> "dict[Path, T]":
        """All of it as a plain dictionary."""
        noted = dict(self._noted)
        found: "dict[Path, T]" = {}
        for path in self:
            name = os.fspath(path)
            found[path] = noted[name] if name in noted else copy.copy(self._empty)  # type: ignore[assignment]
        return found

    def items(self) -> Any:
        return self.as_dict().items()

    def values(self) -> Any:
        return self.as_dict().values()

    def __getitem__(self, path: Path) -> T:
        return self.as_dict()[path]

    def __iter__(self) -> "Iterator[Path]":
        return (path for path in self._listed if os.fspath(path) not in self._without)

    def __len__(self) -> int:
        return sum(1 for _ in self)
