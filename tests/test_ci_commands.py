"""_ci_commands: what a command line of a CI job starts, behind wrappers, runners and uv."""

from __future__ import annotations

from typing import Optional

import pytest

from py_ci_shared._ci_commands import Start, UvCall, shell_call, start_of, unwrapped, uv_call, uv_run_command
from py_ci_shared._shell_blocks import parse_shell
from py_ci_shared._shell_words import Variables, WordReader, shown, unknown


def _command(text: str) -> "tuple[list[str], str]":
    """The arguments of *text* behind its wrappers, inside a ``uv run`` too, and its heredoc."""
    statement = parse_shell(text.split("\n"))[0]
    argv, _ = unwrapped(WordReader(Variables(), statement.within, lambda script: unknown("output")).words(statement.words))
    if argv and argv[0] == "uv":
        call = uv_call(argv)
        assert call is not None and call.sub == "run"
        argv, _ = unwrapped(uv_run_command(call))
    return argv, statement.heredoc


def _started(text: str) -> "Optional[str]":
    start = start_of(*_command(text))
    return None if start is None else shown(" ".join(part for part in (start.kind, start.target, *start.args) if part))


@pytest.mark.parametrize(
    ("command", "started"),
    [
        ("python -m mypkg.nightly", "module mypkg.nightly"),
        ("python -um mypkg.nightly --dry-run", "module mypkg.nightly --dry-run"),
        ("python -Im mypkg.nightly", "module mypkg.nightly"),
        ("python -mmypkg.nightly", "module mypkg.nightly"),
        ("python -X dev -W error -m mypkg.nightly", "module mypkg.nightly"),
        ("python -Xdev -Werror -m mypkg.nightly", "module mypkg.nightly"),
        ("py -3.11 -m mypkg.nightly", "module mypkg.nightly"),
        ("python3.12 scripts/run.py --x", "script scripts/run.py --x"),
        ("python -u scripts/run.py", "script scripts/run.py"),
        ('python -c "import pywt"', "code import pywt"),
        ("python --version", None),
        ("python -V", None),
        ("python -m pip install x", "module pip install x"),
        ("nice -n 10 python -m mypkg.nightly", "module mypkg.nightly"),
        ("timeout -s KILL 600 python -m mypkg.nightly", "module mypkg.nightly"),
        ("timeout --signal=KILL 600 python -m mypkg.nightly", "module mypkg.nightly"),
        ("timeout 600 python -m mypkg.nightly", "module mypkg.nightly"),
        ("sudo -u runner python -m mypkg.nightly", "module mypkg.nightly"),
        ("sudo -E A=1 python -m mypkg.nightly", "module mypkg.nightly"),
        ("ionice -c 3 python -m mypkg.nightly", "module mypkg.nightly"),
        ("ionice -c3 nice python -m mypkg.nightly", "module mypkg.nightly"),
        (".venv\\Scripts\\python.exe -m mypkg.nightly", "module mypkg.nightly"),
        (".venv/bin/python -m mypkg.nightly", "module mypkg.nightly"),
        ('"$PYTHON" -m mypkg.nightly', "module mypkg.nightly"),
        ("env A=1 B=2 python -m mypkg.nightly", "module mypkg.nightly"),
        ("env -u A python -m mypkg.nightly", "module mypkg.nightly"),
        ("python -m coverage run -m mypkg.nightly", "module mypkg.nightly"),
        ("coverage run -pm mypkg.nightly", "module mypkg.nightly"),
        ("coverage run --source=src -m mypkg.nightly", "module mypkg.nightly"),
        ("python -m coverage run scripts/run.py", "script scripts/run.py"),
        ("python -m coverage run --source src scripts/run.py", "script scripts/run.py"),
        ("coverage report", None),
        ("python -m coverage xml", None),
        ("python -m cProfile -o out.prof -m mypkg.nightly", "module mypkg.nightly"),
        ("python -m cProfile -s cumtime scripts/run.py", "script scripts/run.py"),
        ("python -m cProfile -o out.prof -m pytest tests", "pytest tests"),
        ("coverage run -m pytest tests -q", "pytest tests -q"),
        ("pytest", "pytest"),
        ("pytest -x -q --cov=mypkg", "pytest -x -q --cov=mypkg"),
        ("python -m pytest -q", "pytest -q"),
        ("pytest --version", None),
        ("command -v pytest", None),
        ("which pytest", None),
        ("poetry run pytest tests", "pytest tests"),
        ("poetry run python -m mypkg.nightly", "module mypkg.nightly"),
        ("hatch run test:pytest", None),
        ("conda run -n env python -m mypkg.nightly", "module mypkg.nightly"),
        ("xvfb-run -a pytest tests", "pytest tests"),
        ("xvfb-run --auto-servernum pytest tests", "pytest tests"),
        ("stdbuf -oL python -m mypkg.nightly", "module mypkg.nightly"),
        ("time python -m mypkg.nightly", "module mypkg.nightly"),
        ("! python -m mypkg.nightly", "module mypkg.nightly"),
        ("exec python -m mypkg.nightly", "module mypkg.nightly"),
        ("scripts/run.py --x", "script scripts/run.py --x"),
        ("./scripts/run.py", "script ./scripts/run.py"),
        ("python -m runpy mypkg.nightly", "module mypkg.nightly"),
        ("python -m trace --count -C out scripts/run.py", "script scripts/run.py"),
        ("python -m trace --trace --module mypkg.nightly", "module mypkg.nightly"),
        ("python -", None),
        ("uv run python -m mypkg.nightly", "module mypkg.nightly"),
        ("uv run -m mypkg.nightly", "module mypkg.nightly"),
        ("uv run --module mypkg.nightly", "module mypkg.nightly"),
        ("uv run --module pytest tests", "pytest tests"),
        ("uv --quiet run python -m mypkg.nightly", "module mypkg.nightly"),
        ("uv --project . run python -m mypkg.nightly", "module mypkg.nightly"),
        ("uv run --frozen --extra dev pytest tests/test_a.py", "pytest tests/test_a.py"),
        ("uv run --with pytest --with-requirements r.txt pytest tests", "pytest tests"),
        ("uv run --isolated -p 3.12 scripts/run.py", "script scripts/run.py"),
        ("uv run --python=3.12 -- python -m mypkg.nightly", "module mypkg.nightly"),
        ("uv run -q coverage run -m mypkg.nightly", "module mypkg.nightly"),
        ("uv run --script scripts/run.py", "script scripts/run.py"),
        ("uv run -s scripts/run.py", "script scripts/run.py"),
        ("uv run timeout 60 python -m mypkg.nightly", "module mypkg.nightly"),
        ("git status", None),
    ],
)
def test_what_a_command_starts(command: str, started: "Optional[str]") -> None:
    assert shell_call(_command(command)[0]) is None
    assert _started(command) == started


