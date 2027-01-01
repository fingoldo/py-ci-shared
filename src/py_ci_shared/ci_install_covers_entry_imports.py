"""The extras a CI job installs must cover what the module it runs imports when it starts.

A job that runs ``python -m mypkg.nightly`` (or ``python scripts/run.py``, or ``pytest <test file>``) loads that module and
everything it imports at module level, before a single line of its own code runs. When one of those modules does a bare
``import pywt`` and the distribution (``pywavelets``) is only in a ``signal`` extra the job never installed, the job dies at
startup with ``ModuleNotFoundError``, and does so on every run. In the shipped case a nightly installed ``.[dev]``, its
entry module imported ``pywt`` at module level, and the package declares ``pywavelets`` only in the ``signal`` extra: the
nightly was red from its first scheduled run to the day someone read the log::

    - run: pip install -e ".[dev]"
    - run: python -m mypkg.nightly --dry-run    # mypkg/features.py: import pywt  (pywavelets: extra `signal` only)

The ``run:`` steps of every job are read in order, as the shell runs them, by the walk that
:mod:`py_ci_shared.ci_install_covers_conftest` uses: what ``pip``, ``uv pip``, ``uv sync``, ``uv run`` and local actions
install, once for each combination of the matrix. An entry is every start of Python code: ``python -m module``, ``python
script.py``, ``python -c "..."`` and code from a heredoc, a console script of ``[project.scripts]``, any of them behind
``coverage run``, ``uv run``, ``timeout`` and the like, and with ``include_pytest`` a ``pytest`` command, whose arguments and
configuration file tell which test files and conftests it loads.

At each entry the module-level imports are followed through the modules of the repository, as Python runs them in that job:
an import behind a guard counts only where the guard lets it run (``try/except ImportError`` that goes on, an availability
flag of any file, ``find_spec``, ``importorskip``, ``TYPE_CHECKING``, a test of ``sys.version_info`` or ``sys.platform``). A
handler that ends in ``raise`` or ``sys.exit("pip install ...")`` is no guard here: the job still fails. A line with
``# optional-import-ok: <reason>`` is left out. A third-party import is reported when its distribution is declared in
``pyproject.toml`` (a dependency or any extra) but nothing the job installed before the command provides it; the finding
names the extra that declares it and the import chain from the entry. A folder without an ``__init__.py`` that is called like
the import of a declared distribution (``docker/`` with the Dockerfile) is not taken for a module.

Not judged, never silently: a job that does not install the project itself, a job with an install form this reader cannot
evaluate (``poetry install``, ``-r "$FILE"``, a third-party action that may install packages), an entry whose file or name
only the running job knows, and one that runs in an environment of its own (``uvx``, ``tox``). :func:`scan_ci_entries` returns
them with their reasons, and a green gate names them in its note, together with the imports that no declared distribution
provides (the conftest gate and ``optional_imports_guarded`` own those). ``name_map`` (``{"cv2": "opencv-python"}``) maps an
import name to its distribution like in ``optional_imports_guarded``; ``exclude`` lists workflow file names or path fragments
to skip; ``acknowledge`` (``{"ci.yml::gpu": "the image holds the CUDA packages"}``) leaves out a job whose packages come from
somewhere this check cannot see, such as the image of a ``container:``.

Not followed: a function that a module calls while it is loaded, the submodules that ``from package import *`` takes from
``__all__``, and what an installed package brings along by itself (``pip install scikit-image`` also gives ``pywt``: install
what is imported by its own name).

The dynamic twin, :func:`assert_entry_imports_without_extras`, is for the test suite of the repo: it starts the entries in a
subprocess in which the import names of every distribution of the NOT installed extras raise ``ModuleNotFoundError``, so a
guarded import the static reader misjudged (or a lazy path executed at import) still shows up::

    def test_the_nightly_starts_without_the_signal_extra():
        assert_entry_imports_without_extras(REPO_ROOT, [["mypkg.nightly", "--dry-run"], "mypkg"], blocked_extras=["signal", "gpu"])
"""

from __future__ import annotations

import concurrent.futures
import functools
import logging
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional, Union

from ._ci_install_parts import Provided, Repo
from ._ci_jobs import Job, Started, read_jobs, rows_text
from ._ci_markers import Version, ever_stdlib
from ._core import Baseline, EmptyScanError, Finding, UnparsedFilesError
from ._core.folders import Folders
from ._core.outcome import add_note
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._import_graph import Declared, Loader, ModuleIndex, Needed, Places, Sources, chain, packed_loads, read_declared
from ._import_guards import Env, ModuleImport
from ._import_names import BUILTIN_ALIASES, MORE_ALIASES, distributions, imports_of, installed_top_levels
from ._pytest_config import Collection as PytestRun
from ._pytest_config import PytestReader
from ._shell_words import is_known

