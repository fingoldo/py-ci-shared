"""Reading and parsing source files: one decoder, one parser, one cache.

Two defects were repeated across ~40 gates (audit 2026-09-24 MP-1, MP-2, TZ-4, ARCH-17):

* ``path.read_text(encoding="utf-8")`` keeps a UTF-8 BOM as U+FEFF, ``ast.parse`` rejects it, and the gate's
  ``except SyntaxError: continue`` then dropped the file. Every file saved by a Windows editor with a BOM passed
  every AST gate vacuously.
* Any other decode or syntax error was skipped the same way, so a file using syntax newer than the running
  interpreter was never checked at all.

Here a ``.py`` file is decoded exactly as the interpreter would decode it (``tokenize.detect_encoding``: BOM,
PEP 263 cookie, UTF-8 default), any other file as ``utf-8-sig``, and every failure is a typed exception carrying
the path and line. Whether an unparsable file fails the gate is then a decision made once, in ``scan``.
"""

from __future__ import annotations

import ast
import codecs
import contextlib
import functools
import hashlib
import io
import os
import re
import sys
import threading
import time
import tokenize
import unicodedata
import warnings
import weakref
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any, Optional, Union

from .env_values import env_number
from .errors import SourceParseError, SourceReadError
from .lockstep import in_step, once_in_step, pass_is_running
from .node_index import nodes_of, tree_memo

PathLike = Union[str, "os.PathLike[str]"]

_PYTHON_SUFFIXES = frozenset({".py", ".pyi", ".pyw"})

# resolved path -> (content digest, source, tree), the entry used last at the end. One entry per path: a changed file replaces its entry
# rather than accumulating stale ones, so the cache is bounded by the corpus size. Keyed on the bytes, not on
# mtime and size: a same-size rewrite inside one mtime tick would otherwise serve the old tree.
_CACHE: "OrderedDict[str, tuple[bytes, str, ast.Module]]" = OrderedDict()
_LOCK = threading.RLock()  # re-entrant, for a helper that takes it again while its caller holds it
_FILTERS = threading.Lock()  # warning filters belong to the process: two threads that swap them at once can leave the wrong ones behind

# key of an entry of ``_CACHE`` -> estimated resident bytes of the entry (its text, its tree and what ``node_index`` derives from the tree:
# ``memory.TREE_BYTES_PER_SOURCE_BYTE`` per character), and their sum. When the sum passes the budget (``memory.parse_cache_budget_bytes``) the entries used
# longest ago go: the trees are cheap to rebuild, and a process that scanned two corpora holds gigabytes of them (mlframe: 2.8 GB of trees and 1.3 GB of derived
# tables for src + tests), which a pool of workers multiplies.
_COST: dict[str, int] = {}
_COST_TOTAL = 0

# The entries used last stay whatever the budget is. A gate asks for the tree of the file it works on several times and parses what that file imports in
# between, and whatever it keeps about a tree (``id(node)``, a weak reference) means nothing in a second tree of the same file.
_ALWAYS_KEPT = 8

# key and digest of an entry -> its tree, for as long as anybody holds that tree: a file asked for again after its entry was dropped gets the tree in use.
_IN_USE: "weakref.WeakValueDictionary[str, ast.Module]" = weakref.WeakValueDictionary()

# path as given -> (stat signature, time it was read, cache key, digest). A stable file is recognised by its stat alone, without reading, hashing or resolving it again:
# a gate suite asks for each of a few thousand files tens of times. The signature is trusted only when the file's mtime is older than the moment it was read by more than
# ``_RACY_NS`` (the rule git applies to its index): a file rewritten inside the timestamp granularity of the read would otherwise keep its old signature, and falls to the
# digest comparison below instead.
_FAST: dict[str, tuple[tuple[int, int, int, int], int, str, bytes]] = {}
_RACY_NS = 3_000_000_000
_RESOLVED: dict[str, Path] = {}
# folder -> how often a path in it was resolved, then its real path and the regular files that it holds
_FOLDERS: "dict[str, Union[int, tuple[Path, frozenset[str]]]]" = {}
_ASKED_BEFORE_LISTING = 3

# module text -> key of its entry in ``_CACHE``, for gates handed a source STRING rather than a path (the same module is judged by many gates in one run).
# Only module-sized text is kept: a comment body or a one-line annotation is parsed afresh, so the table never fills with snippets.
_TEXT_KEYS: dict[str, str] = {}
_TEXT_KEY = "text:"
_TEXT_MIN_CHARS = 1000


