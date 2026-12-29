"""Private helpers of :mod:`py_ci_shared.optional_imports_guarded`, :mod:`py_ci_shared.ci_install_covers_entry_imports` and
:mod:`py_ci_shared.ci_install_covers_conftest`: which files of the repository a start loads, which packages it does not get along without, and what the project
declares (``[project.dependencies]`` and each extra).
"""

from __future__ import annotations

import ast
import copy
import functools
import weakref
from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, NamedTuple, Optional, Union

from ._ci_install_parts import Provided, Repo, add_project, extra_names
from ._ci_markers import Version, ever_stdlib, in_stdlib
from ._core.packed import pack, unpack
from ._core import SourceError, UnparsedFilesError, parse_source
from ._core.folders import Folders
from ._core.source import parse_text
from ._import_guards import RUNS, Env, ModuleImport, ModuleReader, always, read_module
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


class Own(NamedTuple):
    """What an import statement finds in the repository."""

    files: list[Path]  # that run: the ``__init__`` of each package on the way, the module, and each name that is a submodule
    complete: bool  # False when a part of it is not there: a module that is built or generated, or an attribute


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
        return self.folders.module(base, module) if base is not None else None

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
        above = set(path.parents)
        roots = [root for root in self.roots if root in above]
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


class _PackedLoads:
    """The :class:`Loads` of a file that nobody has asked about yet. A guard that is still open is a function and stays one."""

    __slots__ = ("_open", "_rest")

    def __init__(self, loads: Loads) -> None:
        self._open = {number: imp.when for number, imp in enumerate(loads.imports) if imp.when is not always and not isinstance(imp.when, _Constant)}
        self._rest = pack((loads.stubs, [imp._replace(when=always) if number in self._open else imp for number, imp in enumerate(loads.imports)]))

    def loads(self) -> Loads:
        stubs, imports = unpack(self._rest)
        return Loads(tuple(imp._replace(when=self._open[number]) if number in self._open else imp for number, imp in enumerate(imports)), stubs)


class Sources:
    """Reads each file of the repository once. A file that cannot be read goes to *unreadable* and loads nothing."""

    _KEPT = 64  # whole readers, each of which holds the syntax tree of its file
    _closed = False  # set on the probe of :meth:`settled`, which must not read a file

    def __init__(self, index: ModuleIndex, unreadable: Callable[[Path, SourceError], None]) -> None:
        self._index = index  # in which a flag of another file is looked up
        self._unreadable = unreadable
        self._loads: "dict[tuple[Path, bool], Union[Loads, _PackedLoads]]" = {}
        self._readers: dict[tuple[Path, bool], Optional[ModuleReader]] = {}

    def seed(self, path: Path, loads: Loads) -> None:
        """Take what a file loads from somebody who read it already, so that it is not parsed here."""
        self._loads[path, False] = _PackedLoads(loads)

    def take(self, path: Path, source: str, tree: ast.Module) -> None:
        """Note what the file of *tree* loads, read by somebody else. Its guards stay open: a flag of another file is looked up when an environment asks."""
        reader = read_module(path, source, tree, self._foreign())
        self.seed(path, Loads(tuple(reader.imports), frozenset(reader.stubs)))

    def settled(self, path: Path, source: str, tree: ast.Module, env_of: "Callable[[Sources], Env]") -> Optional[Loads]:
        """What the file of *tree* loads, with each guard decided now for the environment ``env_of(sources)``, so that neither the tree nor the reader has to
        be kept. None when a guard asks another file of the repository (a flag set there, or whether it loads): that one is not known yet."""
        probe = Sources(self._index, self._unreadable)
        probe._closed = True
        reader = read_module(path, source, tree, probe.foreign)
        env = env_of(probe)
        try:
            imports = tuple(imp if imp.marked else imp._replace(when=_Constant(imp.when(env))) for imp in reader.imports)
        except _AnotherFile:  # best-effort: None is "not known yet", and the caller then decides this file at the end of the walk
            return None
        return Loads(imports, frozenset(reader.stubs))

    def loads(self, path: Path, pytest_file: bool = False) -> Loads:
        key = (path, pytest_file)
        if key not in self._loads:
            reader = self.reader(path, pytest_file)
            self._loads[key] = Loads(tuple(reader.imports), frozenset(reader.stubs)) if reader is not None else Loads()
        known = self._loads[key]
        if isinstance(known, _PackedLoads):
            known = self._loads[key] = known.loads()
        return known

    def reader(self, path: Path, pytest_file: bool = False) -> Optional[ModuleReader]:
        key = (path, pytest_file)
        if key not in self._readers:
            if self._closed:
                raise _AnotherFile
            reader = None
            try:
                source, tree = parse_source(path)
                reader = read_module(path, source, tree, self._foreign(), pytest_file=pytest_file)
            except SourceError as exc:
                self._unreadable(path, exc)
            while len(self._readers) >= self._KEPT:
                del self._readers[next(iter(self._readers))]
            self._readers[key] = reader
        return self._readers[key]

    def code(self, path: Path, source: str) -> ModuleReader:
        """The reader of code that stands in no file: *path* is where it would lie. ``SyntaxError`` or ``ValueError`` when it is no Python."""
        return read_module(path, source, parse_text(source, str(path)), self._foreign())

    def _foreign(self) -> "Callable[[Path, int, str], Optional[ModuleReader]]":
        """:meth:`foreign` for a reader that is kept here: held weakly, or each reader and its syntax tree would keep these sources, and they the reader."""
        weak = weakref.ref(self)

        def foreign(path: Path, level: int, module: str) -> Optional[ModuleReader]:
            sources = weak()
            if sources is None:
                raise ReferenceError(f"a guard of {path} was asked after the sources that it was read from were gone")
            return sources.foreign(path, level, module)

        return foreign

    def foreign(self, path: Path, level: int, module: str) -> Optional[ModuleReader]:
        """The reader of the module that *path* names, for a flag that is imported from there."""
        file = self._index.module_file(path, level, module)
        return self.reader(file) if file is not None else None


