"""What lies in each folder, for whoever looks a module up on the disk by its name."""

from __future__ import annotations

import os
import time
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import NamedTuple, Optional

#: A listing can lag behind a file that is being written: one changed this recently is asked about by itself.
_SETTLED_NS = 3_000_000_000


class Listing:
    """What one listing of each folder says about the paths in it. A question to the disk for every path costs a slow one a seek each: minutes for the files of a big
    repository, seconds for its folders. Made for one moment: what changes later is not seen."""

    def __init__(self) -> None:
        self._folders: "dict[str, dict[str, os.DirEntry[str]]]" = {}
        self._folded: "dict[str, frozenset[str]]" = {}

    def _entries(self, folder: str) -> "dict[str, os.DirEntry[str]]":
        found = self._folders.get(folder)
        if found is None:
            try:
                with os.scandir(folder or os.curdir) as entries:
                    found = {entry.name: entry for entry in entries}
            except OSError:  # best-effort: nothing is there, or each path below it is asked about by itself
                found = {}
            self._folders[folder] = found
            self._folded[folder] = frozenset(name.casefold() for name in found)
        return found

    def names(self, folder: str) -> "Collection[str]":
        """The names in *folder*, none when it cannot be listed."""
        return self._entries(folder)

    def signature(self, path: str) -> "Optional[tuple[int, int]]":
        """``(st_mtime_ns, st_size)`` of the file *path*, None when it cannot be had."""
        folder, name = os.path.split(path)
        entry = self._entries(folder).get(name)
        try:
            stat = os.stat(path) if entry is None else entry.stat()
            if entry is not None and time.time_ns() - stat.st_mtime_ns <= _SETTLED_NS:
                stat = os.stat(path)
        except OSError:  # best-effort: None is the answer
            return None
        return stat.st_mtime_ns, stat.st_size

    def is_regular(self, path: str) -> Optional[bool]:
        """Whether *path* is a file and no link, None when its folder does not show it under this very name."""
        folder, name = os.path.split(path)
        entry = self._entries(folder).get(name)
        return None if entry is None else entry.is_file(follow_symlinks=False)

    def kind(self, path: str) -> str:
        """``"file"``, ``"folder"`` or ``""`` for nothing, as ``os.path.isfile`` and ``os.path.isdir`` have it."""
        folder, name = os.path.split(path)
        entries = self._entries(folder)
        entry = entries.get(name)
        if entry is not None:
            try:
                return "file" if entry.is_file() else "folder" if entry.is_dir() else ""
            except OSError:  # best-effort: a link that leads nowhere, which the lines below ask about
                pass
        elif name in ("", os.curdir, os.pardir):
            pass
        elif not entries and folder != "" and not self.kind(folder):
            return ""
        elif entries and name.rstrip(". ") == name and "~" not in name and name.casefold() not in self._folded[folder]:
            return ""
        # Windows finds `Mod.py` under the names `mod.py` and `mod.py.`; a folder that shows nothing may be closed to us, and a path may be a drive.
        return "file" if os.path.isfile(path) else "folder" if os.path.isdir(path) else ""


def files_there(paths: "Iterable[Path]") -> "list[Path]":
    """Those of *paths* that are files, in their order: ``path.is_file()`` for each, from one :class:`Listing`."""
    listing = Listing()
    return [path for path in paths if listing.kind(os.fspath(path)) == "file"]


class _Folder(NamedTuple):
    files: frozenset[str]
    folders: frozenset[str]


class Folders:
    """What lies in each folder, listed once for one run of a gate. Names count exactly: a file system that takes ``Mod.py`` for ``mod.py`` does not decide."""

    def __init__(self) -> None:
        self._listed: dict[Path, _Folder] = {}
        self._found: dict[tuple[Path, str], tuple[tuple[Path, ...], Optional[Path]]] = {}
        self._around: dict[Path, tuple[Path, ...]] = {}
        self._packages: dict[Path, list[Path]] = {}

    def listed(self, folder: Path) -> _Folder:
        known = self._listed.get(folder)
        if known is None:
            files: set[str] = set()
            folders: set[str] = set()
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        (files if entry.name.endswith(".py") else folders if entry.is_dir() else set()).add(entry.name)
            except (FileNotFoundError, NotADirectoryError):  # best-effort: a folder that is not there holds no module
                files, folders = set(), set()
            known = self._listed[folder] = _Folder(frozenset(files), frozenset(folders))
        return known

    def is_package(self, folder: Path) -> bool:
        return "__init__.py" in self.listed(folder).files

    def below(self, base: Path, dotted: str) -> tuple[tuple[Path, ...], Optional[Path]]:
        """The files that run for ``import a.b`` with ``a`` in *base*, and what ``a.b`` is: a file, a folder, or None when it is not there."""
        key = (base, dotted)
        found = self._found.get(key)
        if found is None:
            found = self._found[key] = self._search(base, dotted) if dotted else ((), base)
        return found

    def module(self, base: Path, dotted: str) -> Optional[Path]:
        """The file of the module *dotted* with its first part in *base*; None when it is not there, or a folder without an ``__init__.py``."""
        end = self.below(base, dotted)[1]
        if end is None or end.name.endswith(".py"):
            return end
        return end / "__init__.py" if self.is_package(end) else None

    def _search(self, base: Path, dotted: str) -> tuple[tuple[Path, ...], Optional[Path]]:
        """:meth:`below` from what it gives for the package around the last part, which many modules have in common."""
        around, _, part = dotted.rpartition(".")
        files, folder = self.below(base, around)
        if folder is None or (around and folder.name.endswith(".py")):
            return files, None
        listed = self.listed(folder)
        inner = folder / part if part in listed.folders else None
        if inner is not None and self.is_package(inner):
            return (*files, inner / "__init__.py"), inner
        if f"{part}.py" in listed.files:
            module = folder / f"{part}.py"
            return (*files, module), module
        return files, inner

    def package_files(self, path: Path) -> list[Path]:
        """The ``__init__.py`` files of the packages around *path*, the outermost first."""
        if path not in self._packages:
            self._packages[path] = [one for one in self._packages_around(path.parent) if one.name != path.name or one != path]
        return self._packages[path]

    def _packages_around(self, folder: Path) -> tuple[Path, ...]:
        """The ``__init__.py`` files from the outermost package down to *folder*, kept per folder: a CI job asks for each of its thousands of test files."""
        if folder not in self._around:
            own = (folder / "__init__.py",) if self.is_package(folder) else ()
            self._around[folder] = (*self._packages_around(folder.parent), *own) if own and folder.parent != folder else own
        return self._around[folder]

    def package_root(self, path: Path) -> Path:
        """The folder that has to stand on ``sys.path`` for *path* to be imported: the first one upwards that is no package."""
        return next(folder for folder in path.parents if not self.is_package(folder))