def _resolved_from_listing(absolute: str) -> Optional[Path]:
    """The real path of a regular file whose folder was asked about before, from one listing of that folder; None for anything else, which is then resolved on its own.
    The caller holds ``_LOCK``.

    Resolving a file opens it, and on Windows a virus scanner looks at each file that is opened; a listing says for hundreds of files at once that they are no links and how
    they are spelled."""
    folder, name = os.path.split(absolute)
    asked = _FOLDERS.get(folder)
    if asked is None:
        _FOLDERS[folder] = 1
        return None
    if isinstance(asked, int):
        if asked < _ASKED_BEFORE_LISTING:
            _FOLDERS[folder] = asked + 1
            return None
        from .visit_cache import own_memo  # it reads files through this module

        try:
            with own_memo(), os.scandir(folder) as entries:  # what a visit learns from it is the real path of its own file
                names = frozenset(entry.name for entry in entries if entry.is_file(follow_symlinks=False))
        except OSError:  # best-effort: the folder is gone or closed to us, and each path is resolved on its own
            names = frozenset()
        asked = _FOLDERS[folder] = (Path(folder).resolve(), names)
    real, names = asked
    return real / name if name in names else None


def resolve_cached(path: PathLike) -> Path:
    """``Path(path).resolve()`` remembered for the process (cleared with the parse cache): resolving one path costs a few system calls, and gates resolve each file dozens of times."""
    spelled = os.fspath(path)
    try:
        return _RESOLVED[spelled]  # at once: only an absolute path is kept under its bare spelling, and to ask whether it is one costs more than the answer
    except KeyError:
        pass
    key = spelled if os.path.isabs(spelled) else f"{os.getcwd()}|{spelled}"  # a relative path resolves against the working directory
    with _LOCK:
        hit = _RESOLVED.get(key)
        if hit is None:
            absolute = os.path.abspath(spelled)
            hit = _resolved_from_listing(absolute) or Path(absolute).resolve()  # anchor first: Windows resolve() can leave a relative, missing path relative
            if isinstance(path, Path) and os.fspath(hit) == spelled:
                hit = path  # one object for each file, not a second one that says the same
            _RESOLVED[key] = hit
    return hit


# path as given -> (stat signature, time it was read, bytes). One process-wide copy of a file's bytes for every reader (parse, text gates, content hashing): a gate suite used to open each file ~14 times,
# and an open is the slow part on NTFS with a virus scanner (audit 2026-11-04 35-F3). Trusted under the same racy-timestamp rule as ``_FAST``; files over ``_BYTES_MAX_FILE`` are never kept and
# the ones read first go when the table passes :func:`_bytes_budget`, so memory is bounded whatever the corpus.
_BYTES: dict[str, tuple[tuple[int, int, int, int], int, bytes]] = {}
_BYTES_TOTAL = 0
_BYTES_MAX_FILE = 4_000_000
_BYTES_MAX_TOTAL = 64_000_000
_BYTES_MAX_IN_PASS = 3_000_000  # a shared pass is over with a file before the next one: this is room for what it reads ahead

# A file larger than this is refused by the scanning readers (read_source, read_text_if_not_binary, parse_source) instead of being read whole: a 260 MiB
# file took 780 MiB peak to parse (audit 51-T2). Override with PY_CI_SHARED_MAX_SCANNED_BYTES for a legitimately huge generated module: read when a file
# is, not at import, where a typo in it stopped every pytest run on the machine that loads the plugin.
MAX_SCANNED_BYTES = 16 * 1024 * 1024


#: digest of a text -> its comments, oldest first. The digest and not the text is the key: thousands of remembered texts took five times the memory of their comments.
_COMMENTS: "dict[bytes, tuple[tuple[int, str], ...]]" = {}
_COMMENTS_MAX = 8192  # above the 512 files that thrashed on corpora of 2,000+ files (48-T5)
_COMMENTS_MAX_IN_PASS = 64  # the checks of a shared pass read a file one after another
_COMMENTS_LOCK = threading.Lock()


# A string literal or a comment, whichever comes first. Its strings end at the first closing quote, which is how they are read before Python 3.12.
_STRING_OR_COMMENT = re.compile(
    r"""#[^\n]*"""
    r'''|"""[^"\\]*(?:(?:\\.|"(?!""))[^"\\]*)*"""'''
    r"""|'''[^'\\]*(?:(?:\\.|'(?!''))[^'\\]*)*'''"""
    r'''|"[^"\\\n]*(?:\\.[^"\\\n]*)*"'''
    r"""|'[^'\\\n]*(?:\\.[^'\\\n]*)*'""",
    re.DOTALL,
)


