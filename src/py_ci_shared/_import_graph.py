"""Private helpers of :mod:`py_ci_shared.optional_imports_guarded`, :mod:`py_ci_shared.ci_install_covers_entry_imports` and
:mod:`py_ci_shared.ci_install_covers_conftest`: which files of the repository a start loads, which packages it does not get along without, and what the project
declares (``[project.dependencies]`` and each extra).
"""

from __future__ import annotations

import functools
import os
from collections import deque
from collections.abc import Container, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, NamedTuple, Optional

from ._ci_install_parts import Provided, Repo, add_project, extra_names
from ._ci_markers import Version, ever_stdlib, in_stdlib
from ._core import SourceError, UnparsedFilesError, parse_source
from ._core.source import parse_text
from ._import_guards import RUNS, Env, ModuleImport, ModuleReader, read_module
from ._import_names import asked_for

# --------------------------------------------------------------------------------------------------------------------
# what the project declares


@dataclass(frozen=True)
class Declared:
    core: frozenset[str]
    extras: dict[str, frozenset[str]]  # extra name -> distributions it adds beyond the core ones
    project: str
    problems: tuple[str, ...]

    @functools.cached_property
    def every_extra(self) -> frozenset[str]:
        return frozenset().union(*self.extras.values()) if self.extras else frozenset()

    @functools.cached_property
    def known(self) -> tuple[str, ...]:
        """Every declared distribution, sorted: the key of the interpreter-metadata lookup."""
        return tuple(sorted(self.core | self.every_extra))

    def extras_of(self, dist: str) -> list[str]:
        return sorted(name for name, dists in self.extras.items() if dist in dists)


def read_declared(root: Path, pyproject: Path) -> Declared:
    """The project's own dependencies and each extra, read through the same reader the CI-install gates use."""
    repo = Repo(root.resolve())
    data = repo.toml(pyproject.resolve()) or {}
    if repo.problems or not data:
        what = "; ".join(p.render() for p in repo.problems) or f"{pyproject} is missing or empty"
        raise UnparsedFilesError(f"cannot read the project's dependencies, so no import can be judged: {what}")
    directory = pyproject.resolve().parent
    base = Provided()
    if not add_project(repo, directory, [], base):
        raise UnparsedFilesError(f"{pyproject} has no [project] table with a name, so its dependencies cannot be read")
    own = repo.project_name(directory)
    core = frozenset(set(base.dists) - {own})
    extras: dict[str, frozenset[str]] = {}
    problems = list(base.unresolved)
    for name in extra_names(repo, directory):
        provided = Provided()
        add_project(repo, directory, [name], provided)
        problems.extend(provided.unresolved)
        extras[name] = frozenset(set(provided.dists) - core - {own})
    return Declared(core, extras, own, tuple(dict.fromkeys(problems)))


# --------------------------------------------------------------------------------------------------------------------
# first-party modules


class _Folder(NamedTuple):
    files: frozenset[str]
    folders: frozenset[str]


class Own(NamedTuple):
    """What an import statement finds in the repository."""

    files: list[Path]  # that run: the ``__init__`` of each package on the way, the module, and each name that is a submodule
    complete: bool  # False when a part of it is not there: a module that is built or generated, or an attribute


class Folders:
    """What lies in each folder, listed once for one run of a gate. Names count exactly: a file system that takes ``Mod.py`` for ``mod.py`` does not decide."""

    def __init__(self) -> None:
        self._listed: dict[Path, _Folder] = {}
        self._found: dict[tuple[Path, str], tuple[tuple[Path, ...], Optional[Path]]] = {}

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
        found: list[Path] = []
        for folder in path.parents:
            if not self.is_package(folder):
                break
            found.insert(0, folder / "__init__.py")
        return [one for one in found if one != path]

    def package_root(self, path: Path) -> Path:
        """The folder that has to stand on ``sys.path`` for *path* to be imported: the first one upwards that is no package."""
        return next(folder for folder in path.parents if not self.is_package(folder))


