"""Private helpers of :mod:`py_ci_shared.optional_imports_guarded`, :mod:`py_ci_shared.ci_install_covers_entry_imports` and
:mod:`py_ci_shared.ci_install_covers_conftest`: which files of the repository a start loads, which packages it does not get along without, and what the project
declares (``[project.dependencies]`` and each extra).
"""

from __future__ import annotations

import ast
import functools
import io
import os
import pickle  # nosec B403 -- only what packed_loads wrote is read
import weakref
import zlib
from array import array
from collections import deque
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional, Union

from ._ci_install_parts import Provided, Repo, add_project, extra_names
from ._ci_markers import Version, ever_stdlib, in_stdlib
from ._core import SourceError, UnparsedFilesError, parse_source
from ._core.folders import Folders
from ._core.node_index import tree_memo
from ._core.source import parse_text
from ._import_guards import RUNS, Env, Level, ModuleImport, ModuleReader, always, read_module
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


class Needed(NamedTuple):
    """An import of a package from outside the repository without which the start fails."""

    path: Path
    line: int
    module: str


class _Part(NamedTuple):
    """What neighbouring imports of a file ask for under one condition, None for those that always run."""

    when: Optional[Level]
    needs: list[Needed]
    files: list[Path]
    numbers: list[int]  # of *files*


class _Steps(NamedTuple):
    """What one file asks for when it is loaded."""

    needs: list[Needed]
    files: list[Path]
    numbers: tuple[int, ...]  # of *files*, each once
    stubs: frozenset[str]


class _Found(NamedTuple):
    """What the import statements of a file find where its names lie in certain roots."""

    parts: list[_Part]
    #: ``(needs, files, numbers of the files)`` when no import has a condition: the same in every environment then.
    always: Optional[tuple[list[Needed], list[Path], tuple[int, ...]]]


def _joined(parts: Sequence[_Part]) -> tuple[list[Needed], list[Path], tuple[int, ...]]:
    """What *parts* ask for together, and the numbers of the files, each once."""
    needs, files = [need for part in parts for need in part.needs], [path for part in parts for path in part.files]
    return needs, files, tuple(dict.fromkeys(number for part in parts for number in part.numbers))


class _Asked(NamedTuple):
    """The import statements of a file."""

    imports: Sequence[ModuleImport]  # held, or another list could get its ``id``
    tops: tuple[str, ...]  # the first parts of the names that are looked up in the roots
    found: dict[tuple[Optional[int], ...], _Found]  # by the number of the root in which each of *tops* lies


class Places:
    """What does not depend on the roots of an index, for all indexes of one run: the CI jobs of a repository start the same files from many folders, and what an
    import finds depends on nothing but the file and the root in which its first name lies."""

    def __init__(self, is_known: Callable[[str], bool] = lambda _: False, folders: Optional[Folders] = None) -> None:
        self.folders = folders if folders is not None else Folders()
        self._is_known = is_known
        # A start loads thousands of files, and Python hashes and compares a Path slowly: the loaders call each file by one number.
        self.paths: list[Path] = []
        self._numbers: dict[Path, int] = {}
        self._siblings: dict[Path, dict[str, bool]] = {}  # folder -> name -> does it lie there
        self._beside: dict[Path, dict[str, bool]] = {}  # the same for the folder of a file
        self._alone: dict[str, bool] = {}
        self.asked: dict[tuple[int, bool, int], _Asked] = {}

    def number(self, path: Path) -> int:
        number = self._numbers.setdefault(path, len(self.paths))
        if number == len(self.paths):
            self.paths.append(path)
        return number

    def is_sibling(self, path: Path, top: str) -> bool:
        """*top* is a module or package next to *path*, which is a script: its directory (no ``__init__.py``) is on ``sys.path``. Told from the listing of the
        folder, once per (directory, name)."""
        beside = self._beside.get(path)
        if beside is None:
            beside = self._beside[path] = self._siblings.setdefault(path.parent, {})
        known = beside.get(top)
        if known is None:
            folder = path.parent
            known = beside[top] = not self.folders.is_package(folder) and self.holds(folder, top)
        return known

    def is_alone(self, path: Path) -> bool:
        """*path* lies in a package, so that nothing beside it comes before the roots."""
        folder = os.fspath(path).rpartition(os.sep)[0]
        known = self._alone.get(folder)
        if known is None:
            known = self._alone[folder] = self.folders.is_package(path.parent)
        return known

    def holds(self, folder: Path, top: str) -> bool:
        listed = self.folders.listed(folder)
        return f"{top}.py" in listed.files or (top in listed.folders and (self.folders.is_package(folder / top) or not self._is_known(top)))