def _comments_by_pattern(source: str) -> "Iterator[tuple[int, str]]":
    """The comments of *source*, which parses. The tokenizer of Python 3.11 is written in Python and takes twenty times as long."""
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    line, counted = 1, 0
    for match in _STRING_OR_COMMENT.finditer(text):
        if text[match.start()] == "#":
            line += text.count("\n", counted, match.start())
            counted = match.start()
            yield line, match.group()


def _comments_by_tokens(source: str) -> "Iterator[tuple[int, str]]":
    return ((tok.start[0], tok.string) for tok in tokenize.generate_tokens(io.StringIO(source, newline=None).readline) if tok.type == tokenize.COMMENT)


def comment_tokens(source: str, *, parses: bool = False) -> tuple[tuple[int, str], ...]:
    """``(line, text)`` of every COMMENT token of *source*, in token order (``text`` keeps its ``#``).

    Several gates read the comments of the same file in one process, so the tokenizer runs once per source; a source that does not
    tokenize raises the tokenizer's error, and that error is not cached, so every caller sees it. The lines are numbered as ``ast`` numbers
    them: a lone CR ends one too. With *parses* the caller has a syntax tree of *source*, so there is no error to raise and a quicker way."""
    key = hashlib.blake2b(source.encode("utf-8", "surrogatepass"), digest_size=16).digest()
    with _COMMENTS_LOCK:
        known = _COMMENTS.get(key)
    if known is None:
        known = tuple(_comments_by_pattern(source) if parses and sys.version_info < (3, 12) else _comments_by_tokens(source))
        limit = min(_COMMENTS_MAX, _COMMENTS_MAX_IN_PASS) if pass_is_running() else _COMMENTS_MAX
        with _COMMENTS_LOCK:
            if key not in _COMMENTS:  # another thread may have read the same text meanwhile
                while len(_COMMENTS) >= limit:
                    del _COMMENTS[next(iter(_COMMENTS))]
                _COMMENTS[key] = known
    return known


_SOURCE_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")


@functools.lru_cache(maxsize=8)
def source_lines(source: str) -> tuple[str, ...]:
    """*source* split the way ``ast`` positions count lines (CRLF, CR and LF each end one), endings kept.

    Memoised on the text: ``ast.get_source_segment`` re-splits the whole source on every call, which made gates that slice one
    segment per function quadratic in the functions of a file (audit 2026-11-16 48-T1)."""
    return tuple(_SOURCE_LINE.findall(source))


def text_lines(source: str) -> list[str]:
    """The lines of *source* without their endings, numbered as ``ast`` numbers them.

    ``str.splitlines`` also ends a line at a form feed, U+0085, U+2028 and some control characters, so behind one of those every line number of a node
    points at the wrong line: a marker is not found, or the one of another statement is."""
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return lines if lines[-1] else lines[:-1]


def segment(lines: "tuple[str, ...] | list[str]", node: ast.AST) -> Optional[str]:
    """``ast.get_source_segment`` over already-split *lines* (see ``source_lines``); ``None`` when *node* has no position."""
    end_lineno: Optional[int] = getattr(node, "end_lineno", None)
    end_col: Optional[int] = getattr(node, "end_col_offset", None)
    if end_lineno is None or end_col is None:
        return None
    first: int = getattr(node, "lineno", 1) - 1
    last: int = end_lineno - 1
    col: int = getattr(node, "col_offset", 0)
    if first == last:
        return lines[first].encode()[col:end_col].decode()
    head = lines[first].encode()[col:].decode()
    tail = lines[last].encode()[:end_col].decode()
    return head + "".join(lines[first + 1 : last]) + tail


def source_segment(source: str, node: ast.AST) -> Optional[str]:
    """``ast.get_source_segment(source, node)`` without re-splitting *source* on every call."""
    return segment(source_lines(source), node)


@functools.lru_cache(maxsize=8)
def code_lines(source: str) -> tuple[str, ...]:
    """:func:`source_lines` without the comments; the code keeps its columns.

    For a rule that takes a word of the text as evidence that the code is right: ``# TODO: ties get different ranks`` names what the code does
    not do."""
    lines = list(source_lines(source))
    try:
        comments = comment_tokens(source)
    except (SyntaxError, tokenize.TokenError):  # best-effort: text that does not tokenize keeps its comments, as before
        return tuple(lines)
    for number, comment in comments:
        before, _, after = lines[number - 1].rpartition(comment)
        lines[number - 1] = before + after
    return tuple(lines)


