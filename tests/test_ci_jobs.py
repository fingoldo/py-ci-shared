"""_ci_jobs: what each job of a workflow starts, where, and what is installed at that moment."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

import pytest
import yaml

from py_ci_shared._ci_install_parts import Repo
from py_ci_shared._ci_jobs import Job, read_jobs
from py_ci_shared._core.findings import Finding
from py_ci_shared._shell_words import shown

_PYPROJECT = """[project]
name = "mypkg"
version = "0.1.0"
dependencies = ["numpy>=1.20"]

[project.optional-dependencies]
dev = ["pytest"]
signal = ["pywavelets"]
signal-tools = ["pywavelets"]
db = ["zstandard"]
all = ["mypkg[signal,db]"]

[dependency-groups]
dev = ["pytest", "ruff"]
wave = ["pywavelets"]
"""
_FILES = {"pyproject.toml": _PYPROJECT, "mypkg/__init__.py": "", "mypkg/nightly.py": "", "scripts/run.py": "", "tests/test_a.py": ""}


@dataclass(frozen=True)
class _Case:
    name: str
    steps: "list[Union[str, dict[str, Any]]]"  # a text is the script of a step
    #: kind, target and arguments, `` @/folder`` when it is not the root, `` ?`` when the script goes on after a failure
    starts: "list[str]"
    has: str = ""  # distributions that are installed at the last start
    lacks: str = ""
    job: "dict[str, Any]" = field(default_factory=dict)
    files: "dict[str, str]" = field(default_factory=dict)
    unresolved: Optional[bool] = None  # whether something was installed that cannot be read


_CASES = [
    _Case("plain", ["pip install -e .[signal]", "python -m mypkg.nightly"], ["module mypkg.nightly"], has="mypkg numpy pywavelets"),
    _Case("order", ["python -m mypkg.nightly", "pip install -e .[signal]"], ["module mypkg.nightly"], lacks="pywavelets"),
    _Case(
        "one step",
        ["pip install -e .\npython -m mypkg.nightly --x\npython scripts/run.py"],
        ["module mypkg.nightly --x", "script scripts/run.py"],
        has="numpy",
        lacks="pywavelets",
    ),
    _Case(
        "env in a step",
        [{"env": {"EXTRA": "signal"}, "run": 'pip install -e ".[$EXTRA]"\npython -m mypkg.nightly'}],
        ["module mypkg.nightly"],
        has="pywavelets",
        unresolved=False,
    ),
    _Case(
        "env of the job",
        ['pip install -e ".[${EXTRA}]"\npython -m mypkg.nightly'],
        ["module mypkg.nightly"],
        has="pywavelets",
        job={"env": {"EXTRA": "signal"}},
        unresolved=False,
    ),
    _Case(
        "env in an expression",
        ['pip install -e ".[${{ env.EXTRA }}]"\npython -m mypkg.nightly'],
        ["module mypkg.nightly"],
        has="pywavelets",
        job={"env": {"EXTRA": "signal"}},
        unresolved=False,
    ),
    _Case("unknown extra", ['pip install -e ".[${{ inputs.extra }}]"\npython -m mypkg.nightly'], ["module mypkg.nightly"], unresolved=True),
    _Case("version of a package", ['pip install -e . "pandas==${V}"\npython -m mypkg.nightly'], ["module mypkg.nightly"], has="pandas numpy", unresolved=False),
    _Case("substitution", ["pip install -e .\nX=$(python -m mypkg.nightly)"], ["module mypkg.nightly"]),
    _Case("substitution in echo", ['pip install -e .\necho "x=$(python scripts/run.py)" >> "$GITHUB_OUTPUT"'], ["script scripts/run.py"]),
    _Case("bash -c", ['pip install -e .\nbash -c "python -m mypkg.nightly"'], ["module mypkg.nightly"]),
    _Case("bash heredoc", ["pip install -e .\nbash <<EOF\npython -m mypkg.nightly\nEOF"], ["module mypkg.nightly"]),
    _Case("python heredoc", ["pip install -e .\npython - <<'EOF'\nimport mypkg.nightly\nEOF"], ["code import mypkg.nightly"]),
    _Case("nested quotes", ["pip install -e .\nbash -eo pipefail -c 'python -m \"mypkg.nightly\" a'"], ["module mypkg.nightly a"]),
    _Case(
        "wrappers",
        ["pip install -e .\nnice -n 10 python -um mypkg.nightly\ntimeout -s KILL 600 python -Im mypkg.nightly\nsudo -u runner python -m mypkg.nightly"],
        ["module mypkg.nightly", "module mypkg.nightly", "module mypkg.nightly"],
    ),
    _Case("windows venv", ["pip install -e .\n.venv\\Scripts\\python.exe -m mypkg.nightly"], ["module mypkg.nightly"]),
    _Case("pushd", ["pip install -e .\npushd scripts && python run.py\npopd\npython scripts/run.py"], ["script run.py @/scripts", "script scripts/run.py"]),
    _Case("cd -", ["cd scripts\npython run.py\ncd -\npython scripts/run.py"], ["script run.py @/scripts", "script scripts/run.py"]),
    _Case("cd in a subshell", ["(cd scripts && python run.py)\npython scripts/run.py"], ["script run.py @/scripts", "script scripts/run.py"]),
    _Case("cd home", ["cd ~\npython -m mypkg.nightly"], ["module mypkg.nightly @/__outside_the_checkout__"]),
    _Case("cd variable", ['D=scripts\ncd "$D"\npython run.py'], ["script run.py @/scripts"]),
    _Case("cd dirname", ["bash scripts/go.sh"], ["script scripts/run.py"], files={"scripts/go.sh": 'cd "$(dirname "$0")/.."\npython scripts/run.py\n'}),
    _Case(
        "cd BASH_SOURCE",
        ["bash scripts/go.sh"],
        ["script scripts/run.py"],
        files={"scripts/go.sh": 'ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"\ncd "$ROOT"\npython scripts/run.py\n'},
    ),
    _Case("git toplevel", ['cd scripts\ncd "$(git rev-parse --show-toplevel)"\npython scripts/run.py'], ["script scripts/run.py"]),
    _Case(
        "workspace",
        ['cd scripts\ncd "$GITHUB_WORKSPACE"\npython scripts/run.py\ncd "${{ github.workspace }}/scripts"\npython run.py'],
        ["script scripts/run.py", "script run.py @/scripts"],
    ),
    _Case(
        "function",
        [
            (
                "retry() {\n"
                "  local n=$1\n"
                "  shift\n"
                "  for i in $(seq $n); do\n"
                '    "$@" && return 0\n'
                "  done\n"
                "}\n"
                'retry 3 pip install -e ".[signal]"\n'
                "retry 2 python -m mypkg.nightly"
            ),
        ],
        ["module mypkg.nightly"],
        has="pywavelets",
    ),
    _Case(
        "function never called",
        ["f() {\n  pip install pywavelets\n}\npip install -e .\npython -m mypkg.nightly"],
        ["module mypkg.nightly"],
        lacks="pywavelets",
    ),
    _Case(
        "function with a space",
        ["f () {\n  pip install pywavelets\n}\npip install -e .\nf\npython -m mypkg.nightly"],
        ["module mypkg.nightly"],
        has="pywavelets",
    ),
    _Case("function word", ['function f {\n  python -m "$1"\n}\nf mypkg.nightly'], ["module mypkg.nightly"]),
    _Case("function in a condition", ["f() { python -c 'import x'; }\nif f; then echo; fi"], ["code import x ?"]),
    _Case("probe", ["python -c 'import pywt' || echo no\npython -m mypkg.nightly || true"], ["code import pywt ?", "module mypkg.nightly ?"]),
    _Case("probe by step", [{"continue-on-error": True, "run": "python -c 'import pywt'"}], ["code import pywt ?"]),
    _Case("matrix", ["python -m ${{ matrix.module }}"], ["module mypkg.a", "module mypkg.b"], job={"strategy": {"matrix": {"module": ["mypkg.a", "mypkg.b"]}}}),
    _Case(
        "matrix include",
        ['pip install -e ".[${{ matrix.extra }}]"\npython -m mypkg.nightly'],
        ["module mypkg.nightly", "module mypkg.nightly"],
        job={"strategy": {"matrix": {"include": [{"extra": "signal"}, {"extra": "db"}]}}},
        unresolved=False,
    ),
    _Case("if false", [{"if": False, "run": "python -m mypkg.nightly"}, {"if": "${{ always() }}", "run": "python scripts/run.py"}], ["script scripts/run.py"]),
    _Case("if of the system", [{"if": "runner.os == 'Windows'", "run": "python -m a"}, {"if": "runner.os != 'Windows'", "run": "python -m b"}], ["module b"]),
    _Case(
        "if of the matrix",
        [{"if": "matrix.x == 'signal'", "run": "pip install pywavelets"}, "python -m mypkg.nightly"],
        ["module mypkg.nightly", "module mypkg.nightly"],
        job={"strategy": {"matrix": {"x": ["signal", "db"]}}},
    ),
    _Case("PYTHONPATH", ["PYTHONPATH=tools python -m extra"], ["module extra"]),
    _Case("working directory", [{"working-directory": "scripts", "run": "python run.py"}], ["script run.py @/scripts"]),
    _Case("default working directory", ["python run.py"], ["script run.py @/scripts"], job={"defaults": {"run": {"working-directory": "scripts"}}}),
    _Case("shell python", [{"shell": "python", "run": "import mypkg.nightly\nprint(1)"}], ["code import mypkg.nightly\nprint(1)"]),
    _Case("uv sync and run", ["uv sync --extra signal", "uv run python -m mypkg.nightly"], ["module mypkg.nightly"], has="pywavelets ruff"),
    _Case("uv run frozen", ["uv run --frozen python -m mypkg.nightly"], ["module mypkg.nightly"], has="mypkg numpy ruff", lacks="pywavelets"),
    _Case("uv run frozen extra", ["uv run --frozen --extra signal python -m mypkg.nightly"], ["module mypkg.nightly"], has="pywavelets"),
    _Case(
        "uv sync drops",
        ["uv sync --extra signal\nuv sync\nuv run --no-sync python -m mypkg.nightly"],
        ["module mypkg.nightly"],
        has="numpy",
        lacks="pywavelets",
    ),
    _Case(
        "uv sync inexact",
        ["uv sync --extra signal\nuv sync --inexact\nuv run --no-sync python -m mypkg.nightly"],
        ["module mypkg.nightly"],
        has="pywavelets",
    ),
    _Case(
        "uv isolated is empty",
        ["uv sync --extra signal\nuv run --isolated python -m mypkg.nightly"],
        ["module mypkg.nightly"],
        has="numpy",
        lacks="pywavelets",
    ),
    _Case(
        "uv run keeps",
        ["uv sync\nuv run --extra signal pytest\nuv run --no-sync python -m mypkg.nightly"],
        ["pytest", "module mypkg.nightly"],
        has="pywavelets",
    ),
    _Case(
        "uv run -m",
        ["uv run -m mypkg.nightly\nuv run --module mypkg.nightly\nuv --quiet run python -m mypkg.nightly\nuv --project . run python -m mypkg.nightly"],
        ["module mypkg.nightly", "module mypkg.nightly", "module mypkg.nightly", "module mypkg.nightly"],
    ),
    _Case("uv run script", ["uv run scripts/run.py --x"], ["script scripts/run.py --x"]),
    _Case("uv run own environment", ["uv run scripts/own.py"], [], files={"scripts/own.py": "# /// script\n# dependencies = []\n# ///\n"}),
    _Case(
        "uv run with",
        ["uv run --with pywavelets,rich python -m mypkg.nightly\nuv run python -m mypkg.nightly"],
        ["module mypkg.nightly", "module mypkg.nightly"],
        has="numpy",
        lacks="pywavelets rich",
    ),
    _Case(
        "uv run bash",
        ["uv run --extra signal bash scripts/go.sh"],
        ["module mypkg.nightly"],
        has="pywavelets",
        files={"scripts/go.sh": "python -m mypkg.nightly\n"},
    ),
    _Case("uv run directory", ["uv run --directory scripts python run.py\npython scripts/run.py"], ["script run.py @/scripts", "script scripts/run.py"]),
    _Case(
        "uv no sync by environment",
        ["uv sync --extra signal", {"env": {"UV_NO_SYNC": 1}, "run": "uv run python -m mypkg.nightly"}],
        ["module mypkg.nightly"],
        has="pywavelets",
    ),
    _Case("uvx", ["uvx pytest tests"], []),
    _Case("uv add", ["uv sync\nuv add --dev pywavelets\nuv run --no-sync python -m mypkg.nightly"], ["module mypkg.nightly"], has="pywavelets"),
    _Case(
        "composite",
        [{"uses": "./.github/actions/setup", "with": {"extra": "signal"}}, "python -m mypkg.nightly"],
        ["module mypkg.nightly"],
        has="pywavelets",
        files={
            ".github/actions/setup/action.yml": (
                "inputs:\n"
                "  extra:\n"
                "    default: db\n"
                "runs:\n"
                "  using: composite\n"
                "  steps:\n"
                "    - shell: bash\n"
                "      env:\n"
                "        E: ${{ inputs.extra }}\n"
                '      run: pip install -e ".[$E]"\n'
            ),
        },
        unresolved=False,
    ),
    _Case(
        "composite default",
        [{"uses": "./.github/actions/setup"}, "python -m mypkg.nightly"],
        ["module mypkg.nightly"],
        has="zstandard",
        lacks="pywavelets",
        files={
            ".github/actions/setup/action.yml": (
                "inputs:\n"
                "  extra:\n"
                "    default: db\n"
                "runs:\n"
                "  using: composite\n"
                "  steps:\n"
                "    - shell: bash\n"
                '      run: pip install -e ".[${{ inputs.extra }}]"\n'
            ),
        },
        unresolved=False,
    ),
    _Case(
        "composite with a script",
        [{"uses": "./.github/actions/setup"}],
        ["module mypkg.nightly"],
        files={
            ".github/actions/setup/action.yml": (
                "runs:\n"
                "  using: composite\n"
                "  steps:\n"
                "    - shell: bash\n"
                '      run: bash "$GITHUB_ACTION_PATH/go.sh"\n'
                "    - shell: bash\n"
                "      run: echo ${{ github.action_path }}\n"
            ),
            ".github/actions/setup/go.sh": "python -m mypkg.nightly\n",
        },
    ),
    _Case(
        "array in a branch",
        ['O=()\nif [ "$X" = 1 ]; then\n  O=(--override over.txt)\nfi\nuv pip install -e ".[signal]" "${O[@]}"\npython -m mypkg.nightly'],
        ["module mypkg.nightly"],
        has="pywavelets",
        unresolved=False,
    ),
    _Case("array appended", ['A=(-m mypkg.nightly)\nif [ "$X" ]; then\n  A+=(--config "$C")\nfi\npython "${A[@]}"'], ["module mypkg.nightly --config $C"]),
    _Case("args string", ["pip install -e .\nM=mypkg.nightly\nPY=python\n$PY -m $M"], ["module mypkg.nightly"]),
    _Case("PowerShell", [{"shell": "pwsh", "run": "pip install `\n  -e .\npython -m `\n  mypkg.nightly"}], ["module mypkg.nightly"], has="numpy"),
    _Case("unknown installers", ["pip install -e .\npoetry install\npython -m mypkg.nightly"], ["module mypkg.nightly"], unresolved=True),
    _Case("setup.py", ["python setup.py develop\npython -m mypkg.nightly"], ["module mypkg.nightly"], unresolved=True),
    _Case("setup.py build", ["python setup.py build_ext --inplace"], ["script setup.py build_ext --inplace"]),
    _Case(
        "pytest forms",
        ["pytest\npython -m pytest -q\ncoverage run -m pytest tests\npytest --version\ncommand -v pytest\nwhich pytest"],
        ["pytest", "pytest -q", "pytest tests"],
    ),
    _Case(
        "pytest in code",
        ['python - <<PY\nimport subprocess, sys\nsubprocess.call([sys.executable, "-m", "pytest", "-m", "gpu"])\nPY'],
        ['code import subprocess, sys\nsubprocess.call([sys.executable, "-m"', "pytest -m gpu"],
    ),
    _Case("no shell cycle", ["bash scripts/go.sh"], ["module mypkg.nightly"], files={"scripts/go.sh": "python -m mypkg.nightly\nbash scripts/go.sh\n"}),
    _Case("recursive function", ["f() { f; python -m mypkg.nightly; }\nf"], ["module mypkg.nightly"]),
    _Case("source", ["source scripts/env.sh\npython -m $M"], ["module mypkg.nightly"], files={"scripts/env.sh": "M=mypkg.nightly\n"}),
    _Case("child keeps its variables", ["M=a\nbash -c 'M=mypkg.nightly; python -m $M'\npython -m $M"], ["module mypkg.nightly", "module a"]),
    _Case(
        "pip uninstall",
        ["pip install -e .[signal]\npip uninstall -y pywavelets\npython -m mypkg.nightly"],
        ["module mypkg.nightly"],
        has="numpy",
        lacks="pywavelets",
    ),
    _Case(
        "pip options first",
        ["python -m pip --no-cache-dir install -e .[signal]\npip --quiet install rich\npython -m mypkg.nightly"],
        ["module mypkg.nightly"],
        has="pywavelets rich",
    ),
    _Case(
        "wheel",
        ["python -m build\npip install dist/*.whl\npython -m mypkg.nightly"],
        ["module build", "module mypkg.nightly"],
        has="mypkg numpy",
        unresolved=False,
    ),
    _Case(
        "wheel from ls",
        ['pip install "$(ls dist/*.whl | head -n 1)[signal]"\npython -m mypkg.nightly'],
        ["module mypkg.nightly"],
        has="mypkg pywavelets",
        unresolved=False,
    ),
    _Case("wheel from find", ["pip install \"$(find dist -name '*.whl')\"\npython -m mypkg.nightly"], ["module mypkg.nightly"], has="mypkg", unresolved=False),
    _Case("condition and command", ["if ! python -m mypkg.nightly; then exit 1; fi"], ["module mypkg.nightly ?"]),
    _Case("case", ['case "$X" in\n  a) python -m a ;;\n  *) python -m b ;;\nesac'], ["module a", "module b"]),
    _Case("loop", ['for t in a b; do\n  python -m "$t"\ndone'], ["module $t"]),
    _Case("read", ["read -r M\npython -m $M"], ["module $M"]),
    _Case("background", ["python -m a & python -m b\nwait"], ["module a", "module b"]),
    _Case("pipes", ["python -m a | tee log.txt; python -m b 2>&1 | grep x"], ["module a", "module b"]),
    _Case("line continuation", ["python -m \\\n  mypkg.nightly \\\n  --x"], ["module mypkg.nightly --x"]),
    _Case("comment", ["# python -m a\npython -m b # python -m c"], ["module b"]),
    _Case("quoted text is no command", ["echo 'python -m a'\necho \"python -m b\""], []),
    _Case(
        "known action",
        [
            {"uses": "fingoldo/py-ci-shared/.github/actions/install-pyutilz@v1", "with": {"pyutilz-extras": "llm", "project-extras": ".[signal]"}},
            "python -m mypkg.nightly",
        ],
        ["module mypkg.nightly"],
        has="pyutilz pywavelets",
        unresolved=False,
    ),
    _Case("unknown action", [{"uses": "someone/something@v1"}, "python -m mypkg.nightly"], ["module mypkg.nightly"], unresolved=True),
    _Case("tox", ["tox -e py"], []),
    _Case("python -m tox", ["python -m tox"], []),
]


def _project(root: Path, files: "dict[str, str]", jobs: "dict[str, Any]") -> Path:
    for path, text in {**_FILES, **files, ".github/workflows/ci.yml": yaml.safe_dump({"on": "push", "jobs": jobs}, sort_keys=False)}.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(text.encode())
    return root.resolve()


def _jobs(root: Path, steps: "list[Union[str, dict[str, Any]]]", files: "Optional[dict[str, str]]" = None, **job: Any) -> "list[Job]":
    whole = {"runs-on": "ubuntu-latest", **job, "steps": [{"run": step} if isinstance(step, str) else step for step in steps]}
    problems: "list[Finding]" = []
    jobs, read = read_jobs(Repo(_project(root, files or {}, {"t": whole}), problems))
    assert read >= 1 and not problems
    return jobs


def _starts(root: Path, jobs: "list[Job]") -> "Iterator[str]":
    for job in jobs:
        for found in job.starts:
            words = [found.start.kind, shown(found.start.target)[:60], *map(shown, found.start.args)]  # a whole script is a target too
            folder = found.cwd.as_posix().replace(root.resolve().as_posix(), "")
            yield " ".join(word for word in words if word) + (f" @{folder}" if folder else "") + (" ?" if found.probe else "")


@pytest.mark.parametrize("case", _CASES, ids=lambda case: case.name)
def test_what_a_job_starts_and_has_installed_then(case: _Case, tmp_path: Path) -> None:
    jobs = _jobs(tmp_path, case.steps, case.files, **case.job)
    assert list(_starts(tmp_path, jobs)) == case.starts
    provided = jobs[0].starts[-1].provided if jobs and jobs[0].starts else None
    installed = provided.available((3, 11), "linux") if provided is not None else set()
    assert set(case.has.split()) <= installed and not installed & set(case.lacks.split())
    if case.unresolved is not None:
        assert provided is not None and bool(provided.unresolved) == case.unresolved


# --------------------------------------------------------------------------------------------------------------------
# what is named instead of judged


@pytest.mark.parametrize(
    ("steps", "job", "why"),
    [
        (["uvx --with x mytool"], {}, "environment"),
        (["uv tool run mytool"], {}, "environment"),
        (["pipx run mytool"], {}, "environment"),
        (["python -m mypkg.nightly"], {"if": False}, "never"),
        (["python -m mypkg.nightly"], {"if": "${{ false }}"}, "never"),
    ],
)
def test_what_a_job_runs_outside_its_own_environment_is_put_aside(steps: "list[str]", job: "dict[str, Any]", why: str, tmp_path: Path) -> None:
    (read,) = _jobs(tmp_path, steps, **job)
    assert not read.starts and len(read.asides) == 1 and why in " ".join(map(str, read.asides[0]))


@pytest.mark.parametrize(
    "command",
    ["tox -e py", "python -m tox", "nox -s tests", "uvx nox", "uvx pytest tests", "pipx run tox", "uv tool run pytest", "make test", "make check"],
)
def test_a_runner_that_makes_its_own_environments_is_named_as_delegated(command: str, tmp_path: Path) -> None:
    (read,) = _jobs(tmp_path, ["pip install -e .", command])
    assert not read.starts and len(read.delegated) == 1


def test_a_job_of_another_repository_is_put_aside_and_one_of_this_repository_is_read(tmp_path: Path) -> None:
    called = {"on": "workflow_call", "jobs": {"inner": {"runs-on": "ubuntu-latest", "steps": [{"run": "python -m mypkg.nightly"}]}}}
    files = {".github/workflows/called.yml": yaml.safe_dump(called)}
    root = _project(tmp_path, files, {"own": {"uses": "./.github/workflows/called.yml"}, "far": {"uses": "someone/else/.github/workflows/x.yml@v1"}})
    jobs, read = read_jobs(Repo(root, []))
    assert read == 2
    assert {job.key: (len(job.starts), len(job.asides)) for job in jobs} == {"called.yml::inner": (1, 0), "ci.yml::own": (0, 0), "ci.yml::far": (0, 1)}


# --------------------------------------------------------------------------------------------------------------------
# the environment of a start


def test_the_rows_of_a_matrix_give_the_python_and_the_system_of_each_start(tmp_path: Path) -> None:
    matrix = {"os": ["ubuntu-latest", "windows-latest"], "python": ["3.9", "3.12"], "exclude": [{"os": "windows-latest", "python": "3.9"}]}
    steps = [{"uses": "actions/setup-python@v5", "with": {"python-version": "${{ matrix.python }}"}}, "python -m mypkg.nightly"]
    (job,) = _jobs(tmp_path, steps, **{"runs-on": "${{ matrix.os }}", "strategy": {"matrix": matrix}})
    assert sorted((start.python, start.system) for start in job.starts) == [((3, 9), "linux"), ((3, 12), "linux"), ((3, 12), "win32")]


def test_equal_starts_of_several_rows_are_one_start(tmp_path: Path) -> None:
    (job,) = _jobs(tmp_path, ["python -m mypkg.nightly"], strategy={"matrix": {"shard": [1, 2, 3]}})
    assert len(job.starts) == 1


def test_the_search_path_and_the_variables_of_a_start(tmp_path: Path) -> None:
    steps = [{"env": {"PYTEST_ADDOPTS": "-q"}, "run": "export PYTHONPATH=tools:src\npython -m a\nPYTHONPATH= PYTEST_ADDOPTS=-v python -m b"}, "python -m c"]
    (job,) = _jobs(tmp_path, steps, {"tools/a.py": "", "src/b.py": ""}, env={"PYTEST_ADDOPTS": "-x"})
    assert [start.variable("PYTEST_ADDOPTS") for start in job.starts] == ["-q", "-v", "-x"]
    assert [start.search_path() for start in job.starts] == [[tmp_path.resolve() / "tools", tmp_path.resolve() / "src"], [], []]


def test_a_start_names_the_line_of_its_command(tmp_path: Path) -> None:
    steps = "      - run: |\n          pip install -e .\n          # it's here\n          python -m a\n"
    text = f"on: push\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n{steps}"
    root = _project(tmp_path, {}, {})
    (root / ".github/workflows/ci.yml").write_bytes(text.encode())
    (job,), _ = read_jobs(Repo(root, []))
    assert [(start.line, start.command) for start in job.starts] == [(9, "python -m a")]


def test_a_marker_of_a_requirement_is_judged_per_start(tmp_path: Path) -> None:
    files = {"requirements.txt": "rich ; python_version < '3.10' --hash=sha256:0\ncolorama ; sys_platform == 'win32'\npackaging\n"}
    (job,) = _jobs(tmp_path, ["pip install -qr requirements.txt", "python -m mypkg.nightly"], files)
    provided = job.starts[0].provided
    assert provided.available((3, 9), "win32") == {"rich", "colorama", "packaging"}
    assert provided.available((3, 11), "linux") == {"packaging"}