logger = logging.getLogger(__name__)

__all__ = [
    "RULE",
    "EntryScan",
    "Skipped",
    "assert_ci_install_covers_entry_imports",
    "assert_entry_imports_without_extras",
    "blocked_import_names",
    "find_ci_install_covers_entry_imports",
    "scan_ci_entries",
]

RULE = "ci-install-missing-entry-import"


# --------------------------------------------------------------------------------------------------------------------
# what a scan finds


class Skipped(NamedTuple):
    """An entry that was not judged, and why."""

    job: str  # ``ci.yml::test``
    line: int
    command: str
    why: str


@dataclass
class EntryScan:
    """The entries of all workflows, held against what their jobs install."""

    findings: list[Finding] = field(default_factory=list)
    judged: list[tuple[str, int, str]] = field(default_factory=list)  # (job, line, command)
    skipped: list[Skipped] = field(default_factory=list)
    unmapped: dict[str, str] = field(default_factory=dict)  # import name -> where, for packages that the project declares nowhere
    unreadable: list[Finding] = field(default_factory=list)
    workflows: int = 0

    def skip(self, job: str, line: int, command: str, why: str) -> None:
        one = Skipped(job, line, command, why)
        if one not in self.skipped:
            self.skipped.append(one)

    def summary(self) -> str:
        """How much was judged, and what was not, by job and reason."""
        others = {(one.job, one.line, one.command) for one in self.skipped if one.command} - set(self.judged)
        lines = [f"judged {len(self.judged)} of {len(self.judged) + len(others)} entries"]
        reasons = Counter((one.job, one.why) for one in self.skipped)
        lines += [f"not judged in {job}: {count} {'entry' if count == 1 else 'entries'}, {why}" for (job, why), count in reasons.items()]
        if self.unmapped:
            lines.append("no declared distribution provides " + ", ".join(f"{name} ({where})" for name, where in sorted(self.unmapped.items())))
        return "\n".join(lines)


@dataclass
class _Gap:
    job: Job
    entry: Started
    dist: str
    lacks: str  # what the message says about the distribution
    sites: list[tuple[str, int, str, str]] = field(default_factory=list)  # (file, line, import, chain)
    rows: set[tuple[Version, Optional[str]]] = field(default_factory=set)

    def finding(self, every_system: Collection[Optional[str]]) -> Finding:
        file, line, module, how = self.sites[0]
        more = len(self.sites) - 1
        rows = rows_text([python for python, _ in self.rows], [system for _, system in self.rows], every_system)
        message = (
            f"job {self.job.name!r}{rows} runs `{self.entry.command}`, which imports {module!r} at module level ({file}:{line}"
            f"{'; ' + how if ' -> ' in how else ''})" + (f", and {more} more import(s) of it" if more > 0 else "") + f", but its install steps {self.lacks}"
        )
        return Finding(self.job.workflow, self.entry.line, RULE, message, key=f"{RULE}::{self.job.workflow}::{self.job.name}::{self.dist}")


# --------------------------------------------------------------------------------------------------------------------
# one scan


class _Packages:
    """What a job has installed when it starts an entry."""

    def __init__(self, declared: Optional[Declared], name_map: Mapping[str, Any], installed: frozenset[str]) -> None:
        self.installed = installed
        self._declared = frozenset(declared.known) if declared is not None else frozenset()
        self._name_map = name_map
        self._names: dict[str, list[str]] = {}
        self._has: dict[str, bool] = {}

    def names(self, module: str) -> list[str]:
        """The distributions any one of which provides *module*."""
        if module not in self._names:
            self._names[module] = distributions(module, self._name_map, self._declared | self.installed)
        return self._names[module]

    def has(self, module: str) -> bool:
        """Is one of the distributions of *module* installed? Asked once per module: the files of a test run name the same few hundreds of them a million times."""
        if module not in self._has:
            self._has[module] = not self.installed.isdisjoint(self.names(module))
        return self._has[module]

    def is_declared(self, module: str) -> bool:
        return not self._declared.isdisjoint(self.names(module))

    def provides(self, module: str) -> Optional[bool]:
        """Is *module* there? Nobody can tell for a package that the project does not declare: another one may bring it along."""
        if self.has(module):
            return True
        return False if self.is_declared(module) else None