class ModuleIndex:
    """Where first-party modules live: each root is a directory that ``sys.path`` can start from. The indexes of one run share their *places*.

    *is_known* tells for an import name whether a distribution that the project names brings it. A folder of that name without an ``__init__.py`` (``docker/``
    with the Dockerfile) is no module then: Python prefers an installed package to such a folder."""

    def __init__(
        self, roots: Iterable[Path], is_known: Callable[[str], bool] = lambda _: False, folders: Optional[Folders] = None, places: Optional[Places] = None
    ) -> None:
        self.places = places if places is not None else Places(is_known, folders)
        self.folders, self.paths, self.number = self.places.folders, self.places.paths, self.places.number
        self.roots = [r for r in dict.fromkeys(Path(r).resolve() for r in roots) if r.is_dir()]
        self._homes: dict[str, Optional[Path]] = {}
        self._home_numbers: dict[str, Optional[int]] = {}
        #: The steps of the files without a condition, which are the same in every environment, by (number of the file, read by pytest, with markers).
        self.fixed: dict[tuple[int, bool, bool], _Steps] = {}
        #: What an import finds that looks in the roots, by its module and names: thousands of files hold the same few lines.
        self._absolute: dict[tuple[str, tuple[str, ...]], tuple[list[Path], list[int], tuple[str, ...]]] = {}

    def extend(self, roots: Iterable[Path]) -> None:
        """Look in *roots* too, after the ones that are known already."""
        new = [root for root in roots if root not in self.roots]
        if new:
            self.roots += new
            self._homes = {top: home for top, home in self._homes.items() if home is not None}
            self._home_numbers.clear()
            self.fixed.clear()
            self._absolute.clear()

    def numbers(self, paths: Iterable[Path]) -> bytes:
        """*paths* as the bytes of their numbers: a short name for a list of thousands of files."""
        return array("I", map(self.number, paths)).tobytes()

    def home_of(self, top: str) -> Optional[Path]:
        """The first root that holds the module *top*."""
        if top not in self._homes:
            self._homes[top] = next((root for root in self.roots if self.places.holds(root, top)), None)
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
        return current.parent if self.places.is_sibling(current, top) else self.home_of(top)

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

    def _home_number(self, top: str) -> Optional[int]:
        if top not in self._home_numbers:
            home = self.home_of(top)
            self._home_numbers[top] = None if home is None else self.number(home)
        return self._home_numbers[top]

    def found_by(self, file: int, imports: Sequence[ModuleImport], marker: bool) -> _Found:
        """What the import statements of the file with the number *file* find, worked out once for all indexes that have its names in the same roots. Neither the
        Python version nor the system nor the packages change where a module of the repository lies. *marker* leaves out the imports marked as optional."""
        key = (file, marker, id(imports))
        asked = self.places.asked.get(key)
        if asked is None:
            path = self.paths[file]
            tops = dict.fromkeys([imp.module.partition(".")[0] for imp in imports if not imp.level])
            alone = self.places.is_alone(path)
            asked = self.places.asked[key] = _Asked(imports, tuple(top for top in tops if alone or not self.places.is_sibling(path, top)), {})
        homes = tuple(map(self._home_number, asked.tops))
        found = asked.found.get(homes)
        if found is None:
            found = asked.found[homes] = self._search(self.paths[file], imports, marker)
        return found

    def _search(self, current: Path, imports: Sequence[ModuleImport], marker: bool) -> _Found:
        parts: list[_Part] = []
        alone = self.places.is_alone(current)
        for imp in imports:
            if marker and imp.marked:
                continue
            when = None if imp.when is always else imp.when
            if not parts or parts[-1].when is not when:
                parts.append(_Part(when, [], [], []))
            key = imp.module, imp.names
            if imp.level or (not alone and self.places.is_sibling(current, imp.module.partition(".")[0])):
                files, numbers, needs = self._answer(self.find(current, imp), *key)
            else:
                files, numbers, needs = self._absolute.get(key) or self._absolute.setdefault(key, self._answer(self.find(current, imp), *key))
            if files:
                parts[-1].files.extend(files)
                parts[-1].numbers.extend(numbers)
            if needs:
                parts[-1].needs.extend([Needed(current, imp.line, module) for module in needs])
        return _Found(parts, None if any(part.when is not None for part in parts) else _joined(parts))

    def _answer(self, own: Optional[Own], module: str, names: tuple[str, ...]) -> tuple[list[Path], list[int], tuple[str, ...]]:
        """The files of the repository that an import finds, their numbers, and the modules from outside that it needs."""
        if own is not None:
            return own.files, list(map(self.number, own.files)), ()
        return [], [], () if ever_stdlib(module.partition(".")[0]) else tuple(asked_for(module, names))

    def name_of(self, path: Path) -> str:
        """The dotted name of a file under the nearest root, its file name when that says nothing."""
        above = set(path.parents)
        roots = [root for root in self.roots if root in above]
        if not roots:
            return path.name
        parts = path.relative_to(max(roots, key=lambda root: len(root.parts))).with_suffix("").parts
        return ".".join(parts[:-1] if parts[-1] == "__init__" else parts) or path.name