def _blank(lines: "list[str]", node: ast.expr) -> None:
    """Overwrite the text of *node* with spaces, so that the positions behind it stay right."""
    first, last = node.lineno - 1, (node.end_lineno or node.lineno) - 1
    for index in range(first, last + 1):
        raw = lines[index].encode()
        start = node.col_offset if index == first else 0
        end = (node.end_col_offset or len(raw)) if index == last else len(raw.rstrip(b"\r\n"))
        lines[index] = (raw[:start] + b" " * (end - start) + raw[end:]).decode()


#: Where one string literal ends and the next begins with nothing but white space between them.
_ADJACENT = re.compile(r"""("{3}|'{3}|"|')[ \t\r\n\\]+[bBfFrRuU]{0,2}\1""")


def code_text(source: str, *nodes: ast.AST) -> str:
    """The source of *nodes* without comments and docstrings, spelled out, adjacent literals joined (``"wt" "ree"`` is ``"wtree"``), a blank line between
    two nodes: where a rule may look for a word that clears the code (see :func:`code_lines` and :func:`spelled_out`)."""
    lines = list(code_lines(source))
    for node in nodes:
        for statement in nodes_of(node, ast.Expr):
            if isinstance(statement.value, ast.Constant) and isinstance(statement.value.value, str):
                _blank(lines, statement.value)
    # The position of a function or a class begins behind its decorators, and these hold code too: ``@query("UPDATE ...")``.
    texts = ["\n".join(segment(lines, part) or "" for part in (*getattr(node, "decorator_list", ()), node)) for node in nodes]
    return spelled_out("\n\n".join(_ADJACENT.sub("", text) for text in texts))


_ESCAPED = re.compile(r"\\\\|\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|([0-7]{1,3})|N\{([^}\n]+)\}|\r?\n)")
_BEYOND_ASCII = re.compile(r"[^\x00-\x7f]+")


def _unescaped(match: "re.Match[str]") -> str:
    """What one escape of a string literal stands for; an escaped backslash stays as it is, a line continued inside the literal joins."""
    two, four, eight, octal, name = match.groups()
    if name:
        try:
            return unicodedata.lookup(name)
        except KeyError:  # best-effort: no such character, so the text is no literal Python would accept
            return ""
    digits = two or four or eight
    if digits or octal:
        code = int(digits, 16) if digits else int(octal, 8)
        return chr(code) if code <= sys.maxunicode else ""
    return match.group() if match.group() == "\\\\" else ""


def spelled_out(source: str) -> str:
    """*source* with the escapes decoded and the letters of its names as Python reads them (NFKC): the text in which to look a word up.

    For a gate that skips a file because its text does not hold a word: ``"\\x2ftmp"`` is ``/tmp`` and ``ｅnviron`` is ``environ``, and the raw text holds
    neither. Positions move, so nothing else may be read from the result. A word split over two adjacent literals (``"/t" "mp"``) stays split."""
    return _spelled_out(source) if "\\" in source or not source.isascii() else source


@functools.lru_cache(maxsize=16)  # forty gates of a shared pass ask about the text of one file, one after another
def _spelled_out(source: str) -> str:
    text = _ESCAPED.sub(_unescaped, source) if "\\" in source else source
    return text if text.isascii() else _BEYOND_ASCII.sub(lambda run: unicodedata.normalize("NFKC", run.group()), text)


_WORD = re.compile(r"\w+")
#: An escape that ends a word: ``"a\\nopen"`` holds the word ``open``. In a raw text the same letters begin one, so both readings count.
_BLANK_ESCAPE = re.compile(r"\\[abfnrtv]")


def words_of(tree: ast.Module, source: str) -> "frozenset[str]":
    """The words of *source*, spelled as Python reads them, remembered with its *tree*."""

    def build() -> "frozenset[str]":
        text = spelled_out(source)
        words = set(_WORD.findall(text))
        if "\\" in text:
            words.update(_WORD.findall(_BLANK_ESCAPE.sub(" ", text)))
        return frozenset(words)

    return tree_memo(tree, "py_ci_shared.words", build)


#: The audit event of a file that is asked for here: one that comes from memory opens nothing, and the visit cache has to know of it all the same.
READ_EVENT = "py_ci_shared.read"


def stat_once(path: str) -> os.stat_result:
    """``os.stat``; the gates of a shared pass, which are all at the same file, get the answer that the first of them got.

    Two hundred gates that each asked about each of twelve thousand files spent minutes on it."""
    if not in_step():
        return os.stat(path)
    last: "dict[str, os.stat_result]" = once_in_step(stat_once, dict)
    known = last.get(path)
    if known is None:
        known = os.stat(path)
        last.clear()  # the pass has gone on to the next file
        last[path] = known
    return known


