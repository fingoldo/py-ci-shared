"""A folder in the temporary directory for the time of one run, and copies of a checkout inside it.

Each tool removed its folder at the end of the run, so a run that was killed left it for good: a whole copy of a repository, its ``.env`` included.
"""

from __future__ import annotations

import contextlib
import glob
import logging
import os
import shutil
import stat
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Optional, Union

__all__ = ["copy_tree", "remove_tree", "scratch_dir"]

logger = logging.getLogger(__name__)

_OWNER = "owner.pid"


@contextlib.contextmanager
def scratch_dir(prefix: str) -> "Iterator[Path]":
    """A new folder in the temporary directory, its name starting with *prefix*, removed at the end. Those that a killed run left are removed first."""
    from ..host_gate_lock import _process_create_time

    _remove_leftovers(prefix)
    folder = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        (folder / _OWNER).write_text(f"{os.getpid()} {_process_create_time(os.getpid()) or ''}", encoding="ascii")
        yield folder
    finally:
        remove_tree(folder)


def _remove_leftovers(prefix: str) -> None:
    """Remove the folders of :func:`scratch_dir` whose process is gone. One that names no process is not ours, and one that cannot be judged stays."""
    from ..host_gate_lock import _probe_pid

    # tmp-path-ok: looks for folders that mkdtemp made, and removes none of another user
    for name in glob.glob(os.path.join(glob.escape(tempfile.gettempdir()), glob.escape(prefix) + "*", _OWNER)):
        try:
            pid, _, started = Path(name).read_text(encoding="ascii").partition(" ")
            gone = _probe_pid(int(pid), float(started) if started else None) is False
            mine = not hasattr(os, "getuid") or os.stat(name).st_uid == os.getuid()
        except (OSError, ValueError) as exc:
            logger.debug("%s is left alone: %s", name, type(exc).__name__)
            continue
        if gone and mine:
            remove_tree(os.path.dirname(name))


def remove_tree(path: "Union[str, os.PathLike[str]]") -> None:
    """``shutil.rmtree`` that clears read-only bits, tries again for a moment, and WARNS about what it could not remove.

    ``ignore_errors=True`` hid every failure, so a folder that a leaked process held open stayed on the disk, run after run, and nothing said so."""
    target = Path(path)
    failures: "list[str]" = []

    def on_error(func: Any, name: str, _exc: Any) -> None:
        try:
            os.chmod(name, stat.S_IWRITE)
            func(name)
        except (OSError, TypeError) as exc:  # TypeError: rmtree reports os.open, which takes more than a name
            failures.append(f"{name}: {exc}")

    for attempt in range(3):
        if not target.exists():
            return
        failures.clear()
        if sys.version_info >= (3, 12):
            shutil.rmtree(target, onexc=on_error)
        else:  # pragma: no cover - exercised on 3.9-3.11
            shutil.rmtree(target, onerror=on_error)
        if not target.exists():
            return
        time.sleep(0.2 * (attempt + 1))
    warnings.warn(f"could not remove the scratch folder {target}: {'; '.join(failures[:3]) or 'it still exists'}", stacklevel=2)


_Ignore = Callable[[str, "list[str]"], "set[str]"]


def copy_tree(source: Path, target: Path, *, ignore: "Optional[_Ignore]" = None, symlinks: bool = False) -> None:
    """``shutil.copytree`` into *target*, which may exist and may lie below *source*: with ``TEMP`` or pytest's ``--basetemp`` in the checkout a copy went into
    itself until the recursion limit."""
    source, target = source.resolve(), target.resolve()
    own = os.path.normcase(target)

    def leave_out(directory: str, names: "list[str]") -> "set[str]":
        found = set(ignore(directory, names)) if ignore is not None else set()
        return found | {name for name in names if os.path.normcase(os.path.join(directory, name)) == own}

    shutil.copytree(source, target, symlinks=symlinks, ignore=leave_out if source in target.parents else ignore, dirs_exist_ok=True)