@pytest.mark.parametrize(
    ("command", "text", "path", "args"),
    [
        ("bash -c 'python -m a'", "python -m a", "", ()),
        ("uv run bash -c 'python -m a'", "python -m a", "", ()),
        ('bash -euo pipefail -c "python -m $1" name a b', "python -m $1", "", ("a", "b")),
        ("sh -ec 'a; b'", "a; b", "", ()),
        ("bash -eo pipefail scripts/x.sh a b", None, "scripts/x.sh", ("a", "b")),
        ("bash --norc --rcfile rc scripts/x.sh", None, "scripts/x.sh", ()),
        ("./scripts/x.sh a", None, "./scripts/x.sh", ("a",)),
        ("bash <<EOF\npython -m a\nEOF", "python -m a", "", ()),
        ("bash -s a <<EOF\npython -m $1\nEOF", "python -m $1", "", ("a",)),
    ],
)
def test_a_script_for_another_shell(command: str, text: "Optional[str]", path: str, args: "tuple[str, ...]") -> None:
    call = shell_call(*_command(command))
    assert call is not None and not call.same_shell
    assert (None if call.text is None else shown(call.text), call.path, call.args) == (text, path, args)


@pytest.mark.parametrize(
    ("command", "text", "path"),
    [("source .venv/bin/activate", None, ".venv/bin/activate"), (". scripts/env.sh", None, "scripts/env.sh"), ('eval "python -m a" b', "python -m a b", "")],
)
def test_a_script_that_runs_in_the_same_shell(command: str, text: "Optional[str]", path: str) -> None:
    call = shell_call(*_command(command))
    assert call is not None and call.same_shell and (call.text, call.path) == (text, path)


@pytest.mark.parametrize("command", ["bash", "source", "git status", "bash --version", "shellcheck x.sh"])
def test_what_hands_no_script_to_a_shell(command: str) -> None:
    assert shell_call(*_command(command)) is None


def test_the_variables_that_env_sets_come_with_the_command() -> None:
    words = ["timeout", "-k", "5", "60", "env", "-u", "C", "A=1", "B=2 3", "python", "x.py", "D=4"]
    assert unwrapped(words) == (["python", "x.py", "D=4"], {"A": "1", "B": "2 3"})
    assert unwrapped(["sudo", "-E", "A=1", "nice", "python"]) == (["python"], {"A": "1"})


def test_the_code_on_the_standard_input_is_what_python_starts() -> None:
    assert start_of(["python"], "import a") == start_of(["python", "-"], "import a") == Start("code", "import a")
    assert start_of(["python", "-", "x"], "import a") == Start("code", "import a", ("x",))
    assert start_of(["python", "x.py"], "text") == Start("script", "x.py")
    assert start_of(["python"]) is None


@pytest.mark.parametrize(
    ("command", "call"),
    [
        ("uv sync --frozen --extra=dev --extra signal", UvCall("sync", (("--frozen", ""), ("--extra", "dev"), ("--extra", "signal")), ())),
        (
            "uv --quiet --project . run -p3.12 --with a,b x --extra y",
            UvCall("run", (("--quiet", ""), ("--project", "."), ("-p", "3.12"), ("--with", "a,b")), ("x", "--extra", "y")),
        ),
        ("uv pip install -e .", UvCall("pip install", (), ("-e", "."))),
        ("uv tool run ruff", UvCall("tool run", (), ("ruff",))),
        ("uv export --script x.py -o out.txt", UvCall("export", (("--script", "x.py"), ("-o", "out.txt")), ())),
        ("uv run --script x.py", UvCall("run", (("--script", ""),), ("x.py",))),
        ("uv --version", None),
    ],
)
def test_the_parts_of_a_uv_command_line(command: str, call: "Optional[UvCall]") -> None:
    assert uv_call(command.split()) == call


def test_the_options_of_a_uv_command_by_name() -> None:
    call = uv_call("uv --offline sync --extra a --extra=b --all-groups".split())
    assert call is not None and call.has("--all-groups", "--all-extras") and call.has("--offline") and not call.has("--dev")
    assert call.values("--extra") == ["a", "b"] and call.values("--group") == []
