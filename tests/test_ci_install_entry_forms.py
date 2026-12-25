"""ci_install_covers_entry_imports over the spellings of a workflow: what starts an entry, what gives it the package, which import needs it.

The sample project (``_ci_project``) starts ``mypkg.nightly``, which imports ``pywt``; only the extra ``signal`` installs it. The rows of a table are
the jobs of one workflow, so a table is one scan, and a failure lists every row that was read wrongly.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

import pytest
from _ci_project import DEV, NIGHTLY, PACKAGE, PYPROJECT, WORKFLOW, Step, project, workflow, write

from py_ci_shared._core import UnparsedFilesError
from py_ci_shared.ci_install_covers_entry_imports import (
    assert_ci_install_covers_entry_imports,
    assert_entry_imports_without_extras,
    find_ci_install_covers_entry_imports,
    scan_ci_entries,
)

LOCK = """version = 1

[[package]]
name = "mypkg"
version = "0.1.0"
source = { editable = "." }

[[package]]
name = "pywavelets"
version = "1.5"
"""
TEST_FILE = "import pywt\n\n\ndef test_a():\n    pass\n"


def _missing(
    root: Path, rows: Sequence[Sequence[Step]], files: Optional[Mapping[str, str]] = None, *, pyproject: str = PYPROJECT, **more: Any
) -> list[list[str]]:
    """The distributions that the gate finds missing in each of *rows* (lists of steps), which become the jobs of one workflow."""
    jobs = {f"row{number}": steps for number, steps in enumerate(rows)}
    write(root, {**PACKAGE, "pyproject.toml": pyproject, WORKFLOW: workflow(jobs, **more), **(files or {})})
    scan = scan_ci_entries(root)
    assert not scan.unreadable, scan.unreadable
    found: dict[str, list[str]] = {name: [] for name in jobs}
    for finding in scan.findings:
        _, _, job, dist = finding.key.split("::")
        found[job].append(dist)
    return list(found.values())


def _wrong(names: Sequence[object], found: Sequence[list[str]], wanted: Optional[list[str]] = None) -> list[tuple[object, list[str]]]:
    """The rows for which something else than *wanted* was found: by default the distribution that only the extra installs."""
    assert len(names) == len(found)
    return [(name, dists) for name, dists in zip(names, found) if dists != (["pywavelets"] if wanted is None else wanted)]


def _variants(root: Path, rows: Sequence[Mapping[str, str]], start: str = "nightly") -> list[list[str]]:
    """What is missing when ``mypkg.<start>`` starts, for each of *rows*: files laid over the package, which gets a name of its own per row."""
    files = {}
    for number, changed in enumerate(rows):
        for rel, text in {**PACKAGE, **{f"mypkg/{name}": text for name, text in changed.items()}}.items():
            files[rel.replace("mypkg", f"pkg{number}")] = text.replace("mypkg", f"pkg{number}")
    return _missing(root, [[DEV, f"python -m pkg{number}.{start}"] for number in range(len(rows))], files)


# --------------------------------------------------------------------------------------------------------------------
# what starts the entry

_STARTS = [
    "python -m mypkg.nightly",
    "python3 -m mypkg.nightly",
    "python3.12 -m mypkg.nightly",
    "py -3.11 -m mypkg.nightly",
    "./.venv/bin/python -m mypkg.nightly",
    ".venv\\Scripts\\python.exe -m mypkg.nightly",
    "python -u -m mypkg.nightly",
    "python -X utf8 -m mypkg.nightly",
    "python -W error -m mypkg.nightly",
    "python -I -m mypkg.nightly",
    "python -um mypkg.nightly",
    "python -Im mypkg.nightly",
    "python scripts/run.py",
    "./scripts/run.py",
    "python ./scripts/run.py",
    'python "scripts/run.py" --x 1',
    "cd scripts && ./run.py",
    "(cd scripts && python run.py)",
    "pushd scripts && python run.py",
    "coverage run -m mypkg.nightly",
    "coverage run --source mypkg scripts/run.py",
    "coverage run -p --branch -m mypkg.nightly",
    "python -m coverage run -m mypkg.nightly",
    "python -m coverage run scripts/run.py",
    "python -m cProfile -o out.prof -m mypkg.nightly",
    "python -m cProfile scripts/run.py",
    "python -m trace --count scripts/run.py",
    "timeout 600 python -m mypkg.nightly",
    "timeout -k 10 600 python -m mypkg.nightly",
    "timeout --signal=KILL 600 python -m mypkg.nightly",
    "timeout -s KILL 600 python -m mypkg.nightly",
    "time python -m mypkg.nightly",
    "nice -n 10 python -m mypkg.nightly",
    "nohup python -m mypkg.nightly &",
    "sudo -E python -m mypkg.nightly",
    "sudo -u runner python -m mypkg.nightly",
    "env A=1 python -m mypkg.nightly",
    "xvfb-run -a python -m mypkg.nightly",
    "xvfb-run -s '-screen 0 1x1x24' python -m mypkg.nightly",
    "ionice -c 3 python -m mypkg.nightly",
    "python -m mypkg.nightly | tee log.txt",
    "python -m mypkg.nightly > log.txt 2>&1",
    "python -m mypkg.nightly || true",
    "if ! python -m mypkg.nightly; then exit 1; fi",
    "for i in 1 2; do python -m mypkg.nightly; done",
    "X=$(python -m mypkg.nightly)",
    'X="$(python -m mypkg.nightly)"',
    'echo "x=$(python -m mypkg.nightly)" >> "$GITHUB_OUTPUT"',
    'echo "x=$(python scripts/run.py)" >> "$GITHUB_OUTPUT"',
    'bash -c "python -m mypkg.nightly"',
    "bash -lc 'python -m mypkg.nightly'",
    "bash scripts/run.sh",
    "./scripts/run.sh",
    "source scripts/run.sh",
    "mypkg-nightly",
    'python -c "import mypkg.nightly"',
    "python - <<'EOF'\nimport mypkg.nightly\nEOF",
    "PYTHONPATH=tools python -m extra_nightly",
    "# the nightly's own step\npython -m mypkg.nightly",
]
_SCRIPTS = {
    "scripts/run.py": "#!/usr/bin/env python\nimport mypkg.features\n",
    "scripts/run.sh": "set -e\npython -m mypkg.nightly\n",
    "tools/extra_nightly.py": "import pywt\n",
}


def test_every_way_to_start_the_entry_is_judged(tmp_path: Path) -> None:
    pyproject = PYPROJECT + '\n[project.scripts]\nmypkg-nightly = "mypkg.nightly:main"\n'
    assert not _wrong(_STARTS, _missing(tmp_path, [[DEV, command] for command in _STARTS], _SCRIPTS, pyproject=pyproject))


_JOBS: list[tuple[str, list[Step], dict[str, Any]]] = [
    ("working-directory of the step", [DEV, {"working-directory": "scripts", "run": "python run.py"}], {}),
    ("defaults of the job", ['pip install -e "..[dev]"', "python run.py"], {"defaults": {"run": {"working-directory": "scripts"}}}),
    ("defaults of the workflow", ['pip install -e "..[dev]"', "python run.py"], {"top": {"defaults": {"run": {"working-directory": "scripts"}}}}),
    ("the interpreter in a variable", [DEV, "$PY -m mypkg.nightly"], {"env": {"PY": "python"}}),
    ("one module of a matrix", [DEV, "python -m ${{ matrix.module }}"], {"strategy": {"matrix": {"module": ["mypkg.nightly"]}}}),
    ("two modules of a matrix", [DEV, "python -m ${{ matrix.module }}"], {"strategy": {"matrix": {"module": ["mypkg.nightly", "mypkg.features"]}}}),
    ("a step in Python", [DEV, {"shell": "python", "run": "import mypkg.nightly\nmypkg.nightly.main()"}], {}),
    ("a composite action", [DEV, {"uses": "./.github/actions/night"}], {}),
    ("another job installed the extra", [DEV, NIGHTLY], {"needs": ["build"]}),
    ("the step that installs it never runs", [DEV, {"if": "false", "run": 'pip install -e ".[signal]"'}, NIGHTLY], {}),
    ("one row of a matrix lacks it", ['pip install -e ".[${{ matrix.extra }}]"', NIGHTLY], {"strategy": {"matrix": {"extra": ["dev", "signal"]}}}),
    ("the only row of a matrix lacks it", ['pip install -e ".[${{ matrix.extra }}]"', NIGHTLY], {"strategy": {"matrix": {"extra": ["dev"]}}}),
]


@pytest.mark.parametrize(("steps", "job"), [case[1:] for case in _JOBS], ids=[case[0] for case in _JOBS])
def test_what_a_workflow_says_around_the_command_counts(tmp_path: Path, steps: list[Step], job: dict[str, Any]) -> None:
    action = "name: n\nruns:\n  using: composite\n  steps:\n    - run: python -m mypkg.nightly\n      shell: bash\n"
    root = project(tmp_path, steps, {**_SCRIPTS, ".github/actions/night/action.yml": action}, **job)
    (finding,) = find_ci_install_covers_entry_imports(root)
    assert finding.key == f"ci-install-missing-entry-import::{WORKFLOW}::nightly::pywavelets"


def test_a_folded_script_and_a_workflow_called_yaml_are_read(tmp_path: Path) -> None:
    folded = workflow({"nightly": [DEV, "PLACE"]}).replace("- run: PLACE", "- run: >-\n        python\n        -m mypkg.nightly\n        --dry-run")
    root = project(tmp_path, [DEV, "echo nothing"], {".github/workflows/second.yaml": folded})
    (finding,) = find_ci_install_covers_entry_imports(root)
    assert finding.path == ".github/workflows/second.yaml" and "`python -m mypkg.nightly --dry-run`" in finding.message


# --------------------------------------------------------------------------------------------------------------------
# pytest and uv


def test_a_pytest_command_loads_the_test_files_that_pytest_would(tmp_path: Path) -> None:
    commands = [
        "pytest tests",
        "pytest tests/test_a.py",
        "pytest tests/test_a.py::test_a",
        "python -m pytest tests",
        "pytest -q -n 2 tests",
        "pytest -k 'not slow' tests",
        "pytest tests -m 'not slow'",
        "pytest",
        "python -m pytest -q",
        "pytest -x -q --cov=mypkg",
        "pytest .",
        "pytest -c other.ini tests",
        "pytest --rootdir=. tests/test_*.py",
        "coverage run -m pytest tests",
        "python -m coverage run -m pytest tests",
    ]
    files = {"tests/test_a.py": TEST_FILE, "tests/unit/test_b.py": "def test_b():\n    pass\n", "other.ini": "[pytest]\n"}
    pyproject = PYPROJECT + '\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
    assert not _wrong(commands, _missing(tmp_path, [[DEV, command] for command in commands], files, pyproject=pyproject))


def test_testpaths_and_a_named_file_say_what_a_run_does_not_load(tmp_path: Path) -> None:
    files = {"tests/test_b.py": "def test_b():\n    pass\n", "slow/test_a.py": TEST_FILE}
    pyproject = PYPROJECT + '\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
    commands = ["pytest", "pytest tests", "pytest slow/test_a.py", "pytest . --ignore=slow", "pytest ."]
    assert _missing(tmp_path, [[DEV, command] for command in commands], files, pyproject=pyproject) == [[], [], ["pywavelets"], [], ["pywavelets"]]


@pytest.mark.parametrize("test_file", ["tests/unit/test_x.py", "tests/test_x.py"])
def test_a_helper_that_pytest_puts_on_the_path_is_followed(tmp_path: Path, test_file: str) -> None:
    root = project(tmp_path, [DEV, "pytest tests"], {"tests/conftest.py": "", "tests/_helper.py": "import pywt\n", test_file: "import _helper\n"})
    (finding,) = find_ci_install_covers_entry_imports(root)
    assert "tests/_helper.py:1" in finding.message


_UV_WITHOUT_THE_EXTRA = [
    ["uv run python -m mypkg.nightly"],
    ["uv run --frozen python -m mypkg.nightly"],
    ["uv run --locked python -m mypkg.nightly"],
    ["uv run --isolated python -m mypkg.nightly"],
    ["uv run -m mypkg.nightly"],
    ["uv run --module mypkg.nightly"],
    ["uv run scripts/run.py"],
    ["uv run -- python -m mypkg.nightly"],
    ["uv run --with rich python -m mypkg.nightly"],
    ["uv run --python 3.12 python -m mypkg.nightly"],
    ["uv run --extra=dev python -m mypkg.nightly"],
    ["uv run --no-dev python -m mypkg.nightly"],
    ["uv --project . run python -m mypkg.nightly"],
    ["uv --quiet run python -m mypkg.nightly"],
    ["uv run --frozen pytest tests/test_a.py"],
    ["uv run pytest tests/test_a.py"],
    ["uv run --frozen --extra dev python -m mypkg.nightly"],
    ["uv sync --frozen", "uv run --frozen python -m mypkg.nightly"],
    ["uv sync --frozen", ".venv/bin/python -m mypkg.nightly"],
    ["uv venv", "uv pip install -e .", NIGHTLY],
    # a plain `uv sync` takes away what an earlier one installed for an extra
    ["uv sync --extra signal", "uv sync", "uv run --no-sync python -m mypkg.nightly"],
    # an isolated run starts from an empty environment
    ["uv sync --extra signal", "uv run --isolated python -m mypkg.nightly"],
]
_UV_WITH_THE_EXTRA = [
    ["uv run --extra signal python -m mypkg.nightly"],
    ["uv run --all-extras python -m mypkg.nightly"],
    ["uv run --group sci python -m mypkg.nightly"],
    ["uv run --all-groups python -m mypkg.nightly"],
    ["uv run --with pywavelets python -m mypkg.nightly"],
    ["uv run --with-requirements waves.txt python -m mypkg.nightly"],
    ["uv run --with-editable '.[signal]' python -m mypkg.nightly"],
    ["uv sync --frozen", "uv run --frozen --extra signal python -m mypkg.nightly"],
    ["uv sync", "uv run --isolated --extra signal python -m mypkg.nightly"],
    # what a run syncs stays in the environment
    ["uv sync", "uv run --extra signal pytest", "uv run --no-sync python -m mypkg.nightly"],
    ["uv sync", "uv run --extra signal python -c ''", ".venv/bin/python -m mypkg.nightly"],
    ["uv sync --extra signal", "uv sync --inexact", "uv run --no-sync python -m mypkg.nightly"],
]
#: The sample project with an extra whose name can be written in two ways, and a dependency group that holds the package.
_MORE_NAMES = PYPROJECT.replace("signal = [", 'signal-tools = ["pywavelets"]\nsignal = [') + 'sci = ["pywavelets"]\n'


def test_a_uv_command_installs_what_uv_would(tmp_path: Path) -> None:
    files = {**_SCRIPTS, "uv.lock": LOCK, "tests/test_a.py": TEST_FILE, "waves.txt": "pywavelets\n"}
    assert not _wrong(_UV_WITHOUT_THE_EXTRA, _missing(tmp_path / "a", _UV_WITHOUT_THE_EXTRA, files, pyproject=_MORE_NAMES))
    assert not _wrong(_UV_WITH_THE_EXTRA, _missing(tmp_path / "b", _UV_WITH_THE_EXTRA, files, pyproject=_MORE_NAMES), [])


# --------------------------------------------------------------------------------------------------------------------
# what gives it the package

_DO_NOT_GIVE_IT = [
    "pip install .",
    "pip install -e .",
    "pip install --editable .",
    'pip install --editable=".[dev]"',
    "pip3 install -e .",
    "pip3.11 install -e .",
    "python3 -m pip install -e .",
    "py -m pip install -e .",
    "./.venv/bin/pip install -e .",
    "python -m pip install --upgrade pip && pip install -e .",
    "pip install -q -e .",
    "pip install -U .",
    "pip install --no-cache-dir --prefer-binary -e .",
    "pip install --extra-index-url https://x.invalid/simple -e .",
    "pip install -e . --config-settings editable_mode=compat",
    "pip install -e .[dev] -c constraints.txt",
    'pip install --dry-run -e ".[signal]" && pip install -e .',
    'pip download ".[signal]" && pip install -e .',
    "pip install dist/*.whl",
    "pip install dist/mypkg-0.1.0-py3-none-any.whl",
    'pip install "$(ls dist/*.whl)"',
    "pip install mypkg",
    "pip install mypkg[dev]",
    "pip install ./",
    "pip install $PWD",
    'pip install "${GITHUB_WORKSPACE}"',
    "pip install -r requirements.txt",
    "pip install -e . pandas==$VERSION",
    "uv pip install -e .",
    "uv pip install --system .",
    "uv sync",
    "uv sync --frozen",
    "uv sync --group dev",
    "uv sync --package mypkg",
    "uv sync --no-dev",
]
_WITHOUT_ANY_DEPENDENCY = [
    'pip install --no-deps -e ".[signal]"',
    'pip install -e ".[signal]" --no-deps',
    'uv pip install --no-deps -e ".[signal]"',
]
_GIVE_IT = [
    'pip install -e ".[signal]"',
    'pip install -e ".[dev, signal]"',
    "pip install -e .[Signal]",
    'pip install -e ".[signal_tools]"',
    'pip install -e ".[all]"',
    "pip install -e . PyWavelets",
    "pip install -e . 'pywavelets==1.5'",
    "pip install -e . pywavelets==$VERSION",
    "pip install mypkg[signal]",
    'pip install "mypkg[signal]==0.1.0" --find-links dist',
    'pip install "$(ls dist/*.whl)[signal]"',
    'pip install "dist/mypkg-0.1.0-py3-none-any.whl[signal]"',
    "uv sync --extra signal",
    "uv sync --extra=signal",
    "uv sync --group sci",
    "uv sync --all-groups",
    "uv sync --all-extras --frozen",
    "uv pip install -e . --group sci",
    "pip install -e . --group sci",
]


def test_an_install_gives_what_pip_and_uv_would_install(tmp_path: Path) -> None:
    files = {"constraints.txt": "pywavelets==1.5\n", "requirements.txt": "-e .[dev]\n"}
    for number, (installs, missing) in enumerate([(_DO_NOT_GIVE_IT, ["pywavelets"]), (_WITHOUT_ANY_DEPENDENCY, ["numpy", "pywavelets"]), (_GIVE_IT, [])]):
        found = _missing(tmp_path / str(number), [[install, NIGHTLY] for install in installs], files, pyproject=_MORE_NAMES)
        assert not _wrong(installs, found, missing)


@pytest.mark.parametrize(("groups", "missing"), [('["dev", "sci"]', 0), ('"all"', 0), ('["dev"]', 1), ("[]", 1)])
def test_uv_sync_installs_the_default_groups_of_the_project(tmp_path: Path, groups: str, missing: int) -> None:
    root = project(tmp_path, ["uv sync", NIGHTLY], pyproject=f"{_MORE_NAMES}\n[tool.uv]\ndefault-groups = {groups}\n")
    assert len(find_ci_install_covers_entry_imports(root)) == missing


# --------------------------------------------------------------------------------------------------------------------
# what is not judged, and says so

_NOT_JUDGED: list[tuple[list[Step], str]] = [
    (["uv add rich", NIGHTLY], "no step before it installs 'mypkg'"),
    (["flit install -s", NIGHTLY], "no step before it installs 'mypkg'"),
    (["make install", NIGHTLY], "no step before it installs 'mypkg'"),
    ([NIGHTLY], "no step before it installs 'mypkg'"),
    (["pdm install", NIGHTLY], "`pdm install` installs through pdm"),
    (["hatch env create", NIGHTLY], "`hatch env create` installs through hatch"),
    (["poetry install", NIGHTLY], "`poetry install` installs through poetry"),
    ([DEV, "conda install pywavelets", NIGHTLY], "`conda install pywavelets` installs through conda"),
    ([DEV, {"uses": "someone/install-everything@v1"}, NIGHTLY], "action someone/install-everything may install packages"),
    ([DEV, "tox -e nightly"], "what it starts is not read"),
    ([DEV, 'python -m "$MODULE"'], "its name is known only to the running job"),
    ([DEV, 'python "$RUNNER_TEMP/run.py"'], "its path is known only to the running job"),
    ([DEV, "python scripts/gone.py"], "there is no such file in the repository"),
    ([DEV, "python -m mypkg.gone"], "there is no module 'mypkg.gone' in the repository"),
    ([DEV, "python /opt/tools/run.py"], "it lies outside the checkout"),
]


@pytest.mark.parametrize(("steps", "why"), _NOT_JUDGED, ids=[str(steps[-2:]) for steps, _ in _NOT_JUDGED])
def test_an_entry_that_cannot_be_judged_is_named_with_the_reason(tmp_path: Path, steps: list[Step], why: str) -> None:
    scan = scan_ci_entries(project(tmp_path, steps))
    assert scan.findings == [] and scan.judged == []
    assert any(why in one.why for one in scan.skipped), scan.skipped
    assert why in scan.summary()


def test_a_green_gate_says_how_much_it_judged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    root = project(tmp_path, ['pip install -e ".[signal]"', NIGHTLY, "tox -e lint"])
    with caplog.at_level("INFO", logger="py_ci_shared.ci_install_covers_entry_imports"):
        assert_ci_install_covers_entry_imports(root)
    assert "judged 1 of 2 entries" in caplog.text and "not judged in nightly.yml::nightly: 1 entry, what it starts is not read" in caplog.text


def test_an_acknowledged_job_is_left_out_and_a_wrong_name_is_said(tmp_path: Path) -> None:
    root = project(tmp_path, [DEV, NIGHTLY])
    scan = scan_ci_entries(root, acknowledge={"nightly.yml::nightly": "the image holds it", "nightly.yml::gone": "no such job"})
    assert scan.findings == [] and scan.judged == []
    assert [(one.job, one.why) for one in scan.skipped] == [
        ("nightly.yml::nightly", "acknowledged: the image holds it"),
        ("nightly.yml::gone", "acknowledged, but no workflow has such a job"),
    ]
    assert len(find_ci_install_covers_entry_imports(root, acknowledge={"nightly.yml::nightly": " "})) == 1  # no reason, no exemption
    with pytest.raises(AssertionError, match="pywavelets"):
        assert_ci_install_covers_entry_imports(root)
    assert_ci_install_covers_entry_imports(root, acknowledge={"nightly.yml::nightly": "the image holds it"})


def test_an_import_that_the_project_declares_nowhere_is_named_not_reported(tmp_path: Path) -> None:
    scan = scan_ci_entries(project(tmp_path, [DEV, NIGHTLY], {"mypkg/features.py": "import requests\nimport yaml\n"}))
    assert scan.findings == [] and len(scan.judged) == 1
    assert scan.unmapped == {"requests": "mypkg/features.py:1", "yaml": "mypkg/features.py:2"}
    assert "no declared distribution provides requests (mypkg/features.py:1), yaml (mypkg/features.py:2)" in scan.summary()


@pytest.mark.parametrize("single_process", [False, True])
def test_the_dynamic_twin_refuses_an_empty_list_of_entries(tmp_path: Path, single_process: bool) -> None:
    with pytest.raises(AssertionError, match="no entry was given"):
        assert_entry_imports_without_extras(project(tmp_path, []), [], blocked_extras=["signal"], single_process=single_process)


# --------------------------------------------------------------------------------------------------------------------
# which import needs the package

#: Texts of ``mypkg/features.py`` that import the package when the module is loaded.
_IMPORTS_IT = {
    "renamed": "import pywt as w\n",
    "a name of it": "from pywt import dwt\n",
    "a submodule": "import pywt._extensions\n",
    "beside another": "import os, pywt\n",
    "class body": "class A:\n    import pywt\n",
    "if True": "if True:\n    import pywt\n",
    "a version that the job has": "import sys\nif sys.version_info >= (3, 8):\n    import pywt\n",
    "else of TYPE_CHECKING": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    pass\nelse:\n    import pywt\n",
    "not TYPE_CHECKING": "from typing import TYPE_CHECKING\nif not TYPE_CHECKING:\n    import pywt\n",
    "try and finally": "try:\n    import pywt\nfinally:\n    x = 1\n",
    "another exception": "try:\n    import pywt\nexcept ValueError:\n    pywt = None\n",
    "raise with a hint": "try:\n    import pywt\nexcept ImportError as exc:\n    raise ImportError('pip install mypkg[signal]') from exc\n",
    "raise": "try:\n    import pywt\nexcept ImportError:\n    raise\n",
    "sys.exit with a hint": "import sys\ntry:\n    import pywt\nexcept ImportError:\n    sys.exit('pip install mypkg[signal]')\n",
    "with": "import warnings\nwith warnings.catch_warnings():\n    import pywt\n",
    "for": "for _ in range(1):\n    import pywt\n",
    "import_module": "import importlib\npywt = importlib.import_module('pywt')\n",
    "__import__": "pywt = __import__('pywt')\n",
    "second statement of a line": "import os; import pywt\n",
    "marker without a reason": "import pywt  # optional-import-ok\n",
    "marker with an empty reason": "import pywt  # optional-import-ok:\n",
    "marker in a string": "import pywt; X = 'optional-import-ok: no comment'\n",
    "another marker": "import pywt  # optional-import-okay: because\n",
}
#: Texts that do not, or that go on without it.
_DOES_NOT_NEED_IT = {
    "ModuleNotFoundError": "try:\n    import pywt\nexcept ModuleNotFoundError:\n    pywt = None\n",
    "Exception": "try:\n    import pywt\nexcept Exception:\n    pywt = None\n",
    "two exceptions": "try:\n    import pywt\nexcept (ImportError, OSError):\n    pywt = None\n",
    "bare except": "try:\n    import pywt\nexcept:\n    pywt = None\n",
    "suppress": "import contextlib\nwith contextlib.suppress(ImportError):\n    import pywt\n",
    "suppress renamed": "from contextlib import suppress as s\nwith s(ImportError):\n    import pywt\n",
    "find_spec": "from importlib.util import find_spec\nif find_spec('pywt'):\n    import pywt\n",
    "a flag": "import importlib.util\nHAS = importlib.util.find_spec('pywt') is not None\nif HAS:\n    import pywt\n",
    "a flag from a function": (
        "from importlib.util import find_spec\n\n\ndef _has(name):\n    return find_spec(name) is not None\n\n\nHAS = _has('pywt')\nif HAS:\n    import pywt\n"
    ),
    "a flag of another module": "from ._compat import HAS_PYWT\nif HAS_PYWT:\n    import pywt\n",
    "typing renamed": "import typing as t\nif t.TYPE_CHECKING:\n    import pywt\n",
    "TYPE_CHECKING renamed": "from typing import TYPE_CHECKING as TC\nif TC:\n    import pywt\n",
    "an older version": "import sys\nif sys.version_info < (3, 8):\n    import pywt\n",
    "another platform": "import sys\nif sys.platform == 'win32':\n    import pywt\n",
    "another os": "import os\nif os.name == 'nt':\n    import pywt\n",
    "if False": "if False:\n    import pywt\n",
    "behind the end": "raise SystemExit(0)\nimport pywt\n",
    "main block of an imported module": "if __name__ == '__main__':\n    import pywt\n",
    "a stub": "import sys, types\nsys.modules.setdefault('pywt', types.ModuleType('pywt'))\nimport pywt\n",
    "inside a function": "def load():\n    import pywt\n    return pywt\n",
    "marker with a reason": "import pywt  # optional-import-ok: installed by the image\n",
    "marker on the last line": "from pywt import (\n    dwt,\n)  # optional-import-ok: installed by the image\n",
}
_COMPAT = "try:\n    import pywt\n    HAS_PYWT = True\nexcept ImportError:\n    HAS_PYWT = False\n"


def test_an_import_counts_where_it_runs_when_the_module_is_loaded(tmp_path: Path) -> None:
    for folder, texts, missing in (("a", _IMPORTS_IT, ["pywavelets"]), ("b", _DOES_NOT_NEED_IT, [])):
        found = _variants(tmp_path / folder, [{"features.py": text, "_compat.py": _COMPAT} for text in texts.values()])
        assert not _wrong(list(texts), found, missing)


def test_the_main_block_runs_in_the_module_that_is_started(tmp_path: Path) -> None:
    assert _variants(tmp_path, [{"features.py": "if __name__ == '__main__':\n    import pywt\n"}], start="features") == [["pywavelets"]]


def test_every_way_to_reach_the_module_that_imports_it(tmp_path: Path) -> None:
    ways = {
        "a name of the module": {"nightly.py": "from .features import transform\n"},
        "the module from the package": {"nightly.py": "from mypkg import features\n"},
        "renamed": {"nightly.py": "import mypkg.features as f\n"},
        "all its names": {"nightly.py": "from mypkg.features import *\n"},
        "the package of a name": {
            "nightly.py": "from .sub import thing\n",
            "sub/__init__.py": "from .deep import thing\n",
            "sub/deep.py": "import pywt\nthing = 1\n",
        },
        "the package above a module": {"nightly.py": "import mypkg.sub.run\n", "sub/__init__.py": "import pywt\n", "sub/run.py": "x = 1\n"},
    }
    assert not _wrong(list(ways), _variants(tmp_path / "a", list(ways.values())))
    lazy = {"nightly.py": "try:\n    from . import features\nexcept ImportError:\n    features = None\n"}
    assert _variants(tmp_path / "b", [lazy]) == [[]]


# --------------------------------------------------------------------------------------------------------------------
# folders that are called like the import

_CONTAINERS = PYPROJECT.replace("signal = [", 'containers = ["docker"]\nsignal = [')


@pytest.mark.parametrize(
    ("folder", "command", "imports", "dist"),
    [
        ("pywt/README.md", NIGHTLY, "import pywt\n", "pywavelets"),
        ("pywt/Dockerfile", NIGHTLY, "import pywt\n", "pywavelets"),
        ("scripts/pywt/notes.txt", NIGHTLY, "import pywt\n", "pywavelets"),
        ("src/pywt/notes.txt", NIGHTLY, "import pywt\n", "pywavelets"),
        ("docker/Dockerfile", NIGHTLY, "import docker\n", "docker"),
        ("docker/healthcheck.py", NIGHTLY, "from docker import from_env\n", "docker"),
        ("docker/Dockerfile", "python scripts/run.py", "import docker\n", "docker"),
    ],
)
def test_a_folder_that_is_called_like_a_declared_distribution_is_no_module(tmp_path: Path, folder: str, command: str, imports: str, dist: str) -> None:
    root = project(tmp_path, [DEV, command], {"mypkg/features.py": imports, "scripts/run.py": imports, folder: ""}, pyproject=_CONTAINERS)
    (finding,) = find_ci_install_covers_entry_imports(root)
    assert finding.key.endswith(f"::{dist}")


@pytest.mark.parametrize("folder", ["pywt/__init__.py", "mypkg/pywt.py", "tools/notes.txt"])
def test_a_package_and_a_module_of_the_repository_are_its_own(tmp_path: Path, folder: str) -> None:
    imports = "from . import pywt\n" if folder.startswith("mypkg") else "import tools\n" if folder.startswith("tools") else "import pywt\n"
    assert find_ci_install_covers_entry_imports(project(tmp_path, [DEV, NIGHTLY], {"mypkg/features.py": imports, folder: ""})) == []


# --------------------------------------------------------------------------------------------------------------------
# files that cannot be read


def test_only_a_broken_module_on_the_way_of_an_entry_stops_the_gate(tmp_path: Path) -> None:
    aside = project(tmp_path / "a", [DEV, NIGHTLY], {"mypkg/other.py": "def (:\n"})
    assert len(find_ci_install_covers_entry_imports(aside)) == 1
    for number, content in enumerate([b"def (:\n", "import pywt\n".encode("utf-16")]):
        root = project(tmp_path / f"b{number}", [DEV, NIGHTLY], {"mypkg/features.py": content})
        with pytest.raises(UnparsedFilesError, match=r"features\.py"):
            find_ci_install_covers_entry_imports(root)
        assert find_ci_install_covers_entry_imports(root, allow_unparsed=True) == []
    marked = project(tmp_path / "c", [DEV, NIGHTLY], {"mypkg/features.py": b"\xef\xbb\xbfimport pywt\n"})
    assert len(find_ci_install_covers_entry_imports(marked)) == 1
