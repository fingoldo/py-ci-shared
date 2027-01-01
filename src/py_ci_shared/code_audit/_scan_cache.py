"""On-disk memo of full code-audit runs, shared by every gate in every process of a test session.

Several gates scan the same production tree, and under pytest-xdist each worker used to repeat the whole scan. The key covers
everything a result depends on: the scanned root and its check selection, the excluded directories, the CONTENT of every file under
the root (scanners read ``.sql``, tests and docs too, not only ``.py``), and the content of the whole ``py_ci_shared`` package (the
scanners use ``_core`` and other gate modules, not only ``code_audit/``). A hit is therefore a result the current tree and scanner code
would reproduce. The signature is a hash of contents, not of modification times, so a fresh checkout (every mtime new) still hits
an entry written by an earlier run of the same files, which is what lets a CI job restore this directory between runs. The cache is an optimisation: any read or write failure falls back to a
fresh scan.

The directory lives under the user's home, not the shared temp directory, so another local user cannot pre-create or plant an
entry there (the predictable-temp-path class of defect).
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from pathlib import Path
from typing import Optional
from collections.abc import Iterable

from .._core.corpus import git_ignored
from .._core.cache_files import drop_old_entries, read_cache_json, user_cache_dir, write_cache_json
from .._core.inputs import interpreter_identity
from .._core.source import read_bytes_cached
from ._base import Finding

logger = logging.getLogger(__name__)

#: The whole package, not only ``code_audit``: scanners import ``_core`` and other gate modules, and a change there changes findings.
_PACKAGE_DIR = Path(__file__).resolve().parent.parent
#: A file untouched for this long cannot still be mid-write, so its content hash may be remembered for the process (same idea as ``_core.source``).
_SETTLED_NS = 3_000_000_000
_DIGESTS: dict[tuple[str, int, int], str] = {}
#: The digests of settled files, kept on disk between processes as ``{path: [mtime_ns, size, digest]}``: a test session is a fresh process each time and hashing the 4,000 files of a tree and of this
#: package took 13 s of a 25 s gate on mlframe (py-spy), while their ``stat`` takes under a second. An entry is trusted on the same terms as ``_DIGESTS`` (the file's mtime and size are unchanged and the
#: file was already older than ``_SETTLED_NS`` when it was hashed, the rule git applies to its index), so only a rewrite that keeps both the size and the modification time goes unseen.
_STORE_FILE = "file-digests.json"
_STORE_MAX_ENTRIES = 200_000
_store: dict[str, list] = {}
_store_dir: Optional[Path] = None
_store_dirty = False
_used: set[str] = set()  # paths whose digest this process asked for


def _load_store() -> None:
    """Read the on-disk digests once per memo directory (the tests point the directory elsewhere)."""
    global _store, _store_dir, _store_dirty
    try:
        directory = _cache_dir()
    except OSError:  # best-effort: no usable home directory, so no memo
        _store, _store_dir = {}, None
        return
    if _store_dir == directory:
        return
    _store, _store_dir, _store_dirty = {}, directory, False
    _used.clear()
    try:
        document = read_cache_json(directory / _STORE_FILE)
        if isinstance(document, dict):
            _store = {path: entry for path, entry in document.items() if isinstance(entry, list) and len(entry) == 3}
    except (OSError, ValueError):  # best-effort: a missing or damaged file only costs the hashing it was saving
        _store = {}


def _save_store() -> None:
    """Write the digests back; past ``_STORE_MAX_ENTRIES`` only those this process used are kept. A failure only costs the next run its hashing."""
    global _store, _store_dirty
    if not _store_dirty or _store_dir is None:
        return
    if len(_store) > _STORE_MAX_ENTRIES:
        _store = {path: entry for path, entry in _store.items() if path in _used}
    try:
        write_cache_json(_store_dir / _STORE_FILE, _store)
        _store_dirty = False
    except OSError as exc:
        logger.warning("code-audit digest memo not written (%s); the next run hashes again", exc)


def _drop_store() -> None:
    """Let go of the digests read from disk: a quarter of a million objects, 18 MB, that the scan itself has no use for. ``_DIGESTS`` keeps what this process asked for."""
    global _store, _store_dir
    if not _store_dirty:  # what could not be written is tried again with the next signature
        _store, _store_dir = {}, None


def _file_digest(full: "os.PathLike[str] | str", stat: os.stat_result) -> Optional[str]:
    """SHA-256 of one file's bytes; remembered per (path, mtime, size) once the file is old enough not to be mid-write (in this process and, through ``_store``, in the next). None when unreadable."""
    global _store_dirty
    spath = os.fspath(full)
    key = (spath, stat.st_mtime_ns, stat.st_size)
    _used.add(spath)
    cached = _DIGESTS.get(key)
    if cached is not None:
        return cached
    stored = _store.get(spath)
    if stored is not None and stored[0] == stat.st_mtime_ns and stored[1] == stat.st_size:
        remembered = str(stored[2])
        _DIGESTS[key] = remembered
        return remembered
    try:
        digest = hashlib.sha256(read_bytes_cached(spath)).hexdigest()  # the bytes the parse reads next: one open per file, not two
    except OSError:
        return None
    if time.time_ns() - stat.st_mtime_ns > _SETTLED_NS:
        _DIGESTS[key] = digest
        _store[spath] = [stat.st_mtime_ns, stat.st_size, digest]
        _store_dirty = True
    return digest


