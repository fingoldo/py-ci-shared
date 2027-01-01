"""What each per-file check of a shared pass noted about a file, remembered on disk for as long as the file, the check and its settings stay the same.

A pass of two hundred checks over twelve thousand files spends nearly all of its time on files that did not change since the last run. Here a file is parsed
only when some check has nothing remembered about it. ``finish`` always runs, over what all files gave together, so a check that compares files is as good as
ever.

What a visit gave is used again only when it can depend on nothing else:

* the file, by its path and the content of it;
* the check: every value in the closures of its ``visit``, the code of the modules that it comes from and of those they import, this package, its settings and
  the interpreter (:class:`.visit_identity.Identity`). A value that has no comparable form makes the check one that is not remembered;
* whether some other files are there, when a visit asks for that: the answers are remembered with the check and have to be the same;
* nothing beside: a check whose visit reads another file, lists a folder, starts a program or looks at what it collected from the files before
  (:mod:`.visit_state`) is not remembered.

``PY_CI_SHARED_NO_CACHE=1`` turns this off, like every other cache of the package. A cache that cannot be read or written costs time and nothing else.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import hashlib
import inspect
import logging
import os
import pickle  # nosec B403 -- only what this user's own runs wrote below their home directory
import sqlite3
import sys
import threading
import time
import types
import zlib
from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from itertools import compress
from pathlib import Path
from typing import Any, Optional, TypeVar

from .cache_files import user_cache_dir
from .env_values import env_flag
from .folders import Listing
from .inputs import REFRESH_SETTINGS, TOOL_SETTINGS, collect_inputs, environment_identity, interpreter_identity
from .lockstep import in_step, once_in_step, paced, visiting
from .packed import dumps
from .paths import os_functions, replace_function
from .source import READ_EVENT, SourceReadError, read_ahead, read_bytes_cached
from .visit_identity import INSTALLED, CodeDigests, Identity
from .visit_state import AskedNames, Collected, NotSeparable

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

__all__ = ["StartAgain", "VisitCache", "cache_enabled", "call_gate", "remembered_over", "visit_files"]

_PACKAGE_DIR = Path(__file__).resolve().parent.parent
_FORMAT = 2
#: A file written this recently may be written again within the resolution of its time stamp, so its digest is not kept (the rule git has for its index).
_SETTLED_NS = 3_000_000_000


# ---------------------------------------------------------------------------------------------------------------------------------------------
# what a visit asks besides its file
# ---------------------------------------------------------------------------------------------------------------------------------------------

_LOOKS_OUTSIDE = frozenset(
    {READ_EVENT, "open", "os.listdir", "os.scandir", "os.walk", "glob.glob", "pathlib.Path.glob", "pathlib.Path.rglob", "subprocess.Popen", "os.system", "socket.connect", "sqlite3.connect"}
)
_ASKED = ("getenv",)
_ASKED_PATH = ("getmtime", "getsize", "samefile")
#: Whoever wants more of a file than whether it is there also opens it, or asks one of the others.
_THERE = ("stat", "lstat")
_THERE_PATH = ("exists", "isfile", "isdir", "lexists")


class _Watch:
    """Notes whether the visit that runs now asks for more than the file that it was given."""

    def __init__(self) -> None:
        self._file: Optional[str] = None  # that of the visit that runs, None between two visits
        self._more: "frozenset[str]" = frozenset()  # the other files that it may read, see :func:`remembered_over`
        self._thread = 0
        self.asked: Optional[str] = None
        self.there: "set[str]" = set()  # the paths of which the visit asked whether they are there
        self._hooked = False
        self._walks = 0
        self._replaced: "list[tuple[Any, str, Any]]" = []

    def _note(self, what: str, path: Any = None) -> None:
        if self._file is None or threading.get_ident() != self._thread:
            return
        name = os.fspath(path) if isinstance(path, (str, os.PathLike)) else ""
        if name.startswith("<"):  # ``<unknown>``: Python looks there for the line of a text that does not parse
            return
        # its own file, or a module that the check imports when it first needs it
        if name and (name == self._file or name in self._more or name.endswith(".pyc") or os.path.normcase(name).startswith((*INSTALLED, os.path.normcase(str(_PACKAGE_DIR))))):
            return
        if name and what in _THERE + _THERE_PATH:
            self.there.add(os.path.abspath(name))
        elif self.asked is None:
            self.asked = f"a visit asks for more than its file: {what} {name}"

    @contextlib.contextmanager
    def over(self, file: str, more: "frozenset[str]" = frozenset()) -> "Iterator[None]":
        """For the time of one visit of *file*, or of it and *more*, after which :attr:`asked` says what else it wanted to know."""
        self.asked, self.there, self._thread, self._more, self._file = None, set(), threading.get_ident(), more, file
        try:
            with collect_inputs() as inputs:
                yield
        finally:
            self._file = None
        if inputs and self.asked is None:
            self.asked = f"a visit asks for more than its file: {sorted(inputs)[0]}"

    @contextlib.contextmanager
    def aside(self) -> "Iterator[None]":
        """Note nothing within the block."""
        file, self._file = self._file, None
        try:
            yield
        finally:
            self._file = file

    @contextlib.contextmanager
    def apart(self) -> "Iterator[_Watch]":
        """For a question within another one, which goes on with its own notes after the block."""
        before = self._file, self._more, self._thread, self.asked, self.there
        self._file = None
        try:
            yield self
        finally:
            self._file, self._more, self._thread, self.asked, self.there = before

    @contextlib.contextmanager
    def ready(self) -> "Iterator[None]":
        """For the time of a walk: the questions that Python reports, and those that it does not. Walks of one pass overlap."""
        if not self._hooked:
            self._hooked = True
            sys.addaudithook(lambda event, args: self._note(event, args[0] if args else None) if self._file is not None and event in _LOOKS_OUTSIDE else None)
        self._walks += 1
        if self._walks == 1:
            self._replaced = [(owner, name, getattr(owner, name)) for owner, name in os_functions(_ASKED + _THERE)]
            self._replaced += [(os.path, name, getattr(os.path, name)) for name in _ASKED_PATH + _THERE_PATH]
            self._replaced.append((os.path, "realpath", os.path.realpath))
            for owner, name, real in self._replaced:
                replace_function(owner, name, self._noting(name, real) if name != "realpath" else self._silent(real))
        try:
            yield
        finally:
            self._walks -= 1
            if not self._walks:
                for owner, name, real in self._replaced:
                    replace_function(owner, name, real)

    def _silent(self, real: "Callable[..., Any]") -> "Callable[..., Any]":
        """*real* without a note of the ``lstat`` calls that it makes on POSIX: which name a path has says nothing about what is in a file."""

        @functools.wraps(real)
        def asked(*args: Any, **kwargs: Any) -> Any:
            file, self._file = self._file, None
            try:
                return real(*args, **kwargs)
            finally:
                self._file = file

        return asked

    def _noting(self, name: str, real: "Callable[..., Any]") -> "Callable[..., Any]":
        @functools.wraps(real)
        def asked(*args: Any, **kwargs: Any) -> Any:
            if self._file is not None:
                self._note(name, args[0] if args else None)
            return real(*args, **kwargs)

        return asked


_watch = _Watch()  # one for the process: an audit hook cannot be taken away again


# ---------------------------------------------------------------------------------------------------------------------------------------------
# the store
# ---------------------------------------------------------------------------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime INTEGER, size INTEGER, digest TEXT) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS checks (identity TEXT PRIMARY KEY, used INTEGER, refused TEXT, facts BLOB);
CREATE INDEX IF NOT EXISTS checks_used ON checks (used);
"""
_KEEP_S = 10 * 86_400
#: What a repository of twelve thousand files leaves takes 70 MB, and each version of this package leaves its own.
_MOST_BYTES = 300_000_000
_TOO_OLD = """
DELETE FROM checks WHERE identity IN (
    SELECT identity FROM (SELECT identity, SUM(COALESCE(LENGTH(facts), 0)) OVER (ORDER BY used DESC, identity) AS taken FROM checks) WHERE taken > ?
)
"""
_MOST_FILES = 300_000

