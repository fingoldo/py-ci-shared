"""Files under ``~/.cache`` that only save the next run some work: written whole or not at all, and removed once nobody asks for them.

A cache that cannot be written must cost time and nothing else. Each cache had its own copy of "write a temporary file, then rename it", and on a full disk each
left that temporary file behind, 14.8 MB of one digest table among them. None ever removed an entry either, although an entry named after the content it was
made from is never asked for again once that content has changed: one user had 2,486 and 23,401 of them.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from .baseline import replace_file

KEEP_DAYS = 30
_DAY_S = 86_400
#: What :func:`drop_old_entries` may remove: an entry named by a SHA-256, and what a killed or an older version left of any write.
_ENTRY = re.compile(r"[0-9a-f]{64}\.json")
_LEFTOVER = re.compile(r"\.?(?:[0-9a-f]{64}|file-digests)(?:\.json)?\.\w+\.tmp|[0-9a-f]{64}\.tmp")
_swept: "set[str]" = set()


def cache_home() -> Path:
    """``~/.cache``, which need not exist. ``OSError`` when nobody knows the home directory: to a cache that is one more folder it cannot write to."""
    try:
        return Path.home() / ".cache"
    except RuntimeError as exc:  # no HOME or USERPROFILE, and on POSIX a user id that the password database does not know
        raise OSError(str(exc)) from exc


def user_cache_dir(*parts: str, within: Optional[Path] = None) -> Path:
    """``~/.cache/<parts>`` (or ``<within>/<parts>``), created when it is missing and private to its owner on POSIX.

    Under the home directory and not the shared temp directory: another local user must not be able to plant an entry there."""
    path = (within or cache_home()).joinpath(*parts)
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path, 0o700)
    return path


def read_cache_json(path: Path) -> Any:
    """The document in *path*. ``OSError`` or ``ValueError`` when there is none that can be read; to the caller that is a miss."""
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
        if time.time() - os.fstat(handle.fileno()).st_mtime > KEEP_DAYS * _DAY_S / 4:
            with contextlib.suppress(OSError):
                os.utime(path)  # still in use: drop_old_entries goes by the time of the last write
    return document


def write_cache_json(path: Path, document: object) -> None:
    """Replace *path* with *document*. When that fails ``OSError`` is raised, the old file is still there and no temporary one is.

    The temporary name is unique, because workers that judge one tree write the same entry at the same time. No fsync: a file that a power cut tore reads as
    a miss."""
    fd, staged = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(document, handle, separators=(",", ":"))
        replace_file(staged, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(staged)
        raise


def drop_old_entries(directory: Path) -> None:
    """Remove the entries of *directory* that nobody wrote or read for ``KEEP_DAYS`` days, and leftovers of writes older than a day. Once per process."""
    if str(directory) in _swept:
        return
    _swept.add(str(directory))
    now = time.time()
    # swallow-ok: a folder that cannot be listed keeps its old entries, and the cache works without this
    with contextlib.suppress(OSError), os.scandir(directory) as entries:
        for entry in entries:
            days = KEEP_DAYS if _ENTRY.fullmatch(entry.name) else 1 if _LEFTOVER.fullmatch(entry.name) else None
            if days is not None and entry.is_file(follow_symlinks=False) and now - entry.stat(follow_symlinks=False).st_mtime > days * _DAY_S:
                with contextlib.suppress(OSError):  # another process was faster, or holds it open
                    os.unlink(entry.path)
