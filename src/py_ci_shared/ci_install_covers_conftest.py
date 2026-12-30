"""Every CI job that runs pytest installs what the repo's ``conftest.py`` files import when pytest starts.

A ``conftest.py`` is imported before a single test is collected, and so are the session hooks it defines
(``pytest_addoption``, ``pytest_configure``, ...). When one of them imports a third-party package that the job never
installed, the job dies at collection with ``ModuleNotFoundError`` and no test runs. Three regressions of exactly this
shape landed in four days (2026-09/10): pyutilz's ``numba-coverage.yml`` installed ``-e ".[...,dev]"`` but dropped the
``-r requirements-dev.txt`` that carries the py-ci-shared pin, while ``tests/conftest.py`` imports
``py_ci_shared.code_audit_meta`` inside ``pytest_addoption``; the nightly was red for five days before anyone looked.

The check is static. It reads the ``run:`` steps of every job of ``.github/workflows/*.yml`` in order, as the shell runs
them (variables, functions, ``cd``, ``bash -c``, subshells, the scripts of the repository), once for each combination of the
job's matrix and without the steps whose ``if:`` can never hold. At each start of pytest (``pytest``, ``python -m pytest``,
``uv run pytest``, ``coverage run -m pytest``, ...) it compares what pytest loads with what the job has installed by then:

* ``pip install`` / ``python -m pip install`` / ``uv pip install`` with requirement names (version specifiers, extras
  and environment markers parsed), ``-r file`` (recursive, relative to the working directory), ``--group``
  (PEP 735), ``-e .[extras]`` / ``.[extras]`` (the project itself, ``[project].dependencies`` and the named
  ``[project.optional-dependencies]``, self-references such as ``pkg[other]`` included), ``name @ git+https://...``,
  ``git+https://...#egg=name`` and a local path outside the checkout (read as the distribution its directory names);
* ``uv sync``, ``uv export`` and ``uv run`` (which syncs first) with a ``uv.lock`` present: every package in the
  lock is treated as provided, since the lock pins the full transitive set;
* local composite actions (``uses: ./.github/actions/x``, ``inputs`` substituted) and py-ci-shared's own
  ``install-pyutilz`` action.

What is REQUIRED is every third-party import that runs when pytest loads the ``conftest.py`` files of the invocation:
those that its arguments, ``testpaths``, ``--ignore``, ``norecursedirs`` and ``collect_ignore`` lead to, as pytest reads its
command line and its configuration file. Read are the module level and the session hooks, the modules that a conftest's
``pytest_plugins`` names and those of ``-p <plugin>``. An import behind a guard is required only where the guard lets it run:
a ``try`` that catches ``ImportError`` and goes on, ``if TYPE_CHECKING``, ``importorskip``, a flag that tells whether an
optional package is there, a test of ``sys.version_info`` or ``sys.platform``, answered for the job's Python version
(``actions/setup-python``, the matrix) and runner. A provided requirement with an environment marker counts only where the
marker holds. Stdlib and first-party names are dropped; an import name maps to its distribution through a built-in alias
table (``yaml`` -> ``pyyaml``), the caller's ``aliases`` and ``-``/``_``/case normalisation, and a name the repo declares or
installs anywhere counts as known. The running interpreter's installed metadata is NOT consulted for the verdict: it made the
rule and the baseline key depend on which interpreter ran the gate (``ci-install-missing::...::gitpython`` on a developer
machine, ``ci-install-unmapped::...::git`` in CI); it only adds a hint to an unmapped finding's message. Distributions a
provided package pulls in transitively are not known, so a conftest import of one must be installed explicitly.

Three finding kinds, never a silent pass:

* ``ci-install-missing``: the job installs no distribution that provides the import;
* ``ci-install-unmapped``: the import's distribution is unknown (add it to ``aliases``);
* ``ci-install-unevaluated``: something is missing, but the job also installs through a form this check cannot
  read (``poetry install``, ``conda``, ``-r "$VAR"``, an extra built from a value of the running job, a third-party action) or
  one that leaves out what a package needs (``--no-deps``), or the job calls no pytest itself but runs ``tox``/``nox``/``make
  test``/``uvx pytest`` (whose environments it does not read); a repo acknowledges that per job with
  ``acknowledge={"ci.yml::test": "why"}``.

Usage::

    from py_ci_shared.ci_install_covers_conftest import assert_ci_install_covers_conftest

    def test_ci_jobs_install_what_conftest_imports():
        assert_ci_install_covers_conftest(REPO_ROOT)

or ``[tool.py_ci_shared.gates.ci_install_covers_conftest]`` with ``aliases``/``first_party``/``acknowledge``/``baseline_path``.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple, Optional

from ._ci_install_parts import Provided, Repo, add_project, dependency_group, extra_names, installed_map, norm, table
from ._ci_jobs import KNOWN_ACTIONS as KNOWN_ACTIONS  # the remote actions whose installs are known
from ._ci_jobs import Job, read_jobs, rows_text
from ._ci_markers import Version, ever_stdlib
from ._core import Baseline, Finding, refresh_requested
from ._core.folders import Folders
from ._core.outcome import refreshed_skip
from ._import_graph import Loader, ModuleIndex, Needed, Places, Sources
from ._import_guards import Env, ModuleImport, ModuleReader
from ._import_names import BUILTIN_ALIASES, MORE_ALIASES, distributions, table_hit
from ._pytest_config import PytestReader

__all__ = [
    "BUILTIN_ALIASES",
    "PytestRun",
    "assert_ci_install_covers_conftest",
    "collect_ci_install_gaps",
    "find_ci_install_gaps",
]

RULE_MISSING = "ci-install-missing"
RULE_UNMAPPED = "ci-install-unmapped"
RULE_UNEVALUATED = "ci-install-unevaluated"
REFRESH_FLAG = "--refresh-ci-install-covers-conftest-baseline"


# --------------------------------------------------------------------------------------------------------------------
# pytest runs


@dataclass
class PytestRun:
    """One pytest invocation in one job, with what the job has installed by then."""

    workflow: str
    job: str
    line: int
    cwd: Path
    args: list[str]
    provided: Provided
    pythons: list[Version]
    system: Optional[str] = None  # as ``sys.platform`` has it
    addopts: str = ""  # PYTEST_ADDOPTS
    paths: list[Path] = field(default_factory=list)  # PYTHONPATH

    @property
    def job_key(self) -> str:
        return f"{Path(self.workflow).name}::{self.job}"


def _pytest_runs(jobs: Iterable[Job]) -> list[PytestRun]:
    """Every pytest invocation of *jobs*, once for each combination of the matrix that makes a difference."""
    return [
        PytestRun(
            job.workflow,
            job.name,
            one.line,
            one.cwd,
            list(one.start.args),
            one.provided,
            [one.python],
            one.system,
            one.variable("PYTEST_ADDOPTS"),
            one.search_path(),
        )
        for job in jobs
        for one in job.starts
        if one.start.kind == "pytest"
    ]


class _Installed(NamedTuple):
    """The environment of a run, as far as its job tells."""

    python: Version
    system: Optional[str]
    dists: frozenset[str]
    complete: bool  # False when the job also installs in a way that this check cannot read


def _installed(run: PytestRun) -> _Installed:
    provided, python = run.provided, run.pythons[0]
    dists = frozenset(provided.available(python, run.system) | provided.locked)
    return _Installed(python, run.system, dists, not (provided.unresolved or provided.doubts))


# --------------------------------------------------------------------------------------------------------------------
# the check


@dataclass
class _Gap:
    rule: str
    run: PytestRun
    dist: str
    sites: list[tuple[str, int, str]] = field(default_factory=list)  # (file, line, import)
    versions: list[Version] = field(default_factory=list)
    systems: list[Optional[str]] = field(default_factory=list)

    def finding(self, every_system: Collection[Optional[str]]) -> Finding:
        file, line, module = self.sites[0]
        top = module.partition(".")[0]
        others = len(self.sites) - 1
        what = f"{file}:{line} imports {module!r}" + (f" (and {others} more import(s) of it)" if others > 0 else "")
        job = f"job {self.run.job!r}{rows_text(self.versions, self.systems, every_system)}"
        if self.rule == RULE_UNMAPPED:
            message = (
                f"{job} runs pytest, and {what} at collection, but no distribution is known for {top!r}{_hint(module)}: add "
                f"aliases={{{top!r}: '<distribution>'}} so its install can be checked"
            )
        elif self.rule == RULE_UNEVALUATED:
            reasons = "; ".join(dict.fromkeys([*self.run.provided.unresolved, *self.run.provided.doubts]))
            message = (
                f"{job} runs pytest, {what} at collection, and no install step this check can read provides {self.dist!r}; "
                f"it could not evaluate: {reasons}. Install it explicitly, or acknowledge={{{self.run.job_key!r}: '<why>'}}"
            )
        else:
            message = f"{job} runs pytest, but its install steps never install {self.dist!r}, and {what} when pytest starts: ModuleNotFoundError at collection"
        return Finding(self.run.workflow, self.run.line, self.rule, message, key=f"{self.rule}::{self.run.workflow}::{self.run.job}::{self.dist}")


def _hint(module: str) -> str:
    """Where an import without a known distribution probably comes from."""
    usual = table_hit(module, [MORE_ALIASES])
    if usual:
        return f" (it usually comes from {' or '.join(map(repr, usual))})"
    here = installed_map().get(module.partition(".")[0], ())
    return f" (the interpreter running this check has it from {', '.join(map(repr, here))})" if here else ""


class _Checker:
    """Compares what the pytest runs of a repository load with what their jobs install."""

    def __init__(self, repo: Repo, runs: Sequence[PytestRun], aliases: Mapping[str, Any], first_party: Iterable[str], acknowledged: Collection[str]) -> None:
        self.repo = repo
        self.gaps: dict[tuple[str, int, str, str], _Gap] = {}
        self.systems: dict[tuple[str, int, str], set[Optional[str]]] = {}  # of all the runs of one command
        self._aliases = aliases
        self._first_party = frozenset(first_party)
        self._acknowledged = acknowledged
        self._known = _declared(repo).union(*(names for run in runs for names in (run.provided.dists, run.provided.synced, run.provided.locked)))
        self._shared = Places(self._is_known, Folders())
        self._places: dict[tuple[Path, ...], tuple[ModuleIndex, Sources]] = {}
        self._loaders: dict[tuple[tuple[Path, ...], _Installed], Loader] = {}
        self._names: dict[str, tuple[list[str], bool, frozenset[str]]] = {}
        self._pytest = PytestReader(repo, self._read)

    # -- names ----------------------------------------------------------------------------------------------------------

    def _providers(self, module: str) -> tuple[list[str], bool, frozenset[str]]:
        """The distributions that a finding about *module* names, whether they are known to be right, and every one that serves the import."""
        if module not in self._names:
            named = table_hit(module, [self._aliases, BUILTIN_ALIASES])
            dists = named or [norm(module.partition(".")[0])]
            sure = bool(named) or any(name in self._known for name in dists)
            self._names[module] = dists, sure, frozenset([*dists, *distributions(module, self._aliases, self._known)])
        return self._names[module]

    def _is_known(self, top: str) -> bool:
        return not self._known.isdisjoint(self._providers(top)[2])

    def _local_names(self, folder: Path) -> frozenset[str]:
        """The names that are first-party without a file to show for it: the caller's, and that of each project around *folder*."""
        projects = [table(self.repo.pyproject(level), "project").get("name") for level in self.repo.upwards(folder)]
        return self._first_party.union(name.replace("-", "_") for name in projects if isinstance(name, str))

    # -- files ----------------------------------------------------------------------------------------------------------

    def _place(self, folder: Path, paths: Sequence[Path]) -> tuple[tuple[Path, ...], ModuleIndex, Sources]:
        """What a file in *folder* can import from the checkout: from *paths*, its own folder, every folder above it and their ``src``."""
        roots = tuple(dict.fromkeys([*paths, *(one for level in self.repo.upwards(folder) for one in (level, level / "src"))]))
        if roots not in self._places:
            index = ModuleIndex(roots, places=self._shared)
            self._places[roots] = index, Sources(index, self.repo.unreadable)
        return (roots, *self._places[roots])

    def _read(self, conftest: Path) -> Optional[ModuleReader]:
        return self._place(conftest.parent, ())[2].reader(conftest, pytest_file=True)

    def _loader(self, folder: Path, paths: Sequence[Path], installed: _Installed) -> tuple[Loader, Sources]:
        roots, index, sources = self._place(folder, paths)
        if (roots, installed) not in self._loaders:

            def provides(module: str) -> Optional[bool]:
                if not installed.dists.isdisjoint(self._providers(module)[2]):
                    return True
                return False if installed.complete else None

            self._loaders[roots, installed] = Loader(sources, index, provides, python=installed.python, system=installed.system, marker=False)
        return self._loaders[roots, installed], sources

    # -- runs -----------------------------------------------------------------------------------------------------------

    def check(self, run: PytestRun) -> None:
        self.systems.setdefault((run.workflow, run.line, run.job), set()).add(run.system)
        installed = _installed(run)

        def has(path: Path, imp: ModuleImport) -> Optional[bool]:
            return self._loader(path.parent, run.paths, installed)[0].has(path, imp)

        found = self._pytest.collection(run.cwd, run.args, run.addopts, Env(installed.python, installed.system, has))
        paths = [*run.paths, *found.paths]
        stubs: set[str] = set()
        for conftest in found.conftests:
            loader, sources = self._loader(conftest.parent, paths, installed)
            stubs |= sources.loads(conftest, pytest_file=True).stubs
            local = self._local_names(conftest.parent) | stubs
            for need in loader.steps(conftest, pytest_file=True)[0]:
                if need.module.partition(".")[0] not in local:
                    self._need(run, installed, need)
        if self.repo.inside(run.cwd):
            index, local = self._place(run.cwd, paths)[1], self._local_names(run.cwd) | stubs
            for name in found.plugins:
                top = name.partition(".")[0]
                if not (ever_stdlib(top) or top in local or index.is_first_party(top)):
                    self._need(run, installed, Needed(self.repo.root / run.workflow, run.line, name), f"pytest-{top}")

    def _need(self, run: PytestRun, installed: _Installed, need: Needed, *plugin: str) -> None:
        """Note an import that no installed distribution serves; *plugin* is the distribution that a plugin's short name stands for."""
        dists, sure, served_by = self._providers(need.module)
        if not installed.dists.isdisjoint(served_by.union(norm(name) for name in plugin)):
            return
        rule = RULE_UNEVALUATED if not installed.complete else RULE_MISSING if sure else RULE_UNMAPPED
        if rule == RULE_UNEVALUATED and run.job_key in self._acknowledged:
            return
        key = (run.workflow, run.line, run.job, dists[0])
        if key not in self.gaps or (self.gaps[key].rule == RULE_UNEVALUATED and rule != RULE_UNEVALUATED):
            self.gaps[key] = _Gap(rule, run, dists[0])  # what is surely missing on one row of the matrix is no open question any more
        gap = self.gaps[key]
        if gap.rule == rule:
            gap.versions.append(installed.python)
            gap.systems.append(installed.system)
            site = self.repo.rel(need.path), need.line, need.module
            if site not in gap.sites:
                gap.sites.append(site)

    def findings(self) -> list[Finding]:
        return [gap.finding(self.systems[place[:3]]) for place, gap in self.gaps.items()]