_Row = tuple[str, Optional[str], Optional[bytes]]


class _Store:
    """One database for all runs of this user. Every check has one row, which only the worker that runs the check writes."""

    def __init__(self, path: Path) -> None:
        try:
            self._db = self._opened(path)
        except sqlite3.OperationalError:  # busy, read-only, no room: the file itself is good
            raise
        except sqlite3.DatabaseError as exc:
            logger.warning("%s is damaged (%s) and starts empty", path, exc)
            for leftover in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
                leftover.unlink(missing_ok=True)
            self._db = self._opened(path)
        self._new: "dict[str, tuple[int, int, str]]" = {}
        self._used: "list[str]" = []  # to be noted with the next writing
        self._tidied = False

    @staticmethod
    def _opened(path: Path) -> sqlite3.Connection:
        db = sqlite3.connect(path, timeout=60, isolation_level=None)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=OFF")  # a lost entry costs time
            db.executescript(_SCHEMA)
        except BaseException:
            db.close()
            raise
        return db

    def close(self) -> None:
        try:
            if self._used:
                self.write([], [])
        except sqlite3.Error as exc:  # best-effort: what was used looks older than it is
            logger.debug("could not note what was used: %s", type(exc).__name__)
        finally:
            self._db.close()

    def note_use(self, identity: str) -> None:
        """What *identity* names is still needed. A writing of its own for each of a hundred small answers would wait for the disk a hundred times."""
        self._used.append(identity)

    def known_digest(self, path: str, listing: Optional[Listing] = None) -> Optional[str]:
        """The digest of the file when its size and time, which *listing* may know, are those that it was last read with; None when nobody can tell without
        reading it."""
        signature = listing.signature(path) if listing is not None else _signature_of(path)
        if signature is None:  # the walk reports the file that it cannot read
            return None
        known = self._new.get(path) or self._db.execute("SELECT mtime, size, digest FROM files WHERE path = ?", (path,)).fetchone()
        return str(known[2]) if known is not None and known[:2] == signature else None

    def digest(self, path: str) -> Optional[str]:
        """The digest of what is in the file, which is read when :meth:`known_digest` cannot tell. None when it cannot be read."""
        known = self.known_digest(path)
        if known is not None:
            return known
        try:
            stat = os.stat(path)
            digest = hashlib.sha256(read_bytes_cached(Path(path))).hexdigest()[:32]
        except (OSError, SourceReadError):  # best-effort: the walk reports the file that it cannot read
            return None
        if time.time_ns() - stat.st_mtime_ns > _SETTLED_NS:
            self._new[path] = stat.st_mtime_ns, stat.st_size, digest
        return digest

    def read(self, identity: str) -> "Optional[tuple[Optional[str], Optional[bytes]]]":
        """Why nothing is remembered about the check, or what is; None when it was never seen."""
        row = self._db.execute("SELECT refused, facts FROM checks WHERE identity = ?", (identity,)).fetchone()
        return None if row is None else (row[0], row[1])

    def written_since(self, identity: str, length: int) -> Optional[bytes]:
        """What is remembered about the check when it no longer has the *length* that this run has read: another walk wrote it."""
        row = self._db.execute("SELECT facts FROM checks WHERE identity = ? AND LENGTH(facts) <> ?", (identity, length)).fetchone()
        return None if row is None else row[0]

    def first_of(self, identity: str, facts: bytes) -> bytes:
        """*facts*, or what another process has written under *identity* before."""
        self._db.execute("INSERT OR IGNORE INTO checks VALUES (?, ?, NULL, ?)", (identity, int(time.time()), facts))
        return bytes(self._db.execute("SELECT facts FROM checks WHERE identity = ?", (identity,)).fetchone()[0])

    def write(self, rows: "list[_Row]", used: "list[str]") -> None:
        now = int(time.time())
        self._db.execute("BEGIN IMMEDIATE")
        try:
            if self._db.execute("SELECT COUNT(*) FROM files").fetchone()[0] > _MOST_FILES:
                self._db.execute("DELETE FROM files")
            self._db.executemany("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?)", [(path, *known) for path, known in self._new.items()])
            self._db.executemany("INSERT OR REPLACE INTO checks VALUES (?, ?, ?, ?)", [(identity, now, refused, facts) for identity, refused, facts in rows])
            self._db.executemany("UPDATE checks SET used = ? WHERE identity = ?", [(now, identity) for identity in [*used, *self._used]])
            if not self._tidied or sum(len(facts or b"") for _, _, facts in rows) > _MOST_BYTES // 100:
                self._db.execute("DELETE FROM checks WHERE used < ?", (now - _KEEP_S,))
                self._db.execute(_TOO_OLD, (_MOST_BYTES,))
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")
        self._new.clear()
        self._used.clear()
        self._tidied = True


