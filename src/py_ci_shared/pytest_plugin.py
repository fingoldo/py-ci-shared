"""pytest plugin (``pytest11`` entry point ``py_ci_shared``): the gates of ``[tool.py_ci_shared]`` as test items.

Installed with the package and inert until the repo's ``pyproject.toml`` has a ``[tool.py_ci_shared]`` table (see
:mod:`py_ci_shared._core.config`). Then a full run (``pytest`` with no path arguments, or ``--py-ci-gates=on``) gets one
item per enabled gate, ``pyproject.toml::<gate>``, that calls the gate's entry function from the repo root.

Options:

- ``--py-ci-refresh[=<gate>[,<gate>]|all]``: rewrite baselines instead of comparing. Sets ``PY_CI_SHARED_REFRESH``
  for the whole session, so xdist workers, subprocesses and a consumer's own hand-written gate tests all see it.
- ``--py-ci-refresh-grow``: let that refresh ADD baseline entries and raise counts (it only drops stale ones otherwise).
  Sets ``PY_CI_SHARED_REFRESH_ALLOW_GROW=1`` for the session the same way.
- ``--py-ci-gates=auto|on|off``: whether to add the gate items (``auto``: only when pytest was given no paths).

``resource_leak_guard = true`` in the table also loads :mod:`py_ci_shared.resource_leak_guard`, the opt-in plugin that
fails a test leaking a process, thread, socket, env var or ``logging.disable`` (the same as ``-p py_ci_shared.resource_leak_guard``).
``stub_signature_guard = true`` likewise loads :mod:`py_ci_shared.stub_signature_guard`: ``monkeypatch.setattr`` then refuses a
stub that cannot accept every parameter of the callable it replaces.
``secret_safe_test_output = true`` loads :mod:`py_ci_shared.secret_safe_test_output` (credentials redacted from every
report, ``os.environ`` restored after collection) and ``offline_suite_without_credentials = true`` loads
:mod:`py_ci_shared.offline_suite_without_credentials` (credential variables and ``.env`` loading blanked per test).

Which table: the one in pytest's rootdir ``pyproject.toml``. When the nearest ``pyproject.toml`` above the directory
pytest was started from (the file ``py-ci-shared run`` reads) is a different file with its own table, the run stops
with a usage error naming both, so the plugin and the CLI never run different gate sets in silence. ``--py-ci-gates=on``
with no table found is a usage error too.

The gates that a repository writes itself keep the rules of this package without being asked: see :mod:`py_ci_shared._own_gates`. That needs no table.

Every gate is timed. Past its ``budget_s`` (registry default, or ``budget_s`` in its table) the item warns, or fails
when the table sets ``budget = "fail"``.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional, cast

import pytest  # optional-import-ok: a pytest plugin or test helper, loaded only under pytest; the distribution lives in the dev extra

from ._core.config import PLUGIN_KEYS, ConfigError, GateRun, RepoConfig, find_repo_root, load_config
from ._core.lockstep import rules_hold
from ._core.refresh import ENV_VAR, GENERIC_OPTION, GROW_ENV_VAR, GROW_OPTION, register_refresh_options
from ._core.runner import ERROR, FAILED, REFRESHED_STATUS, SKIPPED, budget_verdict, run_gate
from ._own_gates import OWN_LIMITS, OwnGates
from ._pytest_workers import plan_workers
from .randomly_seed_guard import bound_randomly_reseeders

__all__ = ["GateFile", "GateFindingsError", "GateItem", "LEAK_GUARD_PLUGIN", "pytest_addoption", "pytest_collection_modifyitems", "pytest_configure"]

logger = logging.getLogger(__name__)

_CONFIG_KEY = pytest.StashKey[Optional[RepoConfig]]()
_OWN_GATES_KEY = pytest.StashKey[OwnGates]()
LEAK_GUARD_PLUGIN = "py_ci_shared.resource_leak_guard"


def pytest_addoption(parser: Any) -> None:
    """Declare the ``--py-ci-gates`` option and the gate refresh options in the ``py-ci-shared`` option group."""
    group = parser.getgroup("py-ci-shared")
    register_refresh_options(group)
    group.addoption(
        "--py-ci-gates",
        choices=("auto", "on", "off"),
        default="auto",
        help="add one test item per gate enabled in [tool.py_ci_shared] (auto: only when pytest is given no paths)",
    )


def _refresh_tokens(config: Any) -> list[str]:
    try:
        values = config.getoption(GENERIC_OPTION) or []
    except ValueError as exc:
        logger.debug("refresh option not registered: %s", type(exc).__name__)
        return []
    return [token for value in values for token in str(value).split(",") if token.strip()]


def _export_grow(config: Any) -> None:
    try:
        wanted = bool(config.getoption(GROW_OPTION))
    except ValueError as exc:
        logger.debug("grow option not registered: %s", type(exc).__name__)
        return
    if not wanted:
        return
    before = os.environ.get(GROW_ENV_VAR)
    os.environ[GROW_ENV_VAR] = "1"  # env-write-ok: deliberate export of the run state to xdist workers and subprocesses, read back by the plugin itself

    def _restore() -> None:
        if before is None:
            os.environ.pop(GROW_ENV_VAR, None)
        else:
            os.environ[GROW_ENV_VAR] = before

    config.add_cleanup(_restore)


def pytest_configure(config: Any) -> None:
    """Register the marker, export the refresh tokens, locate ``[tool.py_ci_shared]`` and load the sibling plugins its config enables."""
    config.addinivalue_line("markers", "py_ci_shared: a gate item generated from [tool.py_ci_shared]")
    for name, what in OWN_LIMITS.items():
        config.addinivalue_line("markers", f"{name}: {what} (py_ci_shared.meta_memory_budget)")
    own = config.stash[_OWN_GATES_KEY] = OwnGates(Path(str(config.rootpath)))
    config.add_cleanup(own.close)
    rules_hold()
    bound_randomly_reseeders(config)  # pytest-randomly hands thinc an out-of-range seed; see randomly_seed_guard
    _export_grow(config)
    tokens = _refresh_tokens(config)
    if tokens:
        before = os.environ.get(ENV_VAR)
        existing = [t for t in (before or "").split(",") if t]
        os.environ[ENV_VAR] = ",".join(
            dict.fromkeys(existing + tokens)
        )  # env-write-ok: deliberate export of the run state to xdist workers and subprocesses, read back by the plugin itself

        def _restore() -> None:
            if before is None:
                os.environ.pop(ENV_VAR, None)
            else:
                os.environ[ENV_VAR] = before

        config.add_cleanup(_restore)
    try:
        repo_config = _locate_config(config)
    except ConfigError as exc:
        raise pytest.UsageError(f"py-ci-shared: {exc}") from exc
    if repo_config is None and _gates_mode(config) == "on":
        raise pytest.UsageError(
            f"py-ci-shared: --py-ci-gates=on, but neither pytest's rootdir {config.rootpath} nor the nearest pyproject.toml "
            f"above {config.invocation_params.dir} has a [tool.py_ci_shared] table"
        )
    config.stash[_CONFIG_KEY] = repo_config
    for key in PLUGIN_KEYS:
        if repo_config is not None and getattr(repo_config, key):
            # Registered late, its historic pytest_addoption and pytest_configure are replayed; unknown ini keys are only
            # validated after collection. import_plugin is a no-op when -p already loaded it and honours -p no:<name>.
            config.pluginmanager.import_plugin(f"py_ci_shared.{key}")


def _gates_mode(config: Any) -> str:
    try:
        return str(config.getoption("--py-ci-gates"))
    except ValueError as exc:
        logger.debug("gates option not registered, using auto: %s", type(exc).__name__)
        return "auto"


def _locate_config(config: Any) -> Optional[RepoConfig]:
    """The ``[tool.py_ci_shared]`` table this run uses: the one in pytest's rootdir.

    ``py-ci-shared run`` (no ``--repo``) reads the nearest ``pyproject.toml`` at or above the current directory instead.
    The two differ when the rootdir is an ancestor whose pytest config made it the rootdir (a monorepo, a ``pytest.ini``
    one level up): the gates then dropped out of the pytest run with no word (audit 2026-10-03 K-2). So when the
    nearest ``pyproject.toml`` above the invocation directory is NOT the rootdir's and has its own table, this is a
    usage error naming both files, never a silent choice; ``--rootdir`` (or moving the table) settles it."""
    rootdir = Path(str(config.rootpath))
    repo_config = load_config(rootdir)
    try:
        nearest: Optional[Path] = find_repo_root(Path(str(config.invocation_params.dir)))
    except ConfigError:
        nearest = None
    if nearest is None or nearest.resolve() == rootdir.resolve():
        return repo_config
    near_config = load_config(nearest)
    if near_config is None:
        return repo_config
    rootdir_has = "has a different one" if repo_config is not None else "has none"
    raise ConfigError(
        f"{nearest / 'pyproject.toml'} has a [tool.py_ci_shared] table, but pytest's rootdir is {rootdir}, whose "
        f"pyproject.toml {rootdir_has}. `py-ci-shared run` from here reads {nearest}; run pytest with "
        f"--rootdir={nearest} (or move the table to the rootdir's pyproject.toml) so both run the same gates"
    )


def _wanted(config: Any, repo_config: Optional[RepoConfig]) -> bool:
    if repo_config is None or not repo_config.gates:
        return False
    mode = _gates_mode(config)
    if mode != "auto":
        return bool(mode == "on")
    source = getattr(config, "args_source", None)
    if source is not None:  # pytest >= 7.2 says whether the positional arguments came from the command line
        return bool(source != pytest.Config.ArgsSource.ARGS)
    return [str(a) for a in config.args] == [str(config.invocation_params.dir)] or list(config.args) == list(config.getini("testpaths"))


class GateFile(pytest.File):
    """The repo's ``pyproject.toml`` as the parent of the gate items."""

    def collect(self) -> list[Any]:
        repo_config = self.config.stash[_CONFIG_KEY]
        assert repo_config is not None  # only built when a table exists
        return [GateItem.from_parent(self, name=run.name, run=run, repo_config=repo_config) for run in repo_config.gates]