def _declared(repo: Repo) -> frozenset[str]:
    """Every distribution the root ``pyproject.toml`` names (dependencies, every extra, every dependency group)."""
    declared = Provided()
    add_project(repo, repo.root, extra_names(repo, repo.root), declared)
    for group in table(repo.pyproject(repo.root), "dependency-groups"):
        dependency_group(repo, repo.root / "pyproject.toml", str(group), declared)
    return frozenset(declared.dists)


def _delegated_findings(jobs: Iterable[Job], acknowledged: Collection[str]) -> list[Finding]:
    """One ``ci-install-unevaluated`` per job that runs its tests only through tox/nox/``make test``."""
    findings: list[Finding] = []
    for job in jobs:
        if job.delegated and job.key not in acknowledged and not any(one.start.kind == "pytest" for one in job.starts):
            line, command = job.delegated[0]
            message = (
                f"job {job.name!r} runs its tests through `{command}`, whose environments this check does not read, so what the "
                f"conftests import was not checked. Run pytest in the job, or acknowledge={{{job.key!r}: '<why>'}}"
            )
            key = f"{RULE_UNEVALUATED}::{job.workflow}::{job.name}::{command.split()[0]}"
            findings.append(Finding(job.workflow, line, RULE_UNEVALUATED, message, key=key))
    return findings