# ---------------------------------------------------------------------------------------------------------------------------------------------
# the cache of one walk
# ---------------------------------------------------------------------------------------------------------------------------------------------


class _Given:
    """What visits gave, by number, compressed in blocks: as they are, those of two hundred checks took 200 MB beside the facts of the checks themselves."""

    _BLOCK_BYTES = 65_536
    _SMALL_BYTES = 4_096
    _MOST_SMALL = 50

    def __init__(self, blocks: "Sequence[tuple[int, bytes]]" = (), count: int = 0) -> None:
        """Those of an earlier run, *count* of them; what is added gets the numbers after them."""
        self._starts = [start for start, _ in blocks]
        self._blocks = [block for _, block in blocks]
        self._open: "list[bytes]" = []
        self._open_bytes = 0
        self._numbers: "dict[bytes, int]" = {}  # of the open block: neighbours often give the same
        self._count = count
        self._last: "tuple[int, list[bytes]]" = (-1, [])

    def add(self, given: bytes) -> int:
        """Keep *given*; returns its number."""
        number = self._numbers.setdefault(given, self._count)
        if number == self._count:
            self._count += 1
            self._open.append(given)
            self._open_bytes += len(given)
            if self._open_bytes >= self._BLOCK_BYTES:
                self._close_block()
        return number

    def _close_block(self) -> None:
        self._starts.append(self._count - len(self._open))
        self._blocks.append(zlib.compress(pickle.dumps(self._open, pickle.HIGHEST_PROTOCOL), 1))
        self._open, self._open_bytes = [], 0
        self._numbers.clear()

    def blocks(self) -> "tuple[list[tuple[int, bytes]], int]":
        """All of it, for another :class:`_Given`; nothing can be added after that."""
        if self._open:
            self._close_block()
        return list(zip(self._starts, self._blocks)), self._count

    def worth_keeping(self, used: int) -> bool:
        """Whether the blocks stay as they are when only *used* of the numbers are still asked for: each edit leaves a dead number and a small block."""
        return 2 * used >= self._count and sum(len(block) < self._SMALL_BYTES for block in self._blocks) <= self._MOST_SMALL

    def __getitem__(self, number: int) -> bytes:
        """What has the number. A walk asks for the numbers in about the order they were given out, so the last block is kept open."""
        if self._open and number >= self._count - len(self._open):
            return self._open[number - (self._count - len(self._open))]
        at = bisect_right(self._starts, number) - 1
        if self._last[0] != at:
            self._last = at, pickle.loads(zlib.decompress(self._blocks[at]))  # nosec B301  # deserialize-ok: this user's own runs wrote it
        return self._last[1][number - self._starts[at]]