def read_bytes_cached(path: PathLike) -> bytes:
    """``Path(path).read_bytes()`` served from a process-wide cache while the file's stat signature (mtime, size, inode, ctime) is unchanged and old enough to trust.

    Raises ``OSError`` exactly as ``read_bytes`` does. A file modified in the last few seconds is read from disk every time, so an edit-then-rescan never sees stale bytes.
    """
    spath = os.fspath(path)
    sys.audit(READ_EVENT, spath)
    try:
        st = stat_once(spath)
    except OSError:  # best-effort: the retry below re-raises the real OSError, nothing is swallowed
        return Path(spath).read_bytes()
    sig = _stat_sig(st)
    cached = _cached_bytes(spath, sig, st.st_mtime_ns)
    if cached is not None:
        return cached
    raw = Path(spath).read_bytes()
    read_ns = time.time_ns()
    if len(raw) <= _BYTES_MAX_FILE:
        _store_bytes(spath, sig, read_ns, raw)
    return raw


def _stat_sig(st: os.stat_result) -> "tuple[int, int, int, int]":
    """mtime, size, inode and ctime: ``os.utime`` can restore an mtime but not the inode-change time (POSIX), so a same-size rewrite
    with a preserved mtime is still noticed there. On Windows ``st_ctime_ns`` is the creation time, which a rewrite does not change."""
    return (st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns)


def _cached_bytes(spath: str, sig: tuple[int, int, int, int], mtime_ns: int) -> Optional[bytes]:
    with _LOCK:
        hit = _BYTES.get(spath)
        if hit is not None and hit[0] == sig and hit[1] - mtime_ns > _RACY_NS:
            return hit[2]
    return None


def _store_bytes(spath: str, sig: tuple[int, int, int, int], read_ns: int, raw: bytes) -> None:
    global _BYTES_TOTAL
    with _LOCK:
        old = _BYTES.pop(spath, None)
        if old is not None:
            _BYTES_TOTAL -= len(old[2])
        limit = min(_BYTES_MAX_TOTAL, _BYTES_MAX_IN_PASS) if pass_is_running() else _BYTES_MAX_TOTAL
        while _BYTES and _BYTES_TOTAL + len(raw) > limit:
            _BYTES_TOTAL -= len(_BYTES.pop(next(iter(_BYTES)))[2])
        _BYTES[spath] = (sig, read_ns, raw)
        _BYTES_TOTAL += len(raw)


def _decode(path: Path, raw: bytes) -> str:
    if path.suffix.lower() in _PYTHON_SUFFIXES:
        try:
            encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
        except SyntaxError as exc:  # an unknown or conflicting coding cookie, or (3.12+) a NUL byte
            if "null bytes" in (exc.msg or ""):
                raise SourceParseError(path, exc.msg, exc.lineno) from exc
            raise SourceReadError(path, f"bad encoding declaration: {exc.msg}", exc.lineno) from exc
    else:
        encoding = "utf-8-sig"
    try:
        text = raw.decode(encoding)
    except (UnicodeDecodeError, LookupError) as exc:
        line = raw[: getattr(exc, "start", 0)].count(b"\n") + 1 if isinstance(exc, UnicodeDecodeError) else None
        raise SourceReadError(path, f"not valid {encoding}: {exc}", line) from exc
    # detect_encoding reports "utf-8-sig" only when the BOM is present; a BOM after a cookie is still stripped.
    return text[1:] if text.startswith("\ufeff") else text


def _read_scanned(p: Path) -> bytes:
    """The bytes of *p* for a scanning reader: a file over ``MAX_SCANNED_BYTES`` is a typed error, never read whole (audit 51-T2)."""
    try:
        size = stat_once(os.fspath(p)).st_size
    except OSError as exc:
        raise SourceReadError(p, f"cannot read: {exc.strerror or exc}") from exc
    limit = env_number("PY_CI_SHARED_MAX_SCANNED_BYTES", int, least=1, unit="a whole number of bytes") or MAX_SCANNED_BYTES
    if size > limit:
        raise SourceReadError(p, f"larger than {limit} bytes, not scanned (PY_CI_SHARED_MAX_SCANNED_BYTES sets the limit)")
    try:
        return read_bytes_cached(p)
    except OSError as exc:
        raise SourceReadError(p, f"cannot read: {exc.strerror or exc}") from exc


_READERS = 8