def _digests_below(root: Path, exclude_dirs: frozenset[str]) -> list[tuple[str, str]]:
    """(relative path, content hash) of every regular file under *root* outside *exclude_dirs*.

    Walked with ``os.scandir`` and plain strings: a ``DirEntry`` carries the size and modification time the directory listing already returned (no ``stat`` call of its own on Windows), where the
    previous ``os.walk`` plus ``Path(...).stat()`` plus ``relative_to`` per file made three syscalls and three ``Path`` objects for each of them. Symbolic links to directories are listed and not entered, as ``os.walk`` does.
    """
    entries: list[tuple[str, str]] = []
    stack: list[tuple[str, str]] = [(os.fspath(root), "")]
    while stack:
        top, rel = stack.pop()
        try:
            with os.scandir(top) as scan:
                listing = list(scan)
        except OSError:  # swallow-ok: the scan itself raises for a directory that cannot be listed
            continue
        for entry in listing:
            try:
                is_dir = entry.is_dir()
                is_link = entry.is_symlink()
            except OSError:  # swallow-ok: an entry that cannot be inspected is left out of the signature, as os.walk leaves it out
                continue
            if is_dir:
                if entry.name not in exclude_dirs and not is_link:
                    stack.append((entry.path, f"{rel}{entry.name}/"))
                continue
            try:
                stat = entry.stat()
                if time.time_ns() - stat.st_mtime_ns <= _SETTLED_NS:
                    stat = os.stat(entry.path)  # a listing can lag a file that was just written; a young file gets its own stat
            except OSError:
                continue
            digest = _file_digest(entry.path, stat)
            if digest is not None:
                entries.append((f"{rel}{entry.name}", digest))
    return entries


def _signature(root: Path, exclude_dirs: frozenset[str], *, of_a_checkout: bool = True) -> str:
    """One digest over the path and the content of every file that a scan of *root* can read. With *of_a_checkout* also over whether git ignores the file: that
    can change while everything below *root* stays the same."""
    _load_store()
    entries = _digests_below(root, exclude_dirs)
    if of_a_checkout:
        ignored = git_ignored(root, [name for name, _ in entries])
        entries = [(name, f"{digest} ignored" if name in ignored else digest) for name, digest in entries]
    entries.sort()
    return hashlib.sha256(repr(entries).encode("utf-8")).hexdigest()


def cache_key(root: Path, selected: Iterable[str], exclude_dirs: frozenset[str], consumer_roots: Iterable[Path] = ()) -> tuple[str, tuple]:
    """A hex digest for the run, and the content signature it was computed from (stored alongside, compared on read).

    ``consumer_roots`` are extra trees a scanner may read (see ``scan_possibly_dead_import``): their file
    contents join the signature, so editing a test that consumes a re-export invalidates the cached run.
    """
    consumers = tuple(sorted(str(c.resolve()) for c in consumer_roots))
    signature = (
        _signature(root, exclude_dirs),
        _signature(_PACKAGE_DIR, frozenset({"__pycache__"}), of_a_checkout=False),
        tuple((c, _signature(Path(c), exclude_dirs)) for c in consumers),
    )
    _save_store()
    _drop_store()
    # What one Python version cannot parse another can, so each interpreter has an entry of its own.
    description = (str(root.resolve()), tuple(sorted(selected)), tuple(sorted(exclude_dirs)), consumers, interpreter_identity())
    digest = hashlib.sha256(repr(description).encode("utf-8")).hexdigest()
    return digest, signature


def _cache_dir() -> Path:
    """The per-user memo directory, created on first use and private to its owner on POSIX."""
    return user_cache_dir("pyutilz-code-audit")


def load(digest: str, signature: tuple) -> Optional[tuple[list[Finding], dict[str, str]]]:
    """The stored ``(findings, failed)`` for *digest* when its signature still matches, else None."""
    try:
        document = read_cache_json(_cache_dir() / f"{digest}.json")
        if document["signature"] != _as_json(signature):
            return None
        findings = [Finding(**entry) for entry in document["findings"]]
        failed = dict(document["failed"])
    except (OSError, ValueError, KeyError, TypeError):  # best-effort: an unreadable or foreign entry only costs a fresh scan
        return None
    return findings, failed


def store(digest: str, signature: tuple, findings: list[Finding], failed: dict[str, str]) -> None:
    """Write the result for *digest* as JSON; a failure to write only costs the next run its scan."""
    document = {
        "signature": _as_json(signature),
        "findings": [{name: getattr(finding, name) for name in _FINDING_FIELDS} for finding in findings],
        "failed": dict(failed),
    }
    try:
        directory = _cache_dir()
        drop_old_entries(directory)
        write_cache_json(directory / f"{digest}.json", document)
    except OSError as exc:
        logger.warning("code-audit scan cache not written (%s); the next run scans again", exc)


_FINDING_FIELDS = ("check", "severity", "file", "line", "snippet", "detail")


def _as_json(value: object) -> object:
    """Tuples become lists, so a signature read back from JSON compares equal to the one computed in memory."""
    if isinstance(value, (tuple, list)):
        return [_as_json(item) for item in value]
    return value