class _Remembered:
    """What the visits of one check gave. Files go by their place in the walk, and on disk by :func:`_name_of` their path and content."""

    def __init__(self, identity: str, state: str, collected: Collected, files: int, names: "Sequence[AskedNames]" = ()) -> None:
        self.identity = identity
        self.state = state  # what the check holds besides what it collects, which no visit may change
        self.collected = collected
        self.known = bytearray(files)  # 1 for a file whose visit is remembered, also when it gave nothing
        self.facts: "dict[int, int]" = {}  # place -> number in ``given``
        self.given = _Given()
        self.refused: Optional[str] = None
        self.failed = False  # a visit raised, which says nothing about the next run
        self.changed = False
        self.there: "dict[str, str]" = {}  # path -> what was there when a visit asked, see _what_is_at
        self.names = names
        self.memos: "list[_Memo]" = []
        self.told: "dict[tuple[int, str], bool]" = {}  # (which of *names*, the name that a visit asked for) -> the answer
        self.nothing = dumps(collected.record(lambda: None))
        self._names = array("Q")  # of the files that the last run remembered, sorted; what each gave is at the same place of ``_which``: 0 for nothing
        self._which = array("I")
        self._new: "list[int]" = []  # the places that this run added
        self.loaded = 0  # how long the row in the store was

    def load(self, data: bytes, listing: Listing) -> None:
        """Take what :meth:`dump` wrote in an earlier run; :meth:`place` then says which files are still the same. *listing* says what is there now."""
        self.loaded = len(data)
        try:
            names, which, blocks, count, there, told = pickle.loads(data)  # nosec B301  # deserialize-ok: this user's own runs wrote it
            same = all(self.names[number].still(name, was) for (number, name), was in told.items())
            if same and all(listing.kind(path) == was for path, was in there.items()):
                self._names, self._which, self.given, self.there, self.told = names, which, _Given(blocks, count), there, told
        except (pickle.UnpicklingError, EOFError, ValueError, TypeError, AttributeError, IndexError) as exc:  # best-effort: the files are parsed again
            logger.warning("what is remembered about a check cannot be read (%s): it sees every file again", exc)

    def place(self, place: int, name: int) -> None:
        """The file at *place* has the name *name*."""
        at = bisect_left(self._names, name)
        if at < len(self._names) and self._names[at] == name:
            self.known[place] = 1
            if self._which[at]:
                self.facts[place] = self._which[at] - 1

    def place_all(self, where: "Mapping[int, int]", same: "dict[bytes, tuple[bytes, list[int]]]") -> None:
        """:meth:`place` for all files of *where* (name -> place) at once. *same* keeps the answers for the checks that remember the same files."""
        key = self._names.tobytes()
        if key not in same:
            places = [where.get(name, -1) for name in self._names]
            known = bytearray(len(self.known))
            for place in places:
                if place >= 0:
                    known[place] = 1
            same[key] = bytes(known), places
        known_now, places = same[key]
        self.known = bytearray(known_now)
        self.facts = {place: which - 1 for place, which in compress(zip(places, self._which), self._which) if place >= 0}

    def of(self, place: int) -> Optional[bytes]:
        """What the file at *place* gave; None for nothing."""
        number = self.facts.get(place)
        return None if number is None else self.given[number]

    def learned(self, place: int, given: bytes) -> None:
        """The visit of the file at *place* gave *given*."""
        self.known[place] = 1
        self._new.append(place)
        if given != self.nothing:
            self.facts[place] = self.given.add(given)

    def dump(self, names: "Mapping[int, int]", current: "set[int]", beside: Optional[bytes] = None) -> bytes:
        """What is known now, for the next run: that of the last one, in which the files that this one read have only their newest state.

        *current* holds all of *names*. What the last run knew of files outside this walk stays, because the same check may go over more files elsewhere; for the
        same reason *beside*, which another walk has written since :meth:`load`, is taken in."""
        rows = {name: which for name, which in zip(self._names, self._which)}
        for place in self._new:
            name = names[place]
            for old in self._names[bisect_left(self._names, name & _FILE_BITS) : bisect_left(self._names, (name & _FILE_BITS) + _CONTENTS)]:
                if old not in current:
                    rows.pop(old, None)
            rows[name] = self.facts.get(place, -1) + 1
        given = self.given
        if beside is not None:
            self._take_in(beside, rows, current)
        outside = len(rows) - len(current)
        if outside > _MOST_OUTSIDE:
            rows = {name: which for name, which in rows.items() if name in current}
        if not given.worth_keeping(len(set(rows.values()) - {0})):
            given, old_given = _Given(), given
            rows = {name: which and given.add(old_given[which - 1]) + 1 for name, which in sorted(rows.items(), key=lambda row: row[1])}
        ordered = sorted(rows.items())
        table = array("Q", (name for name, _ in ordered)), array("I", (which for _, which in ordered))
        return pickle.dumps((*table, *given.blocks(), self.there, self.told), pickle.HIGHEST_PROTOCOL)

    def _take_in(self, beside: bytes, rows: "dict[int, int]", current: "set[int]") -> None:
        """Add to *rows* what *beside* knows of files that the check did not have to see here, but for old states of the files of this walk."""
        names, which, blocks, count, there, told = pickle.loads(beside)  # nosec B301  # deserialize-ok: this user's own runs wrote it
        if any(there.get(path, was) != was for path, was in self.there.items()) or any(told.get(key, was) != was for key, was in self.told.items()):
            return  # it was written when something else was there
        files = {name & _FILE_BITS for name in current}
        given = _Given(blocks, count)
        for name, number in zip(names, which):
            if name not in rows and (name in current or name & _FILE_BITS not in files):
                rows[name] = number and self.given.add(given[number - 1]) + 1
        self.there.update(there)
        self.told.update(told)