def _is_parsed(path: Path) -> bool:
    """Whether the tree of *path* is in memory, so that nobody will ask for its bytes."""
    with _LOCK:
        known = _FAST.get(os.fspath(path))
        return known is not None and known[2] in _CACHE


class _Readers:
    """The threads of :func:`read_ahead`."""

    def __init__(self, paths: "list[Path]", ahead: int) -> None:
        self._own = set(map(os.fspath, paths))
        self._waiting = iter(paths)
        self._turn = threading.Lock()  # an iterator serves one thread at a time
        self._room = threading.Semaphore(ahead)
        self._stopped = threading.Event()
        self._threads = [threading.Thread(target=self._read, name=f"py-ci-shared-read-ahead-{number}", daemon=True) for number in range(_READERS)]
        for thread in self._threads:
            thread.start()

    def _next(self) -> Optional[Path]:
        self._room.acquire()
        with self._turn:
            return None if self._stopped.is_set() else next(self._waiting, None)

    def _read(self) -> None:
        while (path := self._next()) is not None:
            if not _is_parsed(path):
                with contextlib.suppress(SourceReadError):  # best-effort: the walk reads the file itself and reports it
                    _read_scanned(path)

    def done_with(self, path: Path) -> None:
        if os.fspath(path) in self._own:
            self._room.release()

    def stop(self) -> None:
        self._stopped.set()
        self._room.release(len(self._threads))
        for thread in self._threads:
            thread.join()


@contextlib.contextmanager
def read_ahead(paths: "Iterable[Path]", ahead: int = 64) -> "Iterator[Callable[[Path], object]]":
    """Read *paths* in a few threads, at most *ahead* files before the caller, who calls the yielded function with each file it is done with.

    The bytes wait in the cache of :func:`read_bytes_cached`, so a walk that parses the files one by one does not stand still while a slow disk seeks. A disk that has
    several requests at once takes them in the order that it passes them in. Of the walks of a shared pass, which are all at the same file, the first reads it."""
    todo = list(paths)
    if in_step():
        taken: "set[str]" = once_in_step(read_ahead, set)
        todo = [path for path in todo if os.fspath(path) not in taken]
        taken.update(map(os.fspath, todo))
    if len(todo) < _READERS:
        yield lambda path: None
        return
    readers = _Readers(todo, ahead)
    try:
        yield readers.done_with
    finally:
        readers.stop()


def read_source(path: PathLike) -> str:
    """The text of *path*, decoded the way Python would decode it, BOM stripped.

    Raises :class:`SourceReadError` for a missing/unreadable file, a file over ``MAX_SCANNED_BYTES``, or undecodable bytes; never returns a lossy
    decode (no ``errors="ignore"``/``"replace"``), because a gate reading mojibake reports on text that is not
    in the file.
    """
    p = Path(path)
    return _decode(p, _read_scanned(p))


#: Bytes probed for a NUL when deciding whether a file is binary; the same window git uses.
_BINARY_PROBE_BYTES = 8000


#: Byte-order marks of the encodings whose text is full of NUL bytes. UTF-32 comes first: its little-endian mark begins with the one of UTF-16.
_WIDE_MARKS = ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))


def wide_text(raw: bytes) -> Optional[str]:
    """The text of UTF-16 or UTF-32 bytes that start with a byte-order mark (what a redirect in Windows PowerShell 5.1 writes), else ``None``."""
    for mark, encoding in _WIDE_MARKS:
        if raw.startswith(mark):
            try:
                text = raw.decode(encoding)
            except UnicodeDecodeError:  # best-effort: a binary file that happens to start with these bytes
                continue
            return None if "\0" in text else text
    return None


def read_text_if_not_binary(path: PathLike) -> Optional[str]:
    """The decoded text of *path*, or ``None`` when its first bytes hold a NUL (a binary file: an image, an archive, a profile).

    Binary files are not text and not unreadable text, so a gate reading a text corpus skips them instead of reporting them. UTF-16 and UTF-32 text
    with a byte-order mark is text. Undecodable text still raises :class:`SourceReadError`. Shares the bytes cache with :func:`read_source`: one open per file.
    """
    p = Path(path)
    raw = _read_scanned(p)
    if b"\x00" in raw[:_BINARY_PROBE_BYTES]:
        return wide_text(raw)
    return _decode(p, raw)


def read_named_text(path: PathLike) -> str:
    """The text of a file that a gate chose by its name (``*.sh``, ``Dockerfile``), where :func:`read_text_if_not_binary` would say "not text".

    Under such a name nothing but text is expected, so a NUL byte is a :class:`SourceReadError`: a gate that skipped the file would call it clean."""
    text = read_text_if_not_binary(path)
    if text is None:
        raise SourceReadError(Path(path), "holds a NUL byte, so it was not read as text", 1)
    return text