def collect_ci_install_gaps(
    root: Path,
    *,
    aliases: Optional[Mapping[str, Any]] = None,
    first_party: Iterable[str] = (),
    acknowledge: Optional[Mapping[str, str]] = None,
) -> tuple[list[Finding], list[Finding], int]:
    """``(findings, unreadable files, workflows read)`` for the repo at *root*.

    *aliases* maps an import name (a dotted prefix works too) to its distribution or a list of them; *first_party* names
    extra local top-level modules; *acknowledge* maps ``"<workflow file name>::<job id>"`` to the reason that job's
    unreadable install forms are accepted (it silences ``ci-install-unevaluated`` there, never ``ci-install-missing``).
    """
    repo = Repo(Path(root).resolve())
    jobs, read = read_jobs(repo)
    acknowledged = {job for job, why in (acknowledge or {}).items() if str(why).strip()}
    findings = _delegated_findings(jobs, acknowledged)
    runs = _pytest_runs(jobs)
    if runs:
        checker = _Checker(repo, runs, dict(aliases or {}), first_party, acknowledged)
        for run in runs:
            checker.check(run)
        findings += checker.findings()
    return sorted(findings, key=lambda f: (f.path, f.line, f.message)), list(dict.fromkeys(repo.problems)), read


def find_ci_install_gaps(root: Path) -> list[str]:
    """Rendered findings (unreadable workflows and conftests first) for the repo at *root*, with no aliases or
    acknowledgements."""
    findings, problems, _ = collect_ci_install_gaps(root)
    return [f.render() for f in [*problems, *findings]]