def _signature_of(path: str) -> "Optional[tuple[int, int]]":
    """The time and the size of the file as they are now."""
    try:
        stat = os.stat(path)
    except OSError:  # best-effort: None is the answer
        return None
    return stat.st_mtime_ns, stat.st_size


def _what_is_at(path: str) -> str:
    """Whether there is a file, a folder or nothing at *path*."""
    return "file" if os.path.isfile(path) else "folder" if os.path.isdir(path) else ""


#: A name says in its first half which file it is and in its second what is in the file, so all states of a file stand side by side in a sorted table.
_CONTENTS = 2**32
_FILE_BITS = (_CONTENTS - 1) * _CONTENTS
#: So many files outside a walk are still remembered beside its own; those that were deleted are among them.
_MOST_OUTSIDE = 50_000


def _name_of(path: str, digest: str) -> int:
    file = int.from_bytes(hashlib.sha256(path.encode("utf-8", "surrogatepass")).digest()[:4], "big")
    return (file * _CONTENTS + int(digest[:8], 16)) or 1  # 0 is the name of a file that cannot be read


class _Memo:
    """An ``lru_cache`` of the project. What a visit gets from it is an answer to a question that this module sees, but for one that was asked before the walk or
    by something else: nobody can tell what file that came from."""

    def __init__(self, function: Any) -> None:
        self._function = function
        self._name = f"{function.__module__}.{function.__qualname__}"
        self._seen = 0  # how many answers came from visits that asked for nothing but their file
        self._foreign = False
        self._hits = 0

    def before_visit(self) -> None:
        info = self._function.cache_info()
        self._foreign = (self._foreign and info.currsize > 0) or info.misses != self._seen
        self._hits = info.hits

    def after_visit(self, asked: Optional[str]) -> Optional[str]:
        """*asked*, or what the visit got without asking."""
        info = self._function.cache_info()
        if asked is None and self._foreign and info.hits > self._hits:
            asked = f"a visit takes from {self._name}() what was found out before it; work that out where the check is made"
        if asked is None and not self._foreign:
            self._seen = info.misses
        return asked


class _Common:
    """What all caches of one pass share: the open store, the names of the files, and what every check depends on."""

    def __init__(self) -> None:
        self.store = _Store(user_cache_dir("py_ci_shared") / "visits.sqlite")
        self.code = CodeDigests(self.store.digest)
        package = [(path.relative_to(_PACKAGE_DIR).as_posix(), self.store.digest(str(path))) for path in sorted(_PACKAGE_DIR.rglob("*.py"))]  # walk-ok: this package itself, which holds no checkout
        self.base = repr((_FORMAT, package, environment_identity(REFRESH_SETTINGS | TOOL_SETTINGS), interpreter_identity()))
        self._names: "dict[str, Optional[int]]" = {}
        self._parsed: "set[str]" = set()
        self._memos: "dict[int, _Memo]" = {}  # by the id of a function, which :class:`_Memo` holds

    def memo(self, function: Any) -> _Memo:
        """The one record of the memo *function* for all checks of the pass."""
        return self._memos.setdefault(id(function), _Memo(function))

    def close(self) -> None:
        """Let go of the store; the pass does that at its end."""
        self.store.close()

    def known_name(self, path: str, listing: Optional[Listing] = None) -> Optional[int]:
        """The name of the file, 0 when it cannot be read, None when it has to be read for that."""
        if path not in self._names:
            digest = self.store.known_digest(path, listing)
            self._names[path] = None if digest is None else _name_of(path, digest)
        return self._names[path]

    def name(self, path: str) -> int:
        """The name of the file, which is read now if need be."""
        name = self.known_name(path)
        if name is None:
            digest = self.store.digest(path)
            name = self._names[path] = 0 if digest is None else _name_of(path, digest)
        return name

    def name_when_parsed(self, path: str) -> int:
        """The name of a file that is parsed now: 0 when its content is no longer the one that the name was made from."""
        name = self.name(path)
        if name and path not in self._parsed:
            self._parsed.add(path)
            digest = self.store.digest(path)
            if digest is None or _name_of(path, digest) != name:
                name = self._names[path] = 0
        return name


#: Called with the place, the reason and the number of files of each check that a walk could not remember.
on_refused: "list[Callable[[str, str, int], None]]" = []


def _made_at(visit: "Callable[..., Any]") -> str:
    """``file:line`` of the code that says what the check looks for: the function that a common helper wraps, when there is one in another module, else *visit*."""
    pending: "list[Any]" = [visit]
    own = found = inspect.unwrap(visit)
    for function in pending:
        for cell in getattr(function, "__closure__", None) or ():
            try:
                inner = cell.cell_contents
            except ValueError:  # best-effort: a name that is not bound yet
                continue
            if isinstance(inner, types.FunctionType) and inner not in pending:
                pending.append(inner)
    found = next((one for one in pending if getattr(one, "__module__", "") != getattr(own, "__module__", "")), own)
    code = getattr(found, "__code__", None)
    return repr(found) if code is None else f"{code.co_filename}:{code.co_firstlineno}"