@contextlib.contextmanager
def no_compiler_warnings() -> Iterator[None]:
    """What Python says about scanned source (an invalid escape, ``x is "a"``) is no business of a gate: it was printed once for each run, and where a test run
    turns warnings into errors ``ast.parse`` refused the file, which then counted as unparsable."""
    with _FILTERS, warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


def _parse(text: str, filename: str, mode: str) -> Any:
    """``ast.parse`` under :func:`no_compiler_warnings`. A text that is nested too deeply for the parser (a sum of 3,000 terms in a generated file) is a
    ``SyntaxError``, like every other text that it cannot read: its own RecursionError or MemoryError ended the whole scan and named no file."""
    with no_compiler_warnings():
        try:
            return ast.parse(text, filename=filename, mode=mode)
        except (RecursionError, MemoryError) as exc:
            raise SyntaxError(f"nested too deeply for the parser ({type(exc).__name__})") from exc


def quiet_parse(text: str, filename: str = "<unknown>") -> ast.Module:
    """The tree of module *text*, and one of the caller's own. :func:`parse_text` shares its trees."""
    tree: ast.Module = _parse(text, filename, "exec")
    return tree


def parse_expression(text: str) -> ast.expr:
    """The expression that *text* is, such as a quoted annotation. Raises ``SyntaxError`` for any other text."""
    body: ast.expr = _parse(text, "<unknown>", "eval").body
    return body


#: Called with the path of every file that is parsed, not one that the cache answers for. Set by :mod:`py_ci_shared.meta_memory_budget`.
_on_parse: "list[Callable[[Path], None]]" = []


def _parse_text(path: Path, text: str) -> ast.Module:
    for told in _on_parse:
        told(path)
    try:
        return quiet_parse(text, str(path))
    except SyntaxError as exc:
        raise SourceParseError(path, exc.msg or "invalid syntax", exc.lineno) from exc
    except ValueError as exc:  # "source code string cannot contain null bytes" before 3.12
        raise SourceParseError(path, str(exc)) from exc


def _fast_lookup(spath: str, sig: "Optional[tuple[int, int, int, int]]", mtime_ns: int) -> "Optional[tuple[str, ast.Module]]":
    """The cached ``(source, tree)`` of a file whose stat signature is unchanged and old enough to trust (see ``_RACY_NS``), else ``None``."""
    if sig is None:
        return None
    with _LOCK:
        fast = _FAST.get(spath)
        if fast is None or fast[0] != sig or fast[1] - mtime_ns <= _RACY_NS:
            return None
        hit = _CACHE.get(fast[2])
        if hit is not None and hit[0] == fast[3]:
            _CACHE.move_to_end(fast[2])
            return hit[1], hit[2]
    return None


def _fast_store(spath: str, sig: "Optional[tuple[int, int, int, int]]", read_ns: int, key: str, digest: bytes) -> None:
    """Remember the stat signature a file was read under."""
    if sig is not None:
        with _LOCK:
            _FAST[spath] = (sig, read_ns, key, digest)


def parse_source(path: PathLike) -> tuple[str, ast.Module]:
    """``(source, tree)`` for *path*, from the in-process cache when the file is unchanged.

    The cache key is (resolved path, digest of the file's bytes): a gate suite that runs forty gates over one
    package parses it once, and an edited file is re-parsed however quickly it was rewritten. The returned tree is
    SHARED between callers; treat it as read-only. An unchanged file never has two trees in use: whoever asks for it
    while the first is held gets the first, also when the cache has dropped it.
    """
    spath = os.fspath(path)
    sys.audit(READ_EVENT, spath)
    try:
        st = stat_once(spath)
    except OSError:
        st = None
    sig = _stat_sig(st) if st is not None else None
    stable = _fast_lookup(spath, sig, st.st_mtime_ns if st is not None else 0)
    if stable is not None:
        return stable
    p = Path(path)
    raw = _read_scanned(p)
    try:
        read_ns = time.time_ns()
        key = str(resolve_cached(path))
    except OSError as exc:
        raise SourceReadError(p, f"cannot read: {exc.strerror or exc}") from exc
    digest = hashlib.blake2b(raw, digest_size=16).digest()
    _fast_store(spath, sig, read_ns, key, digest)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit is not None and hit[0] == digest:
            _CACHE.move_to_end(key)
            return hit[1], hit[2]
        text = _decode(p, raw)
        in_use = f"{key}:{digest.hex()}"
        tree = _IN_USE.get(in_use) or _parse_text(p, text)
        _IN_USE[in_use] = tree
        _keep(key, (digest, text, tree))
    return text, tree