# --------------------------------------------------------------------------------------------------------------------
# loading


class Loads(NamedTuple):
    """What the statements of a file load."""

    imports: tuple[ModuleImport, ...] = ()
    stubs: frozenset[str] = frozenset()  # top-level names that the file puts into sys.modules by itself


def _foreign_later(_path: Path, _level: int, _module: str) -> Optional[ModuleReader]:
    """Stands in a packed guard for the way to another file: :func:`_unpacked` puts the one of the sources that hold it in its place."""
    raise LookupError("a packed guard was asked before it was unpacked")


def packed_loads(path: Path, source: str, tree: ast.Module) -> Optional[bytes]:
    """What the file of *tree* loads, written down with its guards open: a flag of another file is looked up when an environment asks. It depends on this file
    alone, so a shared pass remembers it. None for guards that are nested too deeply to write: the file is then read when a start reaches it."""

    def written() -> Optional[bytes]:
        reader = read_module(path, source, tree, _foreign_later)
        try:
            return zlib.compress(pickle.dumps((tuple(reader.imports), frozenset(reader.stubs)), pickle.HIGHEST_PROTOCOL), 1)
        except RecursionError:  # best-effort: None, and the docstring says what follows
            return None

    return tree_memo(tree, f"import_graph.packed_loads {path}", written)


class _Unpickler(pickle.Unpickler):  # nosec B301
    def __init__(self, data: bytes, foreign: "Callable[[Path, int, str], Optional[ModuleReader]]") -> None:
        super().__init__(io.BytesIO(data))
        self._foreign = foreign

    def find_class(self, module: str, name: str) -> Any:
        return self._foreign if name == _foreign_later.__name__ else super().find_class(module, name)


def _unpacked(data: bytes, foreign: "Callable[[Path, int, str], Optional[ModuleReader]]") -> Loads:
    return Loads(*_Unpickler(zlib.decompress(data), foreign).load())  # deserialize-ok: written by packed_loads, in this process or in the user's own cache