class VisitCache:
    """What is remembered for the checks of one walk. Keys are those of the walk; a file is its place in the list that the cache was made with."""

    def __init__(self, visits: "Mapping[Hashable, tuple[Callable[..., Any], str]]", files: "Sequence[Path]") -> None:
        """*visits* holds the ``visit`` of each check, and the folders from which it names its files."""
        started = time.perf_counter()
        self._files = files
        self._paths = [os.fspath(path) for path in files]
        self._common = once_in_step(_Common, _Common)
        self._visits = visits
        self.checks: "dict[Hashable, _Remembered]" = {}
        self.without: "dict[Hashable, str]" = {}  # the checks that are not remembered, with the reason
        listing = Listing()  # of this moment: the walk itself asks the disk again
        for key, (visit, root) in visits.items():
            check = self._look_up(key, visit, root, listing)
            if check is not None:
                self.checks[key] = check
        self._names: "dict[int, int]" = {}  # the place of a file -> its name, 0 when it has none
        for place, path in enumerate(self._paths):
            name = self._common.known_name(path, listing)
            if name is not None:
                self._names[place] = name
        where = {name: place for place, name in self._names.items() if name}
        same: "dict[bytes, tuple[bytes, list[int]]]" = {}
        for check in self.checks.values():
            check.place_all(where, same)
        logger.debug("visit cache: %d of %d checks, ready after %.1f s", len(self.checks), len(visits), time.perf_counter() - started)

    def _look_up(self, key: Hashable, visit: "Callable[..., Any]", root: str, listing: Listing) -> Optional[_Remembered]:
        try:
            collected = Collected(visit)
            identity = Identity(collected, self._common.code)
            state = identity.of(visit)
            name = hashlib.sha256(f"{self._common.base} {root} {state}".encode()).hexdigest()
            check = _Remembered(name, state, collected, len(self._files), identity.asked)
            check.memos = [self._common.memo(function) for function in identity.memos]
            refused, data = self._common.store.read(check.identity) or (None, None)
            if refused is not None:
                raise NotSeparable(refused)
        except NotSeparable as why:
            self.without[key] = str(why)
            return None
        if data is not None:
            check.load(data, listing)
        return check

    def _found(self, place: int, name: int) -> None:
        self._names[place] = name
        if name:
            for check in self.checks.values():
                check.place(place, name)

    def turn_of(self, place: int) -> None:
        """The walk is at the file: read it when nobody could tell without that whether it is the same. Reading them all first would wait for a cold disk."""
        if place not in self._names:
            self._found(place, self._common.name(self._paths[place]))

    def has(self, key: Hashable, place: int) -> bool:
        """Whether the check *key* need not see the file."""
        check = self.checks.get(key)
        return check is not None and check.known[place] == 1

    def not_known_to_all(self, keys: "Iterable[Hashable]") -> bytes:
        """A byte for each file: 1 when one of the checks *keys* has to see it."""
        known = (1 << 8 * len(self._files)) - 1
        for key in keys:
            check = self.checks.get(key)
            known &= int.from_bytes(check.known, "big") if check is not None else 0
        return bytes(is_known ^ 1 for is_known in (known & int.from_bytes(b"\x01" * len(self._files), "big")).to_bytes(len(self._files), "big"))

    def known_now(self, key: Hashable) -> bytes:
        """A byte for each file: 1 when the check *key* need not see it."""
        check = self.checks.get(key)
        return bytes(len(self._files)) if check is None else bytes(check.known)

    def places_to_replay(self, key: Hashable) -> "list[int]":
        """The files that the check *key* need not see and has something to be told about, in the order of the walk."""
        check = self.checks.get(key)
        return [] if check is None else sorted(check.facts)

    def replay(self, key: Hashable, place: int) -> None:
        """Give the check what its visit of the file gave before."""
        check = self.checks[key]
        given = check.of(place)
        if given is not None:
            check.collected.add(pickle.loads(given), self._files[place])  # nosec B301  # deserialize-ok: see _Remembered.load

    def visit(self, key: Hashable, place: int, call: "Callable[[], None]") -> bool:
        """Let the check see the file, and remember what that gave when it depends on nothing else.

        False when the check has to start again without the cache: its visit was broken off after it had changed something that cannot be taken back."""
        check = self.checks.get(key)
        if check is None or check.refused is not None:
            call()
            return True
        for names in check.names:
            names.told.clear()
        for memo in check.memos:
            memo.before_visit()
        started = time.perf_counter()
        try:
            with _watch.over(self._paths[place]):
                added = check.collected.record(call, self._files[place])
            given = dumps(check.collected.written(added))
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as why:  # that of a check that fails, or of one that cannot be recorded: without the recorders it says which
            check.refused = f"{type(why).__name__}: {why}"
            if self._state_of(key, check) != check.state:
                return False
            check.failed = True
            call()
            check.failed = False
            return True
        finally:
            visiting[0] += time.perf_counter() - started
        check.collected.add(added, self._files[place])
        check.refused = _watch.asked
        for memo in check.memos:
            check.refused = memo.after_visit(check.refused)
        check.there.update((path, _what_is_at(path)) for path in _watch.there if path not in check.there)
        check.told.update(((number, name), was) for number, names in enumerate(check.names) for name, was in names.told.items())
        if check.refused is None and self._common.name_when_parsed(self._paths[place]) == self._names[place] != 0:
            check.changed = True
            check.learned(place, given)
        return True

    def _state_of(self, key: Hashable, check: _Remembered) -> str:
        try:
            return Identity(check.collected, self._common.code).of(self._visits[key][0])
        except NotSeparable:  # best-effort: it could be written down before, so a visit changed it
            return ""

    @contextlib.contextmanager
    def watching(self) -> "Iterator[None]":
        """For the time of the walk."""
        with _watch.ready():
            yield

    def save_if_possible(self) -> None:
        """:meth:`save`, where a store that cannot be written costs the next run its time and this one nothing."""
        try:
            self.save()
        except (OSError, sqlite3.Error) as exc:
            logger.warning("the results of this run are not remembered (%s): the next one checks every file again", exc)
        finally:
            if not in_step():
                self._common.close()

    def save(self) -> None:
        """Write what this walk learned; of a file that changed only the newest state is kept."""
        rows: "dict[str, _Row]" = {}
        current = {name for name in self._names.values() if name}
        for key, check in self.checks.items():
            if check.failed:
                continue
            if check.refused is None and check.changed and self._state_of(key, check) != check.state:
                check.refused = "a visit changes what the check holds"
            if check.refused is not None:
                self.without[key] = check.refused
                rows[check.identity] = check.identity, check.refused, None
            elif check.changed:
                beside = rows[check.identity][2] if check.identity in rows else self._common.store.written_since(check.identity, check.loaded)
                rows[check.identity] = check.identity, None, check.dump(self._names, current, beside)
        self._common.store.write(list(rows.values()), [check.identity for check in self.checks.values() if check.refused is None and not check.changed])
        for key, why in self.without.items():
            for tell in on_refused:
                tell(_made_at(self._visits[key][0]), why, len(self._files))