def _keep(key: str, entry: "tuple[bytes, str, ast.Module]") -> None:
    """Put *entry* into the cache and make room for it (the caller holds ``_LOCK``)."""
    from .memory import TREE_BYTES_PER_SOURCE_BYTE, parse_cache_budget_bytes

    global _COST_TOTAL
    cost = len(entry[1]) * TREE_BYTES_PER_SOURCE_BYTE
    _COST_TOTAL += cost - _COST.get(key, 0)
    _COST[key] = cost
    _CACHE[key] = entry
    _CACHE.move_to_end(key)
    budget = parse_cache_budget_bytes()
    if budget is not None and _COST_TOTAL > budget:
        _make_room(budget)


def _make_room(budget: int) -> None:
    """Drop the entries that were used longest ago until half of *budget* is free, never the last :data:`_ALWAYS_KEPT`."""
    global _COST_TOTAL
    for key in list(_CACHE)[:-_ALWAYS_KEPT]:
        if _COST_TOTAL <= budget // 2:
            break
        _, text, _ = _CACHE.pop(key)
        _COST_TOTAL -= _COST.pop(key)
        if key.startswith(_TEXT_KEY):
            del _TEXT_KEYS[text]
        _FAST.pop(key, None)  # says nothing without the entry


def parse_text(text: str, filename: str = "<unknown>") -> ast.Module:
    """The AST of module *text*, shared between callers while the text is the same (module-sized text only); the tree is READ-ONLY.

    The string counterpart of :func:`parse_source` for a gate that is handed source text. It raises ``SyntaxError`` / ``ValueError`` as
    ``ast.parse`` does, so a caller keeps its own decision about an unparsable text. *filename* is only for the error message and the nodes'
    ``filename``; a text that was already parsed returns the first tree.
    """
    if len(text) < _TEXT_MIN_CHARS:
        return quiet_parse(text, filename)
    with _LOCK:
        known = _TEXT_KEYS.get(text)
        if known is not None:
            _CACHE.move_to_end(known)
            return _CACHE[known][2]
    digest = hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=16)
    key = _TEXT_KEY + digest.hexdigest()
    tree = _IN_USE.get(key) or quiet_parse(text, filename)
    with _LOCK:
        tree = _IN_USE.setdefault(key, tree)  # another thread may have parsed the same text meanwhile
        _TEXT_KEYS.setdefault(text, key)
        _keep(key, (digest.digest(), text, tree))
    return tree


def parse_file(path: PathLike) -> ast.Module:
    """The AST of *path* (cached; see :func:`parse_source`). Raises ``SourceReadError``/``SourceParseError``."""
    return parse_source(path)[1]


def check_parses(path: PathLike) -> None:
    """Raise what :func:`parse_file` would raise for *path*, and keep nothing: a file the parse cache holds is trusted, any other is parsed and the tree dropped.

    For a caller that only needs to know whether every file parses (the run's unparsable-file finding): the trees it would cache are a corpus-sized allocation, and
    ``_note_cost`` bookkeeping, that nothing reads again."""
    p = Path(path)
    spath = os.fspath(path)
    sys.audit(READ_EVENT, spath)
    try:
        st = os.stat(spath)
    except OSError:
        st = None
    sig = _stat_sig(st) if st is not None else None
    if _fast_lookup(spath, sig, st.st_mtime_ns if st is not None else 0) is not None:
        return
    _parse_text(p, _decode(p, _read_scanned(p)))


def clear_parse_cache() -> None:
    """Drop every cached tree and what was derived from it (frees memory in long-lived processes; correctness never depends on it)."""
    from . import corpus, node_index

    global _BYTES_TOTAL, _COST_TOTAL
    with _LOCK:
        _BYTES.clear()
        _BYTES_TOTAL = 0
        _CACHE.clear()
        _COST.clear()
        _COST_TOTAL = 0
        _FAST.clear()
        _IN_USE.clear()
        _RESOLVED.clear()
        _FOLDERS.clear()
        _TEXT_KEYS.clear()
    node_index.clear()
    corpus.clear_listing_cache()


def parse_cache_size() -> int:
    """How many modules the parse cache holds, files and texts."""
    with _LOCK:
        return len(_CACHE)


def indent_width(line: str) -> int:
    """Leading whitespace width of *line*, counting spaces and tabs as one each."""
    return len(line) - len(line.lstrip())