class ModuleIndex:
    """Where first-party modules live: each root is a directory that ``sys.path`` can start from.

    *is_known* tells for an import name whether a distribution that the project names brings it. A folder of that name without an ``__init__.py`` (``docker/``
    with the Dockerfile) is no module then: Python prefers an installed package to such a folder."""

    def __init__(self, roots: Iterable[Path], is_known: Callable[[str], bool] = lambda _: False, folders: Optional[Folders] = None) -> None:
        self.folders = folders if folders is not None else Folders()
        self.roots = [r for r in dict.fromkeys(Path(r).resolve() for r in roots) if r.is_dir()]
        self._is_known = is_known
        self._homes: dict[str, Optional[Path]] = {}
        self._siblings: dict[tuple[Path, str], bool] = {}

    def extend(self, roots: Iterable[Path]) -> None:
        """Look in *roots* too, after the ones that are known already."""
        new = [root for root in roots if root not in self.roots]
        if new:
            self.roots += new
            self._homes = {top: home for top, home in self._homes.items() if home is not None}

    def is_sibling(self, path: Path, top: str) -> bool:
        """:func:`is_sibling`, asked once per (directory, name) for the life of this index: each import statement of a file paid its three file-system probes again."""
        key = (path.parent, top)
        if key not in self._siblings:
            self._siblings[key] = is_sibling(path, top) and self._holds(path.parent, top)
        return self._siblings[key]

    def _holds(self, folder: Path, top: str) -> bool:
        listed = self.folders.listed(folder)
        return f"{top}.py" in listed.files or (top in listed.folders and (self.folders.is_package(folder / top) or not self._is_known(top)))

    def home_of(self, top: str) -> Optional[Path]:
        """The first root that holds the module *top*."""
        if top not in self._homes:
            self._homes[top] = next((root for root in self.roots if self._holds(root, top)), None)
        return self._homes[top]

    def is_first_party(self, top: str) -> bool:
        return self.home_of(top) is not None

    def resolve(self, dotted: str) -> list[Path]:
        """The files that run when *dotted* is imported: each parent package's ``__init__`` and the module itself."""
        home = self.home_of(dotted.partition(".")[0])
        return list(self.folders.below(home, dotted)[0]) if home is not None else []

    def _base(self, current: Path, level: int, module: str) -> Optional[Path]:
        """The folder in which the first part of an imported name is looked up."""
        if level:
            return current.parents[level - 1] if level <= len(current.parents) else None
        top = module.partition(".")[0]
        return current.parent if self.is_sibling(current, top) else self.home_of(top)

    def module_file(self, current: Path, level: int, module: str) -> Optional[Path]:
        """The file of the module that *current* names, None when it is not in the repository."""
        base = self._base(current, level, module)
        end = self.folders.below(base, module)[1] if base is not None else None
        if end is None or end.name.endswith(".py"):
            return end
        return end / "__init__.py" if self.folders.is_package(end) else None

    def find(self, current: Path, imp: ModuleImport) -> Optional[Own]:
        """What an import statement of *current* finds in the repository, None when it asks for a package from outside."""
        base = self._base(current, imp.level, imp.module)
        if base is None:
            return Own([], False) if imp.level else None
        files, end = self.folders.below(base, imp.module)
        if end is None or end.name.endswith(".py") or not imp.names:
            return Own(list(files), end is not None)
        parts = [self.folders.below(end, name) for name in imp.names]
        return Own([*files, *(path for found, _ in parts for path in found)], all(there is not None for _, there in parts))

    def name_of(self, path: Path) -> str:
        """The dotted name of a file under the nearest root, its file name when that says nothing."""
        roots = [root for root in self.roots if root in path.parents]
        if not roots:
            return path.name
        parts = path.relative_to(max(roots, key=lambda root: len(root.parts))).with_suffix("").parts
        return ".".join(parts[:-1] if parts[-1] == "__init__" else parts) or path.name


def is_sibling(path: Path, top: str) -> bool:
    """*top* is a module or package next to *path*, which is a script: its directory (no ``__init__.py``) is on ``sys.path``."""
    folder = path.parent
    return not (folder / "__init__.py").is_file() and ((folder / f"{top}.py").is_file() or (folder / top).is_dir())


# --------------------------------------------------------------------------------------------------------------------
# loading


class Loads(NamedTuple):
    """What the statements of a file load."""

    imports: tuple[ModuleImport, ...] = ()
    stubs: frozenset[str] = frozenset()  # top-level names that the file puts into sys.modules by itself


class Sources:
    """Reads each file of the repository once. A file that cannot be read goes to *unreadable* and loads nothing."""

    _KEPT = 64  # whole readers, each of which holds the syntax tree of its file

    def __init__(self, index: ModuleIndex, unreadable: Callable[[Path, SourceError], None]) -> None:
        self._index = index  # in which a flag of another file is looked up
        self._unreadable = unreadable
        self._loads: dict[tuple[Path, bool], Loads] = {}
        self._readers: dict[tuple[Path, bool], Optional[ModuleReader]] = {}

    def loads(self, path: Path, pytest_file: bool = False) -> Loads:
        key = (path, pytest_file)
        if key not in self._loads:
            reader = self.reader(path, pytest_file)
            self._loads[key] = Loads(tuple(reader.imports), frozenset(reader.stubs)) if reader is not None else Loads()
        return self._loads[key]

    def reader(self, path: Path, pytest_file: bool = False) -> Optional[ModuleReader]:
        key = (path, pytest_file)
        if key not in self._readers:
            reader = None
            try:
                source, tree = parse_source(path)
                reader = read_module(path, source, tree, self.foreign, pytest_file=pytest_file)
            except SourceError as exc:
                self._unreadable(path, exc)
            while len(self._readers) >= self._KEPT:
                del self._readers[next(iter(self._readers))]
            self._readers[key] = reader
        return self._readers[key]

    def code(self, path: Path, source: str) -> ModuleReader:
        """The reader of code that stands in no file: *path* is where it would lie. ``SyntaxError`` or ``ValueError`` when it is no Python."""
        return read_module(path, source, parse_text(source, str(path)), self.foreign)

    def foreign(self, path: Path, level: int, module: str) -> Optional[ModuleReader]:
        """The reader of the module that *path* names, for a flag that is imported from there."""
        file = self._index.module_file(path, level, module)
        return self.reader(file) if file is not None else None


