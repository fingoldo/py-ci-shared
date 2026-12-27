"""What lies in each folder, for whoever looks a module up on the disk by its name."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple, Optional


class _Folder(NamedTuple):
    files: frozenset[str]
    folders: frozenset[str]


class Folders:
    """What lies in each folder, listed once for one run of a gate. Names count exactly: a file system that takes ``Mod.py`` for ``mod.py`` does not decide."""

    def __init__(self) -> None:
        self._listed: dict[Path, _Folder] = {}
        self._found: dict[tuple[Path, str], tuple[tuple[Path, ...], Optional[Path]]] = {}
        self._around: dict[Path, tuple[Path, ...]] = {}

    def listed(self, folder: Path) -> _Folder:
        if folder not in self._listed:
            files: set[str] = set()
            folders: set[str] = set()
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        (files if entry.name.endswith(".py") else folders if entry.is_dir() else set()).add(entry.name)
            except (FileNotFoundError, NotADirectoryError):  # best-effort: a folder that is not there holds no module
                files, folders = set(), set()
            self._listed[folder] = _Folder(frozenset(files), frozenset(folders))
        return self._listed[folder]

    def is_package(self, folder: Path) -> bool:
        return "__init__.py" in self.listed(folder).files

    def below(self, base: Path, dotted: str) -> tuple[tuple[Path, ...], Optional[Path]]:
        """The files that run for ``import a.b`` with ``a`` in *base*, and what ``a.b`` is: a file, a folder, or None when it is not there."""
        key = (base, dotted)
        if key not in self._found:
            self._found[key] = self._search(base, dotted.split(".")) if dotted else ((), base)
        return self._found[key]

    def module(self, base: Path, dotted: str) -> Optional[Path]:
        """The file of the module *dotted* with its first part in *base*; None when it is not there, or a folder without an ``__init__.py``."""
        end = self.below(base, dotted)[1]
        if end is None or end.name.endswith(".py"):
            return end
        return end / "__init__.py" if self.is_package(end) else None

    def _search(self, base: Path, parts: Sequence[str]) -> tuple[tuple[Path, ...], Optional[Path]]:
        files: list[Path] = []
        folder = base
        for at, part in enumerate(parts, 1):
            listed, inner = self.listed(folder), folder / part
            is_package = part in listed.folders and self.is_package(inner)
            if f"{part}.py" in listed.files and not is_package:
                files.append(folder / f"{part}.py")
                return tuple(files), files[-1] if at == len(parts) else None
            if part not in listed.folders:
                return tuple(files), None
            folder = inner
            if is_package:
                files.append(folder / "__init__.py")
        return tuple(files), folder

    def package_files(self, path: Path) -> list[Path]:
        """The ``__init__.py`` files of the packages around *path*, the outermost first."""
        return [one for one in self._packages_around(path.parent) if one.name != path.name or one != path]

    def _packages_around(self, folder: Path) -> tuple[Path, ...]:
        """The ``__init__.py`` files from the outermost package down to *folder*, kept per folder: a CI job asks for each of its thousands of test files."""
        if folder not in self._around:
            own = (folder / "__init__.py",) if self.is_package(folder) else ()
            self._around[folder] = (*self._packages_around(folder.parent), *own) if own and folder.parent != folder else own
        return self._around[folder]

    def package_root(self, path: Path) -> Path:
        """The folder that has to stand on ``sys.path`` for *path* to be imported: the first one upwards that is no package."""
        return next(folder for folder in path.parents if not self.is_package(folder))