class _AnotherFile(Exception):  # noqa: N818 - no error: a guard cannot be decided from one file
    pass


@dataclass(frozen=True)
class _Constant:
    """A guard that was decided: the same level in every environment."""

    level: int

    def __call__(self, _env: Env, /) -> int:
        return self.level


class Needed(NamedTuple):
    """An import of a package from outside the repository without which the start fails."""

    path: Path
    line: int
    module: str


@dataclass
class Loading:
    """What a start loads."""

    paths: list[Path]  # by their number in the loader: a start loads thousands of files, and Python hashes and compares a Path slowly
    first: dict[int, Optional[int]] = field(default_factory=dict)  # the number of each file -> that of the one that imported it first, None for a start
    needs: list[Needed] = field(default_factory=list)

    @functools.cached_property
    def parents(self) -> dict[Path, Optional[Path]]:
        """Each file -> the one that imported it first, None for a start."""
        return {self.paths[file]: None if parent is None else self.paths[parent] for file, parent in self.first.items()}


class _Steps(NamedTuple):
    """What one file asks for when it is loaded."""

    needs: list[Needed]
    files: list[Path]
    numbers: tuple[int, ...]  # of *files*, each once
    stubs: frozenset[str]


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
        self._python, self._system, self._exact = python, system, exact
        self._steps: dict[tuple[Path, bool, bool], _Steps] = {}
        self._numbered: dict[tuple[int, bool, bool], _Steps] = {}  # the same by the number of the file
        self._numbers: dict[Path, int] = {}
        self._paths: list[Path] = []
        self._works: dict[Path, Optional[bool]] = {}

    def _env(self, main: bool = False) -> Env:
        """The environment as a guard sees it. Made for each file and not kept: it leads back to this loader, and an object that holds itself stays in memory
        with the whole import graph until the garbage collector looks for it."""
        return Env(self._python, self._system, self.has, main, self._exact)

    def env_with(self, sources: Sources) -> Env:
        """The environment of a file that is not run by itself, in which the files that a question leads to are read through *sources*."""
        other = copy.copy(self)
        other._sources, other._steps, other._numbered, other._works = sources, {}, {}, {}
        return other._env()

    def load(self, starts: Iterable[Path], *, main: Optional[Path] = None, pytest_files: Iterable[Path] = ()) -> Loading:
        """Load *starts* one after the other. *main* is the one of them that is run, *pytest_files* are read as pytest does."""
        found = Loading(self._paths)
        stubs: set[str] = set()
        for file, parent, steps in self._walk(starts, main, pytest_files):
            found.first[file] = parent
            found.needs += steps.needs
            stubs |= steps.stubs
        found.needs = [need for need in found.needs if need.module.partition(".")[0] not in stubs]
        return found

    def _number(self, path: Path) -> int:
        if path not in self._numbers:
            self._numbers[path] = len(self._paths)
            self._paths.append(path)
        return self._numbers[path]

    def _walk(self, starts: Iterable[Path], main: Optional[Path], pytest_files: Iterable[Path]) -> Iterator[tuple[int, Optional[int], _Steps]]:
        run = None if main is None else self._number(main)
        by_pytest = set(map(self._number, pytest_files))
        seen: set[int] = set()
        queue: deque[tuple[int, Optional[int]]] = deque((self._number(start), None) for start in starts)
        while queue:
            file, parent = queue.popleft()
            if file not in seen:
                seen.add(file)
                key = (file, file == run, file in by_pytest)
                steps = self._numbered.get(key)
                if steps is None:
                    steps = self._numbered[key] = self._steps_from(self._paths[file], *key[1:])
                yield file, parent, steps
                queue.extend((other, file) for other in steps.numbers if other not in seen)

    def _steps_from(self, path: Path, main: bool, pytest_file: bool) -> _Steps:
        key = (path, main, pytest_file)
        if key not in self._steps:
            loads = self._sources.loads(path, pytest_file)
            needs, files = self.steps_of(path, loads.imports, main)
            self._steps[key] = _Steps(needs, files, tuple(dict.fromkeys(map(self._number, files))), loads.stubs)
        return self._steps[key]

    def steps(self, path: Path, main: bool = False, pytest_file: bool = False) -> tuple[list[Needed], list[Path]]:
        """What *path* itself asks for when it is loaded: packages from outside, and files of the repository."""
        return self._steps_from(path, main, pytest_file)[:2]

    def steps_of(self, path: Path, imports: Iterable[ModuleImport], main: bool = False) -> tuple[list[Needed], list[Path]]:
        env = self._env(main)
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
            there = in_stdlib(top, self._python, self._system)
            return None if there and imp.names else there  # a name of the standard library can be newer than its module
        return all_of(self._provides(module) for module in asked_for(imp.module, imp.names))

    def _loads_well(self, path: Path) -> Optional[bool]:
        """Can this file of the repository be loaded: True when everything that it needs is there."""
        if path not in self._works:
            self._works[path] = None  # for a circle of questions
            answers = (self._provides(need.module) for _, _, steps in self._walk([path], None, ()) for need in steps.needs)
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