_off: "contextvars.ContextVar[bool]" = contextvars.ContextVar("py_ci_shared_visit_cache_off", default=False)


def own_memo() -> "contextlib.AbstractContextManager[None]":
    """Around what a visit asks of a memo of its own (or of a library that it loads), whose answer follows from the text of the visited file and the settings
    of the check: that is no other input, so the visit is remembered as if it had worked the answer out itself."""
    return _watch.aside()


def visit_is_running() -> bool:
    """Whether this process is in a visit, or in the making of an answer, that is remembered: what it reads then it does not read in the next run."""
    return _watch._file is not None


#: From here on the files of a walk are read ahead, and what they gave is remembered for a gate that runs by itself too.
MANY_FILES = 100


def cache_enabled() -> bool:
    """Whether results may be remembered between two runs."""
    return not _off.get() and not env_flag("PY_CI_SHARED_NO_CACHE")


class StartAgain(BaseException):
    """A gate has to be called again without the cache (see :meth:`VisitCache.visit`). Not an ``Exception``: the gate must not take it for one of its own."""


def call_gate(call: "Callable[[], _T]") -> "_T":
    """``call()``, a second time without the cache when it asks for that."""
    try:
        return call()
    except StartAgain:
        logger.debug("a gate starts again without the visit cache")
    return without_cache(call)


def without_cache(call: "Callable[[], _T]") -> "_T":
    """``call()`` with nothing remembered and nothing read from the cache."""
    token = _off.set(True)
    try:
        return call()
    finally:
        _off.reset(token)


def facts_of_files(files: "Sequence[Path]", facts_of: "Callable[[Path], _T]", root: object) -> "list[_T]":
    """``facts_of(path)`` for each of *files* in their order, remembered as :func:`visit_files` does: it may depend on nothing but the file and settings."""

    def read_all() -> "list[_T]":
        found: "list[_T]" = []

        def visit(path: Path) -> None:
            found.append(facts_of(path))

        visit_files(files, visit, root)
        return found

    return call_gate(read_all)


def visit_files(files: "Sequence[Path]", visit: "Callable[[Path], Any]", root: object) -> None:
    """Call *visit* for each of *files*, in step with the other gates of a shared pass, or give the gate what the same call gave it in an earlier run.

    *visit* is a function in the gate that puts what it learns from the file into the lists and dictionaries of the gate, and *root* is what the gate names
    files from. For a few files outside a shared pass nothing is remembered. The gate has to be called through :func:`call_gate`."""
    cache = None
    if (in_step() or len(files) >= MANY_FILES) and cache_enabled():
        try:
            cache = VisitCache({"": (visit, repr(root))}, files)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("the results of the last run cannot be read (%s): every file is checked again", exc)
    if cache is None:
        with read_ahead(files) as done_with:
            for path in paced(files, lambda path: path):
                visit(path)
                done_with(path)
        return
    changed = [path for place, path in enumerate(files) if not cache.has("", place)]
    with cache.watching(), read_ahead(changed) as done_with:
        for place, path in paced(list(enumerate(files)), lambda item: item[1]):
            cache.turn_of(place)
            if cache.has("", place):
                cache.replay("", place)
            elif not cache.visit("", place, lambda: visit(path)):  # noqa: B023 -- called at once
                raise StartAgain
            done_with(path)
    cache.save_if_possible()