@dataclass
class _Entry:
    """What a start loads first."""

    index: ModuleIndex
    files: list[Path] = field(default_factory=list)
    main: Optional[Path] = None  # the one of *files* that is run
    conftests: frozenset[Path] = frozenset()
    plugins: frozenset[Path] = frozenset()
    imports: tuple[ModuleImport, ...] = ()  # of code that stands in the workflow, or of the package from outside that is started
    place: Path = Path()  # where that code would lie
    of: Optional[PytestRun] = None  # the pytest run that it is, which tells it apart from any other one


@dataclass
class _Run:
    """What one scan shares between its entries."""

    repo: Repo
    declared: Declared
    name_map: Mapping[str, Any]
    include_pytest: bool
    found: EntryScan = field(default_factory=EntryScan)
    gaps: dict[tuple[str, str, str], _Gap] = field(default_factory=dict)
    systems: dict[str, set[Optional[str]]] = field(default_factory=dict)  # the systems on which a job runs

    def __post_init__(self) -> None:
        self._folders = Folders()
        self._declared_names = _Packages(self.declared, self.name_map, frozenset())
        self._indexes: dict[tuple[Path, ...], ModuleIndex] = {}
        self._places = Places(self._declared_names.is_declared, self._folders)
        self._everywhere = ModuleIndex([], places=self._places)  # in which a flag of another file is looked up
        # The callbacks below hold what they need and not the run: a run that holds itself stays in memory, with the import graph, after the scan.
        self._sources = sources = Sources(self._everywhere, self.repo.unreadable)
        self._packages: dict[frozenset[str], _Packages] = {}
        self._installs: dict[tuple[int, Version, Optional[str]], tuple[Provided, _Packages]] = {}  # the first is held, or another one could get its ``id``
        self._loaders: dict[tuple[tuple[Path, ...], Version, Optional[str], frozenset[str]], Loader] = {}
        self._pytest_entries: "dict[tuple[int, int], _Entry]" = {}
        self._lacking: "dict[tuple[Any, ...], list[tuple[Needed, Callable[[], str]]]]" = {}
        self._pytest = PytestReader(self.repo, lambda path: sources.reader(path, pytest_file=True))

    def seed(self, path: Path, loads: bytes) -> None:
        self._sources.seed(path, loads)

    # -- environments ---------------------------------------------------------------------------------------------------

    def module_index(self, roots: Sequence[Path]) -> ModuleIndex:
        """One :class:`ModuleIndex` per distinct root list for the whole scan: resolving the roots and probing the file system for the same modules is slow."""
        key = tuple(dict.fromkeys(roots))
        if key not in self._indexes:
            self._indexes[key] = ModuleIndex(key, places=self._places)
            self._everywhere.extend(self._indexes[key].roots)
        return self._indexes[key]

    def _index(self, started: Started, *first: Path) -> ModuleIndex:
        """Where an entry finds the modules of the repository: in *first*, on PYTHONPATH, and where the installed project comes from."""
        return self.module_index([*first, *started.search_path(), *(base for one in (started.cwd, self.repo.root) for base in (one, one / "src"))])

    def _installed(self, started: Started) -> _Packages:
        key = id(started.provided), started.python, started.system
        if key not in self._installs:
            names = frozenset(started.provided.available(started.python, started.system))
            self._installs[key] = started.provided, self._packages.setdefault(names, _Packages(self.declared, self.name_map, names))
        return self._installs[key][1]

    def _loader(self, index: ModuleIndex, started: Started) -> Loader:
        packages = self._installed(started)
        key = (tuple(index.roots), started.python, started.system, packages.installed)
        if key not in self._loaders:
            self._loaders[key] = Loader(self._sources, index, packages.provides, python=started.python, system=started.system)
        return self._loaders[key]

    # -- entries --------------------------------------------------------------------------------------------------------

    def judge(self, job: Job) -> None:
        for line, command, why in job.asides:
            self.found.skip(job.key, line, command, why)
        for line, command in job.delegated:
            self.found.skip(job.key, line, command, "what it starts is not read")
        self.systems[job.key] = {one.system for one in job.starts}
        for started in job.starts:
            entry = self._entry(job, started)
            if entry is not None and (entry.files or entry.imports):
                why_not = self._why_not(started)
                if why_not:
                    self.found.skip(job.key, started.line, started.command, why_not)
                else:
                    self._load(job, started, entry)

    def _why_not(self, started: Started) -> str:
        """Why nothing can be said about what a start finds installed, "" when that is known."""
        provided = started.provided
        if provided.unresolved:
            return f"an install step cannot be read: {provided.unresolved[0]}"
        if self.declared.project not in self._installed(started).installed | provided.projects:
            return f"no step before it installs {self.declared.project!r}"
        return "it is a probe, whose failure the job handles" if started.probe and started.start.kind == "code" else ""

    def _entry(self, job: Job, started: Started) -> Optional[_Entry]:
        """What *started* loads, None when it loads nothing that can be judged; the reason is noted unless there is nothing to judge."""
        kind = started.start.kind
        if kind == "pytest":
            return self._pytest_entry(job, started) if self.include_pytest else None
        try:
            return self._script(started) if kind == "script" else self._code(started) if kind == "code" else self._module(started)
        except LookupError as exc:
            self.found.skip(job.key, started.line, started.command, str(exc.args[0]))
            return None

    def _module(self, started: Started) -> Optional[_Entry]:
        """``python -m a.b`` and a console script. A package from outside the repository has to be there itself."""
        target = started.start.target
        if not is_known(target):
            raise LookupError("its name is known only to the running job")
        index = self._index(started, started.cwd)
        if target == "unittest":
            return _Entry(index, self._unittest_files(index, started.start.args))
        top = target.partition(".")[0]
        home = index.home_of(top)
        if home is None:
            return None if ever_stdlib(top) else _Entry(index, imports=(ModuleImport(started.line, target),), place=self.repo.root / "-m")
        found, end = self._folders.below(home, target)
        if end is None:
            raise LookupError(f"there is no module {target!r} in the repository")
        files = list(found)
        if started.start.kind == "import":
            return _Entry(index, files)
        if not end.name.endswith(".py") and "__main__.py" in self._folders.listed(end).files:
            files.append(end / "__main__.py")
        return _Entry(index, files, main=files[-1] if files else None)

    def _unittest_files(self, index: ModuleIndex, args: Sequence[str]) -> list[Path]:
        """The files of ``python -m unittest`` over module names and file paths."""
        names = [re.sub(r"[\\/]", ".", arg.removesuffix(".py")) for arg in args if not arg.startswith("-") and is_known(arg)]
        files = [path for name in names for path in index.resolve(name)]
        if not files:
            raise LookupError("the tests that unittest discovers are not followed")
        return list(dict.fromkeys(files))

    def _script(self, started: Started) -> _Entry:
        target = started.start.target
        if not is_known(target):
            raise LookupError("its path is known only to the running job")
        path = Path(os.path.normpath(started.cwd / target))
        if not self.repo.inside(path):
            raise LookupError("it lies outside the checkout")
        if path.is_dir():
            path = path / "__main__.py"
        if not path.is_file():
            raise LookupError("there is no such file in the repository")
        return _Entry(self._index(started, path.parent, started.cwd), [path], main=path)

    def _code(self, started: Started) -> Optional[_Entry]:
        """``python -c "..."``, a heredoc, a step with ``shell: python``. A value of the running job can stand anywhere in it, also for a module name."""
        text = re.sub(r"\x00[^\x00]*\x00", _HOLE, started.start.target)
        place = started.cwd / "<code>"
        index = self._index(started, started.cwd)
        try:
            reader = self._sources.code(place, text)
        except (SyntaxError, ValueError):
            raise LookupError("its code is not read: this interpreter cannot parse it") from None
        known = (imp for imp in reader.imports if _HOLE not in imp.module and imp.module.partition(".")[0] not in reader.stubs)
        imports = (imp._replace(line=started.line, names=tuple(name for name in imp.names if name != _HOLE)) for imp in known)
        return _Entry(index, imports=tuple(imports), place=place)

    def _pytest_entry(self, job: Job, started: Started) -> Optional[_Entry]:
        """The test files of a pytest command, the conftests on their way and the plugins of the repository."""
        near = self._loader(self._index(started), started)
        found = self._pytest.collection(started.cwd, started.start.args, started.variable("PYTEST_ADDOPTS"), Env(started.python, started.system, near.has))
        for why in found.unread:
            self.found.skip(job.key, started.line, started.command, why)
        homes = [self._folders.package_root(conftest) for conftest in found.conftests]
        index = self._index(started, *found.paths, *homes, started.cwd)
        key = id(found), id(index)  # both are kept by who made them
        if key not in self._pytest_entries:
            self._pytest_entries[key] = self._entry_of(found, index)
        return self._pytest_entries[key]

    def _entry_of(self, found: PytestRun, index: ModuleIndex) -> _Entry:
        plugins = [path for name in found.plugins for path in index.resolve(name)]
        files: list[Path] = []
        folders: set[str] = set()  # one package around thousands of test files is asked for once
        for one in [*found.conftests, *found.files]:
            folder = os.fspath(one).rpartition(os.sep)[0]
            if folder not in folders:
                folders.add(folder)
                files += self._folders.package_files(one)
            files.append(one)
        return _Entry(index, list(dict.fromkeys([*plugins, *files])), conftests=frozenset(found.conftests), plugins=frozenset(plugins), of=found)

    # -- imports --------------------------------------------------------------------------------------------------------

    def _load(self, job: Job, started: Started, entry: _Entry) -> None:
        loader = self._loader(entry.index, started)
        own, files = loader.steps_of(entry.place, entry.imports, main=True)
        judged = job.key, started.line, started.command
        if judged not in self.found.judged:
            self.found.judged.append(judged)
        packages = self._installed(started)
        for need in own:
            if not packages.has(need.module):
                self._need(job, started, need, job.workflow, lambda: "")
        for need, way in self._missing(loader, packages, (*files, *entry.files), entry):
            self._need(job, started, need, self.repo.rel(need.path), way)

    def _missing(self, loader: Loader, packages: _Packages, starts: "tuple[Path, ...]", entry: _Entry) -> "list[tuple[Needed, Callable[[], str]]]":
        """What an entry needs and *packages* lack, each with the way to the file that asks. The shards of a matrix start the same files with the same packages,
        and a loader is for one set of packages: the answer is worked out once."""
        read_by_pytest = entry.conftests | entry.plugins
        named = id(entry.of) if entry.of is not None else loader.index.numbers(starts)
        key = loader, named, entry.main, read_by_pytest, entry.conftests
        if key not in self._lacking:
            loading = loader.load(starts, main=entry.main, pytest_files=read_by_pytest)
            # what a conftest itself imports is judged by the conftest gate
            lacking = [need for need in loading.needs if not packages.has(need.module) and need.path not in entry.conftests]
            self._lacking[key] = [(need, functools.partial(chain, loading.parents, need.path, entry.index)) for need in lacking]
        return self._lacking[key]

    def _need(self, job: Job, started: Started, need: Needed, file: str, way: Callable[[], str]) -> None:
        """Note *need*, for which the job has no package. *way* tells how the entry reaches the file, which only a new finding asks."""
        names = self._installed(started).names(need.module)
        dist = next((name for group in (self.declared.every_extra, self.declared.core) for name in names if name in group), None)
        if dist is None:
            self.found.unmapped.setdefault(need.module, f"{file}:{need.line}")
            return
        key = job.workflow, job.name, dist
        if key not in self.gaps:
            self.gaps[key] = _Gap(job, started, dist, self._lacks(dist, started))
        gap = self.gaps[key]
        gap.rows.add((started.python, started.system))
        if not any(known[:2] == (file, need.line) for known in gap.sites):
            gap.sites.append((file, need.line, need.module, way()))

    def _lacks(self, dist: str, started: Started) -> str:
        """The end of the message: what the install steps leave out, and what to do about it."""
        provided, fails = started.provided, "ModuleNotFoundError when it starts"
        if dist in provided.dists or dist in provided.synced:
            return f"install {dist!r} only where its environment marker holds, which is not there: {fails}. Guard the import, or do not run the entry there"
        if dist in self.declared.every_extra:
            extras = ", ".join(repr(name) for name in self.declared.extras_of(dist))
            return f"never provide {dist!r}, which only the {extras} extra declares: {fails}. Install that extra in the job, or make the import lazy or guarded"
        reason = f" ({provided.doubts[0]})" if provided.doubts else ""
        return f"leave out {dist!r}, a dependency of the project{reason}: {fails}. Install it in the job"