class GateFindingsError(Exception):
    """A gate reported findings; its message is the gate's own text."""


class GateItem(pytest.Item):
    """One enabled gate."""

    def __init__(self, *, run: GateRun, repo_config: RepoConfig, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.run = run
        self.repo_config = repo_config
        self.add_marker(pytest.mark.py_ci_shared)

    def runtest(self) -> None:
        refresh = _gate_refresh(self.config, self.run)
        result = run_gate(self.repo_config, self.run, refresh=refresh)
        over = budget_verdict(result, self.repo_config.budget)
        if result.status in (SKIPPED, REFRESHED_STATUS):
            pytest.skip(result.message)
        if result.status in (FAILED, ERROR):
            prefix = "configuration error: " if result.status == ERROR else ""
            raise GateFindingsError(prefix + result.message + (f"\n{over}" if over else ""))
        if over:
            if self.repo_config.budget == "fail":
                raise GateFindingsError(over)
            self.warn(pytest.PytestWarning(over))

    def repr_failure(self, excinfo: Any, style: Any = None) -> Any:
        if isinstance(excinfo.value, GateFindingsError):
            return f"{self.run.name}: {excinfo.value}"
        return super().repr_failure(excinfo)

    def reportinfo(self) -> tuple[Any, Optional[int], str]:
        return self.path, 0, f"py-ci-shared gate {self.run.name} ({self.run.module})"


def _gate_refresh(config: Any, run: GateRun) -> bool:
    tokens = set(_refresh_tokens(config)) | {t for t in os.environ.get(ENV_VAR, "").split(",") if t}
    return bool(tokens & {"all", run.name, run.module, run.name.replace("_", "-"), run.module.replace("_", "-")})


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config: Any) -> None:
    """Give a run with no ``-n`` a worker count from free RAM (``_pytest_workers``), and export the decision for nested runs.

    xdist builds its worker list in its own ``pytest_cmdline_main`` from ``numprocesses`` alone, and it may run before this hook,
    so this sets ``dist`` and ``tx`` as well. Workers (``workerinput``) and runs with an explicit ``-n`` are left alone.
    """
    if hasattr(config, "workerinput") or getattr(config.option, "numprocesses", None) is not None:
        return
    try:
        import psutil  # optional-import-ok: a RAM reading; without it the run stays serial
        import importlib.util

        if importlib.util.find_spec("xdist") is None:
            return
        from .host_load import cpu_busy_cores, read_commit

        cores = psutil.cpu_count(logical=False) or max((os.cpu_count() or 2) // 2, 1)
        # The commit limit is what runs out on Windows, so it is read live; psutil's RAM figure is only the fallback.
        commit = read_commit()
        if commit is not None:
            free, total = commit.headroom_bytes, commit.limit_bytes
        else:
            memory = psutil.virtual_memory()
            free, total = memory.available, memory.total
        # pytest-cov (6.x) picks its serial or xdist controller in pytest_load_initial_conftests, before this hook can turn xdist on; workers
        # started after that crash the run (INTERNALERROR: 'Central' object has no attribute 'configure_node'). A measured run stays serial
        # unless the caller passed -n itself.
        workers = 0 if getattr(config.option, "cov_source", None) else plan_workers(free, total, cores, os.environ, busy_cores=cpu_busy_cores(cores))
    except ImportError:
        workers = 0
    # Nested pytest runs (a gate that spawns pytest) inherit the decision and stay serial. The value is restored when the run
    # ends, so an in-process pytest run (a pytester test) does not leak it into the tests that follow.
    previous = os.environ.get("PY_CI_SHARED_WORKERS")
    os.environ["PY_CI_SHARED_WORKERS"] = str(workers)

    def _restore() -> None:
        if previous is None:
            os.environ.pop("PY_CI_SHARED_WORKERS", None)
        else:
            os.environ["PY_CI_SHARED_WORKERS"] = previous

    config.add_cleanup(_restore)
    if workers:
        config.option.numprocesses = workers
        config.option.dist = "load"
        config.option.tx = ["popen"] * workers


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(session: Any, config: Any, items: list[Any]) -> None:
    """Add one test item per gate enabled in ``[tool.py_ci_shared]`` when the plugin is switched on for this run."""
    rules = config.stash[_OWN_GATES_KEY].item(session, items)
    if rules is not None:
        items.append(rules)
    repo_config = config.stash.get(_CONFIG_KEY, None)
    if not _wanted(config, repo_config):
        return
    assert repo_config is not None
    parent = GateFile.from_parent(session, path=repo_config.repo_root / "pyproject.toml")
    items.extend(parent.collect())


def _verdict(budget: Any) -> Optional[str]:
    """What a budget that is around a test says at its end."""
    try:
        next(budget)
    except StopIteration as ended:
        return cast("Optional[str]", ended.value)
    return None


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: Any) -> Any:
    """Hold a test of one of the repository's own gates to the budgets that its ``conftest.py`` does not set."""
    own = item.config.stash[_OWN_GATES_KEY]
    running = list(own.budgets(item)) if own.holds(item) else []
    for budget in running:
        next(budget)
    outcome = yield
    messages = [message for message in map(_verdict, reversed(running)) if message]
    if messages and outcome.excinfo is None:
        outcome.force_exception(pytest.fail.Exception("\n".join(messages), pytrace=False))