def assert_ci_install_covers_conftest(
    root: Path,
    *,
    aliases: Optional[Mapping[str, Any]] = None,
    first_party: Iterable[str] = (),
    acknowledge: Optional[Mapping[str, str]] = None,
    baseline_path: Optional[Path] = None,
    min_workflows: int = 1,
    allow_unparsed: bool = False,
    request: Any = None,
) -> None:
    """Fail when a pytest job does not install what a conftest it loads imports at collection (see the module docstring).

    Fails too on fewer than *min_workflows* readable workflow files and, unless *allow_unparsed*, on a workflow, local
    action, requirements file, pyproject or conftest that cannot be read. With *baseline_path*, findings already in the
    baseline are accepted (shrink-only; refresh with ``--refresh-ci-install-covers-conftest-baseline`` or
    ``PY_CI_SHARED_REFRESH=ci-install-covers-conftest``).
    """
    import pytest

    findings, problems, read = collect_ci_install_gaps(Path(root), aliases=aliases, first_party=first_party, acknowledge=acknowledge)
    failures: list[str] = []
    if read < min_workflows:
        failures.append(f"only {read} workflow file(s) read under {Path(root) / '.github' / 'workflows'}; expected at least {min_workflows}")
    if problems and not allow_unparsed:
        failures.append("files that could not be read, so the check cannot vouch for them:\n    " + "\n    ".join(p.render() for p in problems))
    guidance = "CI jobs that run pytest without installing what conftest.py imports at collection"
    if baseline_path is None:
        failures.extend([guidance + ":\n    " + "\n    ".join(f.render() for f in findings)] if findings else [])
    else:
        outcome = Baseline(baseline_path, gate="ci-install-covers-conftest", refresh_command=f"pytest {REFRESH_FLAG}").enforce(
            findings, refresh=refresh_requested(REFRESH_FLAG, request), guidance=guidance
        )
        if outcome.refreshed and not failures:
            refreshed_skip(outcome.message)
        if not outcome.ok or outcome.stale:
            failures.append(outcome.message)
    if failures:
        pytest.fail("\n  ".join(failures))
