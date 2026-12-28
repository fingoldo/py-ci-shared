"""Every command line of the package refuses an option that it does not know, started the way a user starts it: ``python -m py_ci_shared.<tool>``.

``install_safe_hook`` and ``setup_env`` never read the command line and acted on the machine whatever they were told, a misspelled ``--src-path`` made the warn
hooks skip their scan with exit code 0, and ``pytest_run`` took the option for its output file and ran every test (audit 2026-12-22, 58-U1). The tests of the
tools call ``main([...])``, which none of this shows.
"""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import pytest

from py_ci_shared._core import parse_file
from py_ci_shared._core.shared_helpers import is_main_guard
from py_ci_shared.entry_points_read_argv import find_entry_points_read_argv

pytestmark = pytest.mark.xdist_group("tools_refuse_unknown_options")  # one worker starts the fifty tools, not each of them

SRC = Path(__file__).resolve().parents[1] / "src"
OPTION = "--no-such-option"

#: Tools that do not end with exit code 2, and what they do instead.
OTHERWISE = {
    "_mutation_worker": "internal: takes its orders on stdin from the process that starts it, and ends when there are none",
    "mypy_gate": "hands its arguments on to mypy, which refuses them; the gate then fails with exit code 1 and shows mypy's text",
}


class Run(NamedTuple):
    code: int
    out: str
    err: str
    left_behind: "list[str]"


def _tools() -> "list[str]":
    package = SRC / "py_ci_shared"
    scripts = [path for path in sorted(package.rglob("*.py")) if any(map(is_main_guard, parse_file(path).body))]
    return [".".join(path.relative_to(package).with_suffix("").parts) for path in scripts]


TOOLS = _tools()


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> "dict[str, Run]":
    """Each tool with the option, in an empty repository and with an empty home of its own."""
    deaf = find_entry_points_read_argv(SRC, use_git=False)
    assert not deaf, f"not started, because a command that ignores its arguments would act on this machine: {deaf}"

    def start(tool: str) -> Run:
        repo, home = tmp_path_factory.mktemp("repo"), tmp_path_factory.mktemp("home")
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True, timeout=60)
        env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "PYTHONPATH": str(SRC), "PY_CI_SHARED_SRC_PATH": ""}
        command = [sys.executable, "-m", f"py_ci_shared.{tool}", OPTION]
        done = subprocess.run(command, cwd=repo, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        return Run(done.returncode, done.stdout, done.stderr, sorted(p.name for p in repo.iterdir() if p.name != ".git"))

    tmp_path_factory.getbasetemp()  # made here: the threads below would each try to make it
    with ThreadPoolExecutor(max_workers=3) as pool:
        return dict(zip(TOOLS, pool.map(start, TOOLS)))


def test_the_tools_are_found():
    assert len(TOOLS) >= 45 and {"cli", "pytest_run", "_core.open_audit", "code_audit.cli"} <= set(TOOLS)
    assert set(OTHERWISE) <= set(TOOLS)


@pytest.mark.parametrize("tool", TOOLS)
def test_an_unknown_option_is_a_usage_error(tool, runs):
    run = runs[tool]
    text = run.out + run.err
    assert "Traceback" not in text, text[-2000:]
    assert run.left_behind == [], f"{tool} wrote {run.left_behind}"
    if tool in OTHERWISE:
        assert run.code != 2, f"{tool} refuses the option now; take it out of OTHERWISE"
        return
    assert run.code == 2, f"exit code {run.code}: {text[-2000:]}"
    assert run.err.strip(), "a refusal says what is wrong, on stderr"