_HOLE = "_a_value_of_the_running_job_"


# --------------------------------------------------------------------------------------------------------------------
# the gate


def scan_ci_entries(
    root: Union[str, Path],
    *,
    name_map: Optional[Mapping[str, Any]] = None,
    exclude: Iterable[str] = (),
    include_pytest: bool = True,
    acknowledge: Optional[Mapping[str, str]] = None,
) -> EntryScan:
    """Every entry of every workflow below *root*: the findings, what was judged, and what was not, with the reason.

    *acknowledge* maps ``"<workflow file name>::<job id>"`` to the reason why what that job has installed cannot be seen here; the job is left out.
    The ``pyproject.toml`` at *root* is required (``UnparsedFilesError`` without it)."""
    return _judged(_new_run(root, name_map, include_pytest), exclude, acknowledge)


def _new_run(root: Union[str, Path], name_map: Optional[Mapping[str, Any]], include_pytest: bool) -> _Run:
    base = Path(root)
    declared = read_declared(base, base / "pyproject.toml")
    return _Run(Repo(base.resolve()), declared, dict(name_map or {}), include_pytest)


def _judged(run: _Run, exclude: Iterable[str], acknowledge: Optional[Mapping[str, str]]) -> EntryScan:
    repo = run.repo
    acknowledged = {job: str(why) for job, why in (acknowledge or {}).items() if str(why).strip()}
    jobs, run.found.workflows = read_jobs(repo, tuple(exclude))
    for job in jobs:
        for started in job.starts if job.key in acknowledged else ():
            run.found.skip(job.key, started.line, started.command, f"acknowledged: {acknowledged[job.key]}")
        if job.key not in acknowledged:
            run.judge(job)
    for name in sorted(set(acknowledged) - {job.key for job in jobs}):
        run.found.skip(name, 0, "", "acknowledged, but no workflow has such a job")
    run.found.unreadable = list(dict.fromkeys(repo.problems))
    findings = (gap.finding(run.systems[gap.job.key]) for gap in run.gaps.values())
    run.found.findings = sorted(findings, key=lambda f: (f.path, f.line, f.message))
    return run.found