class Needed(NamedTuple):
    """An import of a package from outside the repository without which the start fails."""

    path: Path
    line: int
    module: str


@dataclass
class Loading:
    """What a start loads."""

    parents: dict[Path, Optional[Path]] = field(default_factory=dict)  # each file -> the one that imported it first, None for a start
    needs: list[Needed] = field(default_factory=list)


class Loader:
    """Loads files as Python does in one environment, without running them: only what runs there and is not guarded is followed.

    *provides* answers for the import name of a package from outside the repository whether the environment has it, None when nobody can tell. An import marked
    with ``# optional-import-ok: <reason>`` is not followed, unless *marker* is False."""

    def __init__(
        self,
        sources: Sources,
        index: ModuleIndex,
        provides: Callable[[str], Optional[bool]],
        *,
        python: Version = None,
        system: Optional[str] = None,
        exact: bool = True,
        marker: bool = True,
    ) -> None:
        self.index = index
        self._marker = marker
        self._sources = sources
        self._provides = provides
        self._env = Env(python, system, self.has, False, exact)
        self._steps: dict[tuple[Path, bool, bool], tuple[list[Needed], list[Path]]] = {}
        self._works: dict[Path, Optional[bool]] = {}

    def load(self, starts: Iterable[Path], *, main: Optional[Path] = None, pytest_files: Container[Path] = ()) -> Loading:
        """Load *starts* one after the other. *main* is the one of them that is run, *pytest_files* are read as pytest does."""
        found = Loading()
        stubs: set[str] = set()
        for path, parent, needs in self._walk(starts, main, pytest_files):
            found.parents[path] = parent
            found.needs += needs
            stubs |= self._sources.loads(path, path in pytest_files).stubs
        found.needs = [need for need in found.needs if need.module.partition(".")[0] not in stubs]
        return found

    def _walk(self, starts: Iterable[Path], main: Optional[Path], pytest_files: Container[Path]) -> Iterator[tuple[Path, Optional[Path], list[Needed]]]:
        seen = set()
        queue: deque[tuple[Path, Optional[Path]]] = deque((start, None) for start in starts)
        while queue:
            path, parent = queue.popleft()
            if path not in seen:
                seen.add(path)
                needs, files = self.steps(path, path == main, path in pytest_files)
                yield path, parent, needs
                queue.extend((file, path) for file in files if file not in seen)

    def steps(self, path: Path, main: bool = False, pytest_file: bool = False) -> tuple[list[Needed], list[Path]]:
        """What *path* itself asks for when it is loaded: packages from outside, and files of the repository."""
        key = (path, main, pytest_file)
        if key not in self._steps:
            self._steps[key] = self.steps_of(path, self._sources.loads(path, pytest_file).imports, main)
        return self._steps[key]

    def steps_of(self, path: Path, imports: Iterable[ModuleImport], main: bool = False) -> tuple[list[Needed], list[Path]]:
        env = self._env if not main else Env(self._env.python, self._env.system, self.has, True, self._env.exact)
        needs: list[Needed] = []
        files: list[Path] = []
        for imp in imports:
            if (self._marker and imp.marked) or imp.when(env) != RUNS:
                continue
            own = self.index.find(path, imp)
            if own is not None:
                files += own.files
            elif not ever_stdlib(imp.module.partition(".")[0]):
                needs += [Needed(path, imp.line, module) for module in asked_for(imp.module, imp.names)]
        return needs, files

    def has(self, path: Path, imp: ModuleImport) -> Optional[bool]:
        """Does this import, written in *path*, succeed in the environment? None when nobody can tell."""
        own = self.index.find(path, imp)
        if own is not None:
            return all_of(self._loads_well(file) for file in own.files) if own.complete else None
        top = imp.module.partition(".")[0]
        if ever_stdlib(top):
            there = in_stdlib(top, self._env.python, self._env.system)
            return None if there and imp.names else there  # a name of the standard library can be newer than its module
        return all_of(self._provides(module) for module in asked_for(imp.module, imp.names))

    def _loads_well(self, path: Path) -> Optional[bool]:
        """Can this file of the repository be loaded: True when everything that it needs is there."""
        if path not in self._works:
            self._works[path] = None  # for a circle of questions
            answers = (self._provides(need.module) for _, _, needs in self._walk([path], None, ()) for need in needs)
            self._works[path] = all_of(answers)
        return self._works[path]


def all_of(answers: Iterable[Optional[bool]]) -> Optional[bool]:
    """False when one of them is False, else None when nobody can tell one of them."""
    result: Optional[bool] = True
    for answer in answers:
        if answer is False:
            return False
        result = result if answer else None
    return result


def chain(parents: Mapping[Path, Optional[Path]], leaf: Path, index: ModuleIndex) -> str:
    """``a -> b -> c``: how the entry reaches *leaf*, as dotted module names."""
    names: list[str] = []
    cursor: Optional[Path] = leaf
    while cursor is not None and len(names) < 12:
        names.append(index.name_of(cursor))
        cursor = parents.get(cursor)
    return " -> ".join(reversed(names))