def remembered_over(files: "Sequence[Path]", make: "Callable[[], _T]", root: object) -> "_T":
    """``make()``, which reads *files* and works out one answer from all of them, or the answer of an earlier run over the same files with the same content.

    For the end of a gate whose facts of one file hang on those of another. *make* may depend on nothing but the files and the settings in its closure; when it
    asks for more, or its answer cannot be written down, it runs every time. The answer is a new object each time. *make* may ask for another answer of this
    kind, over files that are among its own."""
    if not cache_enabled() or not files:
        return make()
    with _watch.aside(), common_store() as common:
        if common is not None:
            return _answer_over(common, [os.fspath(path) for path in files], make, root)
    return make()


@contextlib.contextmanager
def common_store() -> "Iterator[Optional[_Common]]":
    """What the caches of this pass share, or one for the block alone; None when it cannot be opened."""
    try:
        common = once_in_step(_Common, _Common)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("the results of the last run cannot be read (%s): an answer is worked out again", exc)
        common = None
    try:
        yield common
    finally:
        if common is not None and not in_step():
            common.close()


#: A gate by itself opens the store for the one answer, which takes as long as reading a workflow of this many characters.
_LONG_TEXT = 200_000


def remembered_parse(parse: "Callable[[str], _T]", text: str, version: str = "", least: int = 3_000) -> "_T":
    """``parse(text)``, or what it gave in an earlier run: a lock file of three megabytes takes a second to parse, and half a dozen gates read it.

    *parse* is a function of a module, and its answer follows from the text and from *version*, the version of the library behind it. Its exceptions are not
    remembered, and neither is what it makes of a text shorter than *least*."""
    if len(text) < (least if in_step() else _LONG_TEXT) or not cache_enabled():
        return parse(text)
    with _watch.aside(), common_store() as common:
        if common is None:
            return parse(text)
        named = f"{common.base} {parse.__module__}.{parse.__qualname__} {version} "
        identity = hashlib.sha256(named.encode() + text.encode("utf-8", "surrogatepass")).hexdigest()
        try:
            _, data = common.store.read(identity) or (None, None)
            if data is not None:
                answer: _T = pickle.loads(zlib.decompress(data))  # nosec B301  # deserialize-ok: this user's own runs wrote it
                common.store.note_use(identity)
                return answer
        except _NOT_READ as exc:
            logger.warning("a remembered document cannot be read (%s): it is parsed again", exc)
        answer = parse(text)
        try:
            common.store.write([(identity, None, zlib.compress(pickle.dumps(answer, pickle.HIGHEST_PROTOCOL), 1))], [])
        except _NOT_WRITTEN as exc:
            logger.debug("a document is not remembered: %s: %s", type(exc).__name__, exc)
        return answer


_NOT_READ = (sqlite3.Error, zlib.error, pickle.UnpicklingError, EOFError, ValueError, TypeError, AttributeError, ImportError)
_NOT_WRITTEN = (OSError, sqlite3.Error, pickle.PicklingError, TypeError, AttributeError, RecursionError)


def _answer_over(common: _Common, paths: "list[str]", make: "Callable[[], _T]", root: object) -> "_T":
    listing = Listing()
    known = [common.known_name(path, listing) for path in paths]
    names = [common.name(path) if name is None else name for path, name in zip(paths, known)]
    try:
        written = Identity(Collected(make), common.code)
        state = f"{written.of(make)} {[names.all_of_them() for names in written.asked]}"
    except NotSeparable as why:
        logger.debug("an answer is not remembered: %s", why)
        return make()
    identity = hashlib.sha256(f"{common.base} {root!r} {state} {names}".encode()).hexdigest()
    try:
        _, data = common.store.read(identity) or (None, None)
        if data is not None:
            answer, there = pickle.loads(zlib.decompress(data))  # nosec B301  # deserialize-ok: this user's own runs wrote it
            if all(listing.kind(path) == was for path, was in there.items()):
                common.store.note_use(identity)
                logger.debug("a remembered answer over %d files", len(paths))
                return answer  # type: ignore[no-any-return]
    except _NOT_READ as exc:
        logger.warning("a remembered answer cannot be read (%s): it is worked out again", exc)
    with _watch.ready(), _watch.apart() as seen:
        with _watch.over(paths[0], frozenset(paths)):
            answer = make()
        asked, there = seen.asked, {path: _what_is_at(path) for path in seen.there}
    if asked is not None or 0 in names or [common.name_when_parsed(path) for path in paths] != names:
        logger.debug("an answer is not remembered: %s", asked or "a file changed")
        return answer
    try:
        common.store.write([(identity, None, zlib.compress(pickle.dumps((answer, there), pickle.HIGHEST_PROTOCOL), 1))], [])
    except _NOT_WRITTEN as exc:
        logger.debug("an answer is not remembered: %s: %s", type(exc).__name__, exc)
    return answer