def _checked(scan: EntryScan, root: Union[str, Path], min_files: int, allow_unparsed: bool) -> list[Finding]:
    """The findings of *scan*, once enough was read."""
    if scan.unreadable and not allow_unparsed:
        raise UnparsedFilesError(
            f"{len(scan.unreadable)} file(s) could not be read or parsed, so they were not checked:\n  " + "\n  ".join(p.render() for p in scan.unreadable)
        )
    if scan.workflows < min_files:
        raise EmptyScanError(f"only {scan.workflows} workflow file(s) read under {Path(root) / '.github' / 'workflows'}; expected at least {min_files}")
    return scan.findings


def find_ci_install_covers_entry_imports(
    root: Union[str, Path],
    *,
    name_map: Optional[Mapping[str, Any]] = None,
    exclude: Iterable[str] = (),
    include_pytest: bool = True,
    acknowledge: Optional[Mapping[str, str]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> list[Finding]:
    """Every job whose entry command imports, at module level, a package that only an extra it did not install provides.

    ``min_files`` is the floor on workflow files read (``EmptyScanError`` below it); an unreadable workflow, pyproject or
    imported module raises ``UnparsedFilesError`` unless *allow_unparsed*. The ``pyproject.toml`` at *root* is required.
    """
    scan = scan_ci_entries(root, name_map=name_map, exclude=exclude, include_pytest=include_pytest, acknowledge=acknowledge)
    return _checked(scan, root, min_files, allow_unparsed)


def _assert_check(
    root: Union[str, Path],
    *,
    name_map: Optional[Mapping[str, Any]] = None,
    exclude: Iterable[str] = (),
    include_pytest: bool = True,
    acknowledge: Optional[Mapping[str, str]] = None,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    """The gate for a shared pass: the pass hands over every file of the repository, so the entries are judged at the end without parsing one again.

    A file that does not parse is no matter of its own here: it is reported when an entry reaches it, like a file outside the pass."""
    run = _new_run(root, name_map, include_pytest)
    taken: "dict[Path, bytes]" = {}

    def visit(parsed: ParsedFile) -> None:
        loads = packed_loads(parsed.path, parsed.source, parsed.tree)
        if loads is not None:
            taken[parsed.path] = loads

    def finish(_: ScanResult) -> None:
        for path, loads in taken.items():
            run.seed(path, loads)
        _enforce(_judged(run, exclude, acknowledge), root, baseline_path, refresh, min_files, allow_unparsed)

    return FileCheck(run.repo.root, visit, finish, rel_root=run.repo.root, min_files=0)


@checked_per_file(_assert_check, weight=7)
def assert_ci_install_covers_entry_imports(
    root: Union[str, Path],
    *,
    name_map: Optional[Mapping[str, Any]] = None,
    exclude: Iterable[str] = (),
    include_pytest: bool = True,
    acknowledge: Optional[Mapping[str, str]] = None,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on a job whose entry imports an extra the job does not install; with *baseline_path*, only on new ones.

    A green run says how many entries it judged, and which it did not, in its note and in the log."""
    run_check(
        _assert_check(
            root,
            name_map=name_map,
            exclude=exclude,
            include_pytest=include_pytest,
            acknowledge=acknowledge,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
        )
    )


def _enforce(scan: EntryScan, root: Union[str, Path], baseline_path: Optional[Union[str, Path]], refresh: bool, min_files: int, allow_unparsed: bool) -> None:
    found = _checked(scan, root, min_files, allow_unparsed)
    guidance = "install the extra the entry needs in that job, or make the module-level import lazy or guarded"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="ci_install_covers_entry_imports", refresh_command="PY_CI_SHARED_REFRESH=ci_install_covers_entry_imports")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
    elif found:
        raise AssertionError(
            f"{len(found)} CI job(s) run an entry that imports a package its install steps do not provide; {guidance}:\n  "
            + "\n  ".join(f.render() for f in found)
        )
    add_note(scan.summary())
    logger.info("ci_install_covers_entry_imports: %s", scan.summary())


# --------------------------------------------------------------------------------------------------------------------
# the dynamic twin


_BLOCKER = """
import importlib, importlib.abc, runpy, sys

BLOCKED = set(sys.argv[1].split(","))
KIND, TARGET = sys.argv[2], sys.argv[3]
sys.argv = [TARGET] + sys.argv[4:]


class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in BLOCKED:
            raise ModuleNotFoundError("blocked by the test: " + fullname, name=fullname)
        return None


sys.meta_path.insert(0, Blocker())

# Availability probes (``importlib.util.find_spec(name) is not None``) must report a blocked package as absent, as on a
# core-only install. The finder above still makes the real import fail. Probes that read sys.modules directly are left alone.
import importlib.util as _importlib_util

_real_find_spec = _importlib_util.find_spec


def _probe_find_spec(name, package=None):
    if name.split(".")[0] in BLOCKED:
        return None
    return _real_find_spec(name, package)


_importlib_util.find_spec = _probe_find_spec
if KIND == "import":
    importlib.import_module(TARGET)
else:
    runpy.run_module(TARGET, run_name="__main__", alter_sys=True)
"""

#: The same blocker for a batch of import entries in ONE interpreter: the first import pays for the package's heavy dependencies, the others reuse
#: what already imported (a module that failed is not left in ``sys.modules``, so a failing entry still fails). Prints one JSON list after the marker:
#: ``null`` for an entry that imported (or ended in ``SystemExit(0)``), the traceback tail for one that did not.
_BLOCKER_BATCH = """
import importlib, importlib.abc, importlib.util, json, sys, traceback

BLOCKED = set(sys.argv[1].split(","))
ENTRIES = json.loads(sys.argv[2])


class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in BLOCKED:
            raise ModuleNotFoundError("blocked by the test: " + fullname, name=fullname)
        return None


sys.meta_path.insert(0, Blocker())
_real_find_spec = importlib.util.find_spec


def _probe_find_spec(name, package=None):
    if name.split(".")[0] in BLOCKED:
        return None
    return _real_find_spec(name, package)


importlib.util.find_spec = _probe_find_spec
results = []
for target in ENTRIES:
    try:
        importlib.import_module(target)
        results.append(None)
    except SystemExit as exc:
        results.append(None if exc.code in (None, 0) else "SystemExit(" + repr(exc.code) + ")")
    except BaseException:
        results.append(traceback.format_exc()[-1500:])
sys.stdout.write("\\n<<BATCH-RESULTS>>" + json.dumps(results))
"""
BATCH_MARKER = "<<BATCH-RESULTS>>"


def blocked_import_names(root: Union[str, Path], blocked_extras: Iterable[str], name_map: Optional[Mapping[str, Any]] = None) -> list[str]:
    """Import names of every distribution the *blocked_extras* add beyond ``[project.dependencies]``.

    A name comes from *name_map* (inverted: ``{"pywt": "pywavelets"}``), the built-in alias table, the metadata of the
    distributions installed here, and the distribution name with ``-``/``.`` read as ``_``. Raises ``AssertionError`` for an
    extra the project does not declare and when nothing would be blocked (a test that blocks nothing proves nothing)."""
    base = Path(root)
    declared = read_declared(base, base / "pyproject.toml")
    wanted = list(dict.fromkeys(blocked_extras))
    unknown = [e for e in wanted if e not in declared.extras]
    if unknown:
        raise AssertionError(f"{base / 'pyproject.toml'} declares no extra named {unknown}; its extras are {sorted(declared.extras)}")
    dists = sorted(set().union(*(declared.extras[e] for e in wanted)) - declared.core) if wanted else []
    names = set(installed_top_levels(tuple(dists)))
    for dist in dists:
        names |= imports_of(dist, [dict(name_map or {}), BUILTIN_ALIASES, MORE_ALIASES])
    if not names:
        raise AssertionError(f"extras {wanted} add no distribution beyond the core dependencies, so nothing would be blocked")
    return sorted(names)


def _batch_failures(entries: Sequence[Union[str, Sequence[str]]], names: Sequence[str], base: Path, env: Mapping[str, str], timeout: float) -> list[str]:
    """Import every entry (module names only) in one interpreter with *names* blocked; one message per entry that did not import, in order."""
    import json

    modules = [entry for entry in entries if isinstance(entry, str)]
    if len(modules) != len(entries):
        raise AssertionError("single_process imports module names only; an entry that runs a module with arguments needs its own interpreter")
    proc = subprocess.run(
        [sys.executable, "-c", _BLOCKER_BATCH, ",".join(names), json.dumps(modules)],
        cwd=base,
        env=dict(env),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0 or BATCH_MARKER not in proc.stdout:
        return [f"import {' '.join(modules)} exited {proc.returncode}:\n{proc.stderr[-1500:]}"]
    results = json.loads(proc.stdout.split(BATCH_MARKER, 1)[1])
    return [f"import {module} exited 1:\n{tail}" for module, tail in zip(modules, results) if tail is not None]


def assert_entry_imports_without_extras(
    root: Union[str, Path],
    entries: Sequence[Union[str, Sequence[str]]],
    blocked_extras: Iterable[str],
    *,
    name_map: Optional[Mapping[str, Any]] = None,
    timeout: float = 600.0,
    python_path: Optional[Sequence[Union[str, Path]]] = None,
    workers: Optional[int] = None,
    single_process: bool = False,
) -> None:
    """Start each entry in a subprocess where the import names of every distribution of *blocked_extras* are unimportable.

    With *single_process* every entry (all must be module names) is imported one after the other in ONE interpreter instead of one interpreter each:
    the first import pays for the package's heavy dependencies and the rest reuse them, so a long list of entries costs about one start-up. A failing
    entry still fails (a module that raised is not left in ``sys.modules``) and is reported in the order of *entries*; what changes is that an
    entry can import because an earlier entry already imported its dependencies, which is equally valid under the same blocked names.

    An entry is a module name (``"mypkg"``: imported) or an argument list (``["mypkg.nightly", "--dry-run"]``: run like
    ``python -m mypkg.nightly --dry-run``). Raises ``AssertionError`` with the tail of the traceback for each entry that
    does not exit 0. ``python_path`` defaults to the repo root and its ``src``; the interpreter is the running one.
    The entries are independent, so up to *workers* of them run at once (default: the CPU count, at most 4, because each interpreter
    imports the whole package); the failures are reported in the order of *entries* whatever the schedule. An empty list of entries fails.
    """
    if not entries:
        raise AssertionError("no entry was given, so nothing would be started without the extras")
    base = Path(root).resolve()
    names = blocked_import_names(base, blocked_extras, name_map)
    paths = [str(p) for p in (python_path if python_path is not None else [base / "src", base])]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([*paths, os.environ.get("PYTHONPATH", "")]).strip(os.pathsep), "PYTHONIOENCODING": "utf-8"}

    def probe(entry: Union[str, Sequence[str]]) -> Optional[str]:
        kind, target, args = ("import", entry, []) if isinstance(entry, str) else ("run", entry[0], list(entry[1:]))
        proc = subprocess.run(
            [sys.executable, "-c", _BLOCKER, ",".join(names), kind, target, *args],
            cwd=base,
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0:
            return f"{kind} {target} {' '.join(args)}".strip() + f" exited {proc.returncode}:\n{proc.stderr[-1500:]}"
        return None

    if single_process:
        failures = _batch_failures(entries, names, base, env, timeout)
    else:
        parallel = max(1, min(workers if workers is not None else 4, len(entries), os.cpu_count() or 1))
        with concurrent.futures.ThreadPoolExecutor(max_workers=parallel) as pool:
            failures = [result for result in pool.map(probe, entries) if result is not None]
    if failures:
        raise AssertionError(
            f"with {sorted(set(blocked_extras))} unimportable ({len(names)} names blocked), {len(failures)} entry(ies) fail to start:\n  "
            + "\n  ".join(failures)
        )
