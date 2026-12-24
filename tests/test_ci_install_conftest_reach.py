"""ci_install_covers_conftest: which conftests a pytest command loads, which of their imports run in that job, and what the job has by then.

The rows of a table are the jobs of one workflow. Every job installs ``.[dev]`` of the sample project (``_ci_project``) unless its row says
otherwise, so ``pywt`` (extra ``signal``) and ``zstandard`` (extra ``db``) are missing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

import pytest
from _ci_project import DEV, PACKAGE, PYPROJECT, WORKFLOW, Step, project, workflow, write

from py_ci_shared import ci_install_covers_conftest as gate

MISSING, UNMAPPED, UNEVALUATED = gate.RULE_MISSING, gate.RULE_UNMAPPED, gate.RULE_UNEVALUATED
NEEDS_IT = {"pywavelets": MISSING}


def _rules(root: Path, jobs: Mapping[str, object], **kwargs: Any) -> list[dict[str, str]]:
    """``{distribution: rule}`` for each of *jobs*."""
    findings, problems, _ = gate.collect_ci_install_gaps(root, **kwargs)
    assert not problems, problems
    found: dict[str, dict[str, str]] = {name: {} for name in jobs}
    for finding in findings:
        rule, _, job, dist = finding.key.split("::")
        found[job][dist] = rule
    return list(found.values())


def _table(root: Path, rows: Sequence[Sequence[Step]], files: Optional[Mapping[str, str]] = None, *, pyproject: str = PYPROJECT) -> list[dict[str, str]]:
    """What the gate finds in each of *rows* (lists of steps), the jobs of one workflow."""
    jobs = {f"row{number}": steps for number, steps in enumerate(rows)}
    write(root, {**PACKAGE, "pyproject.toml": pyproject, WORKFLOW: workflow(jobs), **(files or {})})
    return _rules(root, jobs)


def _wrong(names: Sequence[object], found: Sequence[dict[str, str]], wanted: Mapping[str, str]) -> list[tuple[object, dict[str, str]]]:
    assert len(names) == len(found)
    return [(name, rules) for name, rules in zip(names, found) if rules != wanted]


# --------------------------------------------------------------------------------------------------------------------
# the imports of a conftest

_RUN_AT_THE_START = {
    "module level": "import pywt\n",
    "a hook of the session": "def pytest_configure(config):\n    import pywt\n",
    "import_module": "import importlib\nimportlib.import_module('pywt')\n",
    "this system": "import sys\nif sys.platform == 'linux':\n    import pywt\n",
    "this version": "import sys\nif sys.version_info > (3, 11):\n    import pywt\n",  # 3.11.4 is greater than (3, 11)
    "raise with a hint": "try:\n    import pywt\nexcept ImportError as exc:\n    raise RuntimeError('install the extra') from exc\n",
    "sys.exit with a hint": "import sys\ntry:\n    import pywt\nexcept ImportError:\n    sys.exit('install the extra')\n",
    "not TYPE_CHECKING": "from typing import TYPE_CHECKING\nif not TYPE_CHECKING:\n    import pywt\n",
    "behind an installed package": "try:\n    import numpy\nexcept ImportError:\n    pass\nelse:\n    import pywt\n",
    "in place of a missing package": "try:\n    import zstandard\nexcept ImportError:\n    import pywt\n",
    "the marker of another gate": "import pywt  # optional-import-ok: the image has it\n",
}
_DO_NOT_RUN = {
    "another system": "import sys\nif sys.platform == 'win32':\n    import pywt\n",
    "another os": "import os\nif os.name == 'nt':\n    import pywt\n",
    "another version": "import sys\nif sys.version_info <= (3, 11):\n    import pywt\n",
    "find_spec": "from importlib.util import find_spec\nif find_spec('pywt'):\n    import pywt\n",
    "a flag": "import importlib.util\nHAS = importlib.util.find_spec('pywt') is not None\nif HAS:\n    import pywt\n",
    "a flag of another file": "from _flags import HAS_PYWT\nif HAS_PYWT:\n    import pywt\n",
    "suppress": "import contextlib\nwith contextlib.suppress(ImportError):\n    import pywt\n",
    "behind a missing package": "try:\n    import zstandard\nexcept ImportError:\n    pass\nelse:\n    import pywt\n",
    "in place of an installed package": "try:\n    import numpy\nexcept ImportError:\n    import pywt\n",
    "a stub": "import sys, types\nsys.modules['pywt'] = types.ModuleType('pywt')\nimport pywt\n",
    "a fixture": "import pytest\n\n\n@pytest.fixture\ndef waves():\n    import pywt\n    return pywt\n",
}
_FLAGS = "try:\n    import pywt\nexcept ImportError:\n    HAS_PYWT = False\nelse:\n    HAS_PYWT = True\n"


def test_an_import_of_a_conftest_counts_where_it_runs_in_that_job(tmp_path: Path) -> None:
    for folder, texts, wanted in (("a", _RUN_AT_THE_START, NEEDS_IT), ("b", _DO_NOT_RUN, {})):
        files = {f"row{number}/conftest.py": text for number, text in enumerate(texts.values())}
        flags = {f"row{number}/_flags.py": _FLAGS for number in range(len(texts))}
        found = _table(tmp_path / folder, [[DEV, f"pytest row{number}"] for number in range(len(texts))], {**files, **flags})
        assert not _wrong(list(texts), found, wanted)


def test_the_system_and_the_version_of_the_job_decide(tmp_path: Path) -> None:
    conftest = "import sys\nif sys.platform == 'win32' and sys.version_info >= (3, 12):\n    import pywt\n"
    steps = [{"uses": "actions/setup-python@v5", "with": {"python-version": "${{ matrix.python }}"}}, DEV, "pytest tests"]
    strategy = {"matrix": {"os": ["ubuntu-latest", "windows-latest"], "python": ["3.11", "3.12"]}}
    root = project(tmp_path, steps, {"tests/conftest.py": conftest}, strategy=strategy, **{"runs-on": "${{ matrix.os }}"})
    findings, _, _ = gate.collect_ci_install_gaps(root)
    assert [finding.rule for finding in findings] == [MISSING]
    assert "3.12" in findings[0].message and "3.11" not in findings[0].message and "win32" in findings[0].message


# --------------------------------------------------------------------------------------------------------------------
# the conftests of a command


def test_a_command_loads_the_conftests_that_pytest_would(tmp_path: Path) -> None:
    files = {
        "tests/conftest.py": "",
        "tests/test_a.py": "",
        "tests/live/conftest.py": "import pywt\n",
        "tests/live/test_b.py": "",
        "sub/conftest.py": "import zstandard\n",
        "picky/conftest.py": "collect_ignore = ['live']\n",
        "picky/live/conftest.py": "import pywt\n",
    }
    wanted = {
        "pytest tests": NEEDS_IT,
        "pytest tests/live/test_b.py::test_x": NEEDS_IT,
        "pytest tests --ignore=tests/live tests/live": NEEDS_IT,  # what is given is never ignored
        "pytest": {**NEEDS_IT, "zstandard": MISSING},
        "cd tests && pytest": NEEDS_IT,
        "PYTEST_ADDOPTS=--ignore=tests/live pytest tests": {},
        "pytest tests/test_a.py": {},
        "pytest tests --ignore=tests/live": {},
        "pytest tests --ignore tests/live": {},
        "pytest tests --ignore-glob='*/live'": {},
        "pytest tests -o norecursedirs=live": {},
        "pytest --cov sub tests/test_a.py": {},  # the value of an option is no path
        "pytest -k sub tests/test_a.py": {},
        "pytest picky": {},
    }
    found = dict(zip(wanted, _table(tmp_path, [[DEV, command] for command in wanted], files)))
    assert found == wanted


def test_the_configuration_of_the_project_says_where_a_bare_pytest_looks(tmp_path: Path) -> None:
    files = {"tests/conftest.py": "import helper_of_the_tests\n", "tools/helper_of_the_tests.py": "", "bench/conftest.py": "import pywt\n"}
    settings = '\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["tools"]\n'
    assert _table(tmp_path / "a", [[DEV, "pytest"], [DEV, "pytest bench"]], files, pyproject=PYPROJECT + settings) == [{}, NEEDS_IT]
    # without `pythonpath` the module comes from PYTHONPATH or from nowhere
    rows = [[DEV, "pytest tests"], [DEV, "PYTHONPATH=tools pytest tests"], [DEV, {"env": {"PYTHONPATH": "tools"}, "run": "pytest tests"}]]
    assert _table(tmp_path / "b", rows, files) == [{"helper-of-the-tests": UNMAPPED}, {}, {}]


def test_what_only_names_pytest_runs_nothing(tmp_path: Path) -> None:
    commands = ["command -v pytest", "pytest --version", "pytest --help", "echo pytest tests", "pip show pytest", "# pytest tests\ntrue", "which pytest"]
    assert not _wrong(commands, _table(tmp_path, [[DEV, command] for command in commands], {"tests/conftest.py": "import pywt\n"}), {})


@pytest.mark.parametrize(
    ("conftest", "command", "installs", "found"),
    [
        ("pytest_plugins = ['pytester']\n", "pytest tests", "", {}),  # a module of pytest itself
        ("", "pytest -p pytester tests", "", {}),
        ("", "pytest -p no:cacheprovider tests", "", {}),
        ("", "pytest -p randomly tests", "pytest-randomly", {}),  # the name that pytest-randomly is registered under
        ("", "pytest -p randomly tests", "", {"randomly": UNMAPPED}),
        ("", "pytest -p pywt tests", "", NEEDS_IT),
        ("pytest_plugins = ['own_plugin']\npytest_plugins += ['pywt']\n", "pytest tests", "", NEEDS_IT),
        ("pytest_plugins = 'own_plugin, pywt'\n", "pytest tests", "", NEEDS_IT),
        ("import git\n", "pytest tests", "GitPython", {}),
        ("import git\n", "pytest tests", "", {"git": UNMAPPED}),
    ],
)
def test_plugins_are_loaded_like_conftests(tmp_path: Path, conftest: str, command: str, installs: str, found: dict[str, str]) -> None:
    files = {"tests/conftest.py": conftest, "tests/own_plugin.py": ""}
    assert _table(tmp_path, [[f"{DEV} {installs}", command]], files) == [found]


# --------------------------------------------------------------------------------------------------------------------
# what the job has installed


def test_an_install_counts_for_the_systems_versions_and_folders_it_is_made_for(tmp_path: Path) -> None:
    files = {
        "tests/conftest.py": "import pywt\n",
        "requirements.txt": "numpy\n",
        "waves.txt": "pywavelets\n",
        "sub/requirements.txt": "pywavelets\n",
        "sub/setup.sh": "pip install pywavelets\n",
    }
    wanted = {
        "pip install 'pywavelets; sys_platform == \"linux\"'": {},
        "pip install 'pywavelets; sys_platform == \"win32\"'": NEEDS_IT,
        "pip install 'pywavelets; python_version < \"3.11\"'": NEEDS_IT,
        "pip install -r waves.txt": {},
        "pip install --requirement waves.txt": {},
        "uv pip install --requirements waves.txt": {},
        "pip install -qr waves.txt": {},
        "pip install -r requirements.txt": NEEDS_IT,
        "(cd sub && pip install -r requirements.txt)": {},
        "(cd sub && pip list); pip install -r requirements.txt": NEEDS_IT,  # the subshell takes its `cd` with it
        "cd sub && pip install -r requirements.txt && cd ..": {},
        "waves() { pip install pywavelets; }": NEEDS_IT,  # a function that nobody calls
        "waves() { pip install pywavelets; }\nwaves": {},
        "bash sub/setup.sh": {},
        "# that's what the tests need\npip install pywavelets": {},
        "pip install ${{ github.ref == 'x' && 'numpy' || 'pywavelets' }}": {"pywavelets": UNEVALUATED},
        "pip install pywavelets\npip uninstall -y pywavelets": NEEDS_IT,
    }
    found = dict(zip(wanted, _table(tmp_path, [[f"{DEV}\n{script}", "pytest tests"] for script in wanted], files)))
    assert found == wanted


def test_an_install_without_dependencies_is_a_doubt_that_the_job_can_acknowledge(tmp_path: Path) -> None:
    root = project(tmp_path, ['pip install --no-deps -e ".[signal]"', "pytest tests"], {"tests/conftest.py": "import pywt\n"})
    assert _rules(root, {"nightly": None}) == [{"pywavelets": UNEVALUATED}]
    assert _rules(root, {"nightly": None}, acknowledge={"nightly.yml::nightly": "the lock file lists them"}) == [{}]


@pytest.mark.parametrize("installs", [[DEV, "poetry install"], ["poetry install", DEV]])
def test_what_is_surely_missing_on_one_row_of_a_matrix_is_no_open_question(tmp_path: Path, installs: list[str]) -> None:
    steps = ["${{ matrix.install }}", "pytest tests"]
    root = project(tmp_path, steps, {"tests/conftest.py": "import pywt\n"}, strategy={"matrix": {"install": installs}})
    assert _rules(root, {"nightly": None}) == [NEEDS_IT]


def test_a_value_of_the_matrix_is_written_as_github_writes_it(tmp_path: Path) -> None:
    files = {"tests/conftest.py": "import pywt\nimport zstandard\n", "needs-true.txt": "pywavelets\n", "needs-false.txt": "numpy\n"}
    steps = [DEV, "pip install -r needs-${{ matrix.full }}.txt", {"if": "matrix.full", "run": "pip install zstandard"}, "pytest tests"]
    for full, wanted in ((True, {}), (False, {**NEEDS_IT, "zstandard": MISSING})):
        root = project(tmp_path / str(full), steps, files, strategy={"matrix": {"full": [full]}})
        assert _rules(root, {"nightly": None}) == [wanted]


# --------------------------------------------------------------------------------------------------------------------
# tests that run somewhere else


@pytest.mark.parametrize("command", ["uvx nox", "uvx pytest tests", "pipx run tox", "uv tool run pytest tests", "uv run tox -e py", "make -j2 test"])
def test_tests_in_an_environment_of_their_own_are_not_passed_over(tmp_path: Path, command: str) -> None:
    (found,) = _table(tmp_path, [[DEV, command]], {"tests/conftest.py": "import pywt\n"})
    assert list(found.values()) == [UNEVALUATED]


def test_a_run_inside_a_composite_action_is_reported_at_the_step_that_uses_it(tmp_path: Path) -> None:
    action = "name: t\nruns:\n  using: composite\n  steps:\n    - run: echo\n      shell: bash\n    - run: pytest tests\n      shell: bash\n"
    root = project(tmp_path, [DEV, {"uses": "./.github/actions/tests"}], {"tests/conftest.py": "import pywt\n", ".github/actions/tests/action.yml": action})
    ((finding,), _, _) = gate.collect_ci_install_gaps(root)
    lines = (root / WORKFLOW).read_text(encoding="utf-8").splitlines()
    assert finding.path == WORKFLOW and "./.github/actions/tests" in lines[finding.line - 1]


@pytest.mark.parametrize("condition", ["false", "${{ false }}"])
def test_a_step_that_never_runs_neither_installs_nor_tests(tmp_path: Path, condition: str) -> None:
    files = {"tests/conftest.py": "import pywt\n"}
    never = {"if": condition, "run": "pip install pywavelets"}
    assert _table(tmp_path / "a", [[DEV, never, "pytest tests"], [DEV, {"if": condition, "run": "pytest tests"}]], files) == [NEEDS_IT, {}]