class Sources:
    """Reads each file of the repository once. A file that cannot be read goes to *unreadable* and loads nothing."""

    _KEPT = 64  # whole readers, each of which holds the syntax tree of its file

    def __init__(self, index: ModuleIndex, unreadable: Callable[[Path, SourceError], None]) -> None:
        self._index = index  # in which a flag of another file is looked up
        self._unreadable = unreadable
        self._loads: "dict[tuple[Path, bool], Union[Loads, bytes]]" = {}
        self._readers: dict[tuple[Path, bool], Optional[ModuleReader]] = {}

    def seed(self, path: Path, data: bytes) -> None:
        """Take what :func:`packed_loads` wrote about a file that somebody else read, so that it is not parsed here."""
        self._loads[path, False] = data

    def loads(self, path: Path, pytest_file: bool = False) -> Loads:
        key = (path, pytest_file)
        if key not in self._loads:
            reader = self.reader(path, pytest_file)
            self._loads[key] = Loads(tuple(reader.imports), frozenset(reader.stubs)) if reader is not None else Loads()
        known = self._loads[key]
        if isinstance(known, bytes):
            known = self._loads[key] = _unpacked(known, self._foreign())
        return known

    def reader(self, path: Path, pytest_file: bool = False) -> Optional[ModuleReader]:
        key = (path, pytest_file)
        if key not in self._readers:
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
        self._steps: dict[tuple[int, bool, bool], _Steps] = {}  # by (number of the file, is it the one that is run, read by pytest)
        self._works: dict[Path, Optional[bool]] = {}

    def _env(self, main: bool = False) -> Env:
        """The environment as a guard sees it. Made for each file and not kept: it leads back to this loader, and an object that holds itself stays in memory
        with the whole import graph until the garbage collector looks for it."""
        return Env(self._python, self._system, self.has, main, self._exact)

    def load(self, starts: Iterable[Path], *, main: Optional[Path] = None, pytest_files: Iterable[Path] = ()) -> Loading:
        """Load *starts* one after the other. *main* is the one of them that is run, *pytest_files* are read as pytest does."""
        found = Loading(self.index.paths)
        stubs: set[str] = set()
        for file, parent, steps in self._walk(starts, main, pytest_files):
            found.first[file] = parent
            found.needs += steps.needs
            if steps.stubs:
                stubs |= steps.stubs
        found.needs = [need for need in found.needs if need.module.partition(".")[0] not in stubs]
        return found

    def _walk(self, starts: Iterable[Path], main: Optional[Path], pytest_files: Iterable[Path]) -> Iterator[tuple[int, Optional[int], _Steps]]:
        run = None if main is None else self.index.number(main)
        by_pytest = set(map(self.index.number, pytest_files))
        queue: deque[tuple[int, Optional[int]]] = deque((file, None) for file in dict.fromkeys(map(self.index.number, starts)))
        seen = {file for file, _ in queue}
        while queue:
            file, parent = queue.popleft()
            key = (file, file == run, file in by_pytest)
            yield file, parent, (steps := self._steps.get(key) or self._steps_from(*key))
            for other in steps.numbers:
                if other not in seen:
                    seen.add(other)
                    queue.append((other, file))

    def _steps_from(self, file: int, main: bool, pytest_file: bool) -> _Steps:
        steps = self.index.fixed.get((file, pytest_file, self._marker))
        if steps is not None:
            self._steps[file, main, pytest_file] = steps
            return steps
        path = self.index.paths[file]
        loads = self._sources.loads(path, pytest_file)
        found = self.index.found_by(file, loads.imports, self._marker)
        needs, files, numbers = found.always if found.always is not None else self._where_it_runs(found, main)
        steps = self._steps[file, main, pytest_file] = _Steps(needs, files, numbers, loads.stubs)
        if found.always is not None:
            self.index.fixed[file, pytest_file, self._marker] = steps
        return steps

    def _where_it_runs(self, found: _Found, main: bool) -> tuple[list[Needed], list[Path], tuple[int, ...]]:
        env = self._env(main)
        return _joined([part for part in found.parts if part.when is None or part.when(env) == RUNS])

    def steps(self, path: Path, main: bool = False, pytest_file: bool = False) -> tuple[list[Needed], list[Path]]:
        """What *path* itself asks for when it is loaded: packages from outside, and files of the repository."""
        key = (self.index.number(path), main, pytest_file)
        return (self._steps.get(key) or self._steps_from(*key))[:2]

    def steps_of(self, path: Path, imports: Sequence[ModuleImport], main: bool = False) -> tuple[list[Needed], list[Path]]:
        found = self.index.found_by(self.index.number(path), imports, self._marker)
        return (found.always if found.always is not None else self._where_it_runs(found, main))[:2]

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
