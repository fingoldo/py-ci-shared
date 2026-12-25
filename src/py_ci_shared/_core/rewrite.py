"""Change a file that belongs to the user: all of the new content or none of it, and only while the file holds what the change was made from.

``path.write_bytes(new)`` empties the file before it writes, so a full disk or a kill at that moment leaves a part of it, a shell profile of 0 bytes in one run.
It also writes over whatever another program saved after the file was read, without a word.

:func:`take_file` and :func:`place_file` move a file out of a tree that other programs write to, and into it. Neither writes over anything there.
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path

from .baseline import PathLike, replace_file

__all__ = ["FileChangedError", "delete_file", "full_path", "place_file", "rewrite_file", "take_file"]

#: What ``link`` answers where it cannot work: another drive, a file system without links, or a file of somebody else.
_NO_LINK = frozenset({errno.EXDEV, errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EMLINK, errno.ENOSYS})


class FileChangedError(OSError):
    """Another program changed the file after it was read; nothing was written."""


def rewrite_file(path: PathLike, old: bytes, new: bytes) -> None:
    """Replace *old*, the content of *path*, by *new*. A link stays a link, and the mode of the file stays.

    :class:`FileChangedError` when the file holds something else by now. What is saved in the moment between that look and the rename is still lost."""
    target = Path(os.path.realpath(path))
    if not os.access(target, os.W_OK):
        raise PermissionError(errno.EACCES, "the file is read-only", str(path))
    fd, staged = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(new)
            handle.flush()
            os.fsync(handle.fileno())
        shutil.copymode(target, staged)
        if target.read_bytes() != old:
            raise FileChangedError(errno.EAGAIN, "another program changed the file meanwhile, so it was not written", str(path))
        replace_file(staged, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(staged)
        raise


def full_path(path: PathLike) -> str:
    """*path* made absolute, on Windows in the spelling that may be longer than 260 characters."""
    full = os.path.abspath(path)
    return full if os.name != "nt" or full.startswith("\\\\") else "\\\\?\\" + full


def delete_file(path: PathLike) -> None:
    """Remove the file *path* if it is there. Windows refuses that for a read-only one, so there its read-only bit is cleared first."""
    path = full_path(path)
    with contextlib.suppress(FileNotFoundError):
        try:
            os.unlink(path)
        except PermissionError:
            if os.name != "nt":
                raise
            os.chmod(path, stat.S_IWRITE)
            os.unlink(path)


def take_file(source: PathLike, target: PathLike) -> bool:
    """Move whatever file stands at *source* to *target*, whose folder is made when it is missing. False when nothing is there.

    That is one step for the file system. A program that saves the file at this moment has either done so before, and its version is the one that is moved, or
    it does so afterwards, and its version stands at *source* then."""
    source, target = full_path(source), full_path(target)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    try:
        replace_file(source, target)
    except (FileNotFoundError, NotADirectoryError):
        if os.path.lexists(source):
            raise
        return False
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        return _take_to_another_drive(source, target)
    return True


def _take_to_another_drive(source: str, target: str) -> bool:
    while True:
        try:
            before = os.lstat(source)
        except FileNotFoundError:
            return False
        delete_file(target)
        try:
            shutil.copy2(source, target, follow_symlinks=False)
            now = os.lstat(source)
        except FileNotFoundError:  # another program has just deleted it
            delete_file(target)
            return False
        if (now.st_mtime_ns, now.st_size) == (before.st_mtime_ns, before.st_size):
            break
    try:
        delete_file(source)
    except OSError:  # a program holds it open: it stays where it is, and in one place only
        delete_file(target)
        raise
    return True


def place_file(source: PathLike, target: PathLike) -> bool:
    """Move the file *source* to *target* when nothing stands there. Otherwise nothing is moved, and the answer is False."""
    source, target = full_path(source), full_path(target)
    try:
        if os.name == "nt":
            _rename_new(source, target)
            return True
        if os.path.islink(source):
            os.symlink(os.readlink(source), target)
        else:
            os.link(source, target)
    except FileExistsError:  # best-effort: False is the answer that something stands there
        return False
    except OSError as exc:
        if exc.errno not in _NO_LINK:
            raise
        if not _copy_new(source, target):
            return False
    delete_file(source)
    return True


def _rename_new(source: str, target: str) -> None:
    """``os.rename``, which refuses a target that exists on Windows, tried three times like ``replace_file``: a scanner may still read the file."""
    attempt = 0
    while True:
        try:
            os.rename(source, target)
            return
        except PermissionError:
            attempt += 1
            if attempt >= 3:
                raise
        time.sleep(0.05 * attempt)


def _copy_new(source: str, target: str) -> bool:
    """:func:`place_file` where the file can be neither linked nor renamed. The new file can be seen while it is being written."""
    if os.path.islink(source):
        try:
            os.symlink(os.readlink(source), target)
        except FileExistsError:  # best-effort: False is the answer that something stands there
            return False
        return True
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:  # best-effort: False is the answer that something stands there
        return False
    except PermissionError:
        if os.path.isdir(target):  # which is how Windows says that a folder stands there
            return False
        raise
    try:
        with os.fdopen(fd, "wb") as new, open(source, "rb") as old:
            shutil.copyfileobj(old, new)
        shutil.copystat(source, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(target)
        raise
    return True
