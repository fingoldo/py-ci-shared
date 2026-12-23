"""An exclusive lock on a file. The system frees it when the process ends, killed or not, so nobody has to find out whether the holder is still alive."""

from __future__ import annotations

import contextlib
import errno
import importlib
import logging
import os
import time
from collections.abc import Callable, Iterator
from typing import Any, Union

__all__ = ["file_lock"]

logger = logging.getLogger(__name__)

#: The answers of the system while another process has the lock. Every other one means that this file cannot be locked at all.
_TAKEN = frozenset({errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK})


def _lock(fd: int, take: bool) -> None:
    """One attempt at the lock on *fd*, or its release. ``OSError`` when it does not work."""
    if os.name == "nt":
        msvcrt: Any = importlib.import_module("msvcrt")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK if take else msvcrt.LK_UNLCK, 1)
    else:
        fcntl: Any = importlib.import_module("fcntl")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB if take else fcntl.LOCK_UN)


def _acquire(fd: int, timeout: float, waiting: "Callable[[], None]") -> bool:
    deadline = None
    while True:
        try:
            _lock(fd, True)
            return True
        except OSError as exc:
            if exc.errno not in _TAKEN:
                logger.warning("no locks on this file system, so nothing keeps another process out: %s", exc)
                return True
        if deadline is None:
            waiting()
            deadline = time.monotonic() + timeout
        elif time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


@contextlib.contextmanager
def file_lock(path: "Union[str, os.PathLike[str]]", timeout: float, waiting: "Callable[[], None]") -> "Iterator[bool]":
    """Hold an exclusive lock on the file *path*, which is made when it is missing and stays there afterwards.

    Yields True, or False when another process still has the lock after *timeout* seconds. *waiting* is called once, before the first wait. A file that cannot
    be opened or locked at all (a read-only folder, a network drive without locks) keeps nobody waiting: a warning says so, and the answer is True."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as exc:
        logger.warning("%s cannot be opened, so nothing keeps another process out: %s", path, exc)
        yield True
        return
    try:
        held = _acquire(fd, timeout, waiting)
        try:
            yield held
        finally:
            if held:
                with contextlib.suppress(OSError):  # swallow-ok: the descriptor is closed right after, and the lock goes with it
                    _lock(fd, False)
    finally:
        os.close(fd)
