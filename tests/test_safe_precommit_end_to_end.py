"""``safe_precommit`` under a real ``git commit`` and ``git push``: what git makes of the exit code, which a test of the context manager cannot see.

The hook of the repository plays the other session: ``OTHER_SESSION`` tells it what to do while the hooks run.
"""

from __future__ import annotations

import os
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from py_ci_shared import install_safe_hook
from py_ci_shared._core.git import git_env
from py_ci_shared.safe_precommit import UNRESTORED_DIR

pytest.importorskip("pre_commit")

SRC = Path(__file__).resolve().parents[1] / "src"
_BASE = "".join(f"line {number}\n" for number in range(1, 31))
_CONFIG = f"""\
default_install_hook_types: [pre-commit, pre-push]
repos:
  - repo: local
    hooks:
      - id: gate
        name: gate
        entry: '"{Path(sys.executable).as_posix()}" other_session.py'
        language: system
        pass_filenames: false
        always_run: true
"""
_OTHER_SESSION = '''\
import os, pathlib, socket, subprocess

act, _, port = os.environ.get("OTHER_SESSION", "").partition(":")
env = {key: value for key, value in os.environ.items() if key not in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE", "GIT_PREFIX")}


def git(*args):
    subprocess.run(["git", "-c", "core.hooksPath=none", *args], env=env, check=True)


def edit(name, line, text):
    path = pathlib.Path(name)
    path.write_bytes(path.read_bytes().replace(f"line {line}\\n".encode(), f"{text}\\n".encode()))


if act == "save":
    edit("clean.py", 20, "OTHER in clean")
    edit("dirty.py", 20, "OTHER in dirty")
elif act in ("stage", "commit"):
    edit("dirty.py", 10, "OTHER in dirty")
    git("add", "dirty.py")
    if act == "commit":
        git("commit", "-q", "-m", "other session", "--only", "dirty.py")
elif act == "wait":
    with socket.create_connection(("127.0.0.1", int(port)), timeout=60) as connection:
        connection.recv(1)
'''


def _run(*args: str, cwd: Path, act: str = "") -> "subprocess.CompletedProcess[str]":
    return subprocess.run(args, cwd=cwd, env=_env(cwd, act), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", check=False)


def _env(repo: Path, act: str) -> "dict[str, str]":
    return {**git_env(), "PRE_COMMIT_HOME": str(repo.parent / "pre-commit-home"), "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8", "OTHER_SESSION": act}


def _git(repo: Path, *args: str) -> str:
    done = _run("git", *args, cwd=repo)
    assert done.returncode == 0, done.stdout
    return done.stdout


@pytest.fixture(scope="module")
def template(tmp_path_factory) -> Path:
    """A clone set up as the README says: ``pre-commit install``, then ``install_safe_hook``."""
    repo = tmp_path_factory.mktemp("template") / "repo"
    repo.mkdir()
    files = {"staged.py": _BASE, "dirty.py": _BASE, "clean.py": _BASE, "other_session.py": _OTHER_SESSION, ".pre-commit-config.yaml": _CONFIG}
    for name, text in files.items():
        (repo / name).write_bytes(text.encode("utf-8"))
    _git(repo, "init", "-q")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    done = _run(sys.executable, "-m", "pre_commit", "install", cwd=repo)
    assert done.returncode == 0, done.stdout
    before = Path.cwd()
    os.chdir(repo)
    try:
        assert install_safe_hook.main([]) == 0
    finally:
        os.chdir(before)
    return repo


@pytest.fixture
def repo(template: Path, tmp_path: Path) -> Path:
    """My staged change in ``staged.py``, and an unstaged one of somebody in ``dirty.py``."""
    copy = Path(shutil.copytree(template, tmp_path / "repo"))
    _edit(copy / "staged.py", 3, "MY CHANGE")
    _git(copy, "add", "staged.py")
    _edit(copy / "dirty.py", 10, "UNSTAGED")
    return copy


def _edit(path: Path, line: int, text: str) -> None:
    path.write_bytes(path.read_bytes().replace(f"line {line}\n".encode(), f"{text}\n".encode()))


def _subject(repo: Path) -> str:
    return _git(repo, "log", "-1", "--format=%s").strip()


def _kept(repo: Path) -> bytes:
    """The patch with the changes that are not in the working tree."""
    (patch,) = [path for path in (repo / ".git" / UNRESTORED_DIR).glob("patch*") if path.is_file()]
    return patch.read_bytes()


def test_a_commit_goes_through_and_the_unstaged_change_is_where_it_was(repo: Path) -> None:
    done = _run("git", "commit", "-m", "mine", cwd=repo)
    assert done.returncode == 0, done.stdout
    assert _git(repo, "show", "--name-only", "--format=%s", "HEAD").split() == ["mine", "staged.py"]
    assert (repo / "dirty.py").read_bytes() == _BASE.replace("line 10\n", "UNSTAGED\n").encode()
    assert not (repo / ".git" / UNRESTORED_DIR).exists()


def test_what_another_session_saves_during_the_hooks_is_still_there_afterwards(repo: Path) -> None:
    """pre-commit calls it a change by the hook and refuses the commit, as ever; it must not cost the change."""
    done = _run("git", "commit", "-m", "mine", cwd=repo, act="save")
    assert done.returncode == 1 and "files were modified by this hook" in done.stdout, done.stdout
    assert (repo / "clean.py").read_bytes() == _BASE.replace("line 20\n", "OTHER in clean\n").encode()
    assert (repo / "dirty.py").read_bytes() == _BASE.replace("line 20\n", "OTHER in dirty\n").replace("line 10\n", "UNSTAGED\n").encode()


def test_a_commit_that_another_session_overtook_says_so_and_keeps_the_change(repo: Path) -> None:
    """git refuses such a commit (``cannot lock ref 'HEAD'``) after the wrapper had announced that it was proceeding with it."""
    done = _run("git", "commit", "-m", "mine", cwd=repo, act="commit")
    assert done.returncode != 0 and _subject(repo) == "other session"
    assert "another session moved HEAD" in done.stdout and "commit again" in done.stdout and "Proceeding" not in done.stdout
    assert "UNSTAGED CHANGES WERE NOT RESTORED" in done.stdout and b"+UNSTAGED\n" in _kept(repo)
    assert b"OTHER in dirty\n" in (repo / "dirty.py").read_bytes()
    assert _git(repo, "diff", "--cached", "--name-only").split() == ["staged.py"]
    again = _run("git", "commit", "-m", "mine", cwd=repo)
    assert again.returncode == 0 and _subject(repo) == "mine", again.stdout


def test_a_commit_does_not_take_along_a_file_that_no_hook_checked(repo: Path) -> None:
    done = _run("git", "commit", "-m", "mine", cwd=repo, act="stage")
    assert done.returncode != 0 and _subject(repo) == "base", done.stdout
    assert "changes that no hook checked" in done.stdout and "git diff --cached" in done.stdout
    assert b"+UNSTAGED\n" in _kept(repo)


def test_a_push_whose_hooks_passed_goes_through(repo: Path, tmp_path: Path) -> None:
    """The commit of another session is no business of a push; plain pre-commit ends it with an error, and the installer left ``pre-push`` to it."""
    remote = str(tmp_path / "remote.git")
    _git(tmp_path, "init", "-q", "--bare", "remote.git")
    _git(repo, "-c", "core.hooksPath=none", "push", "-q", remote, "HEAD:refs/heads/main")  # the first push of a root commit checks all files and stashes nothing
    _git(repo, "-c", "core.hooksPath=none", "commit", "-q", "-m", "mine")
    mine = _git(repo, "rev-parse", "HEAD").strip()
    done = _run("git", "push", remote, f"{mine}:refs/heads/main", cwd=repo, act="commit")
    assert done.returncode == 0, done.stdout
    assert _git(tmp_path / "remote.git", "rev-parse", "main").strip() == mine
    assert "UNSTAGED CHANGES WERE NOT RESTORED" in done.stdout and b"+UNSTAGED\n" in _kept(repo)


def test_the_commit_after_a_killed_run_names_what_is_missing(repo: Path) -> None:
    """The timeout of a tool kills a run in the middle: every unstaged change was gone, and no later run said a word."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(60)
        command = [sys.executable, "-m", "py_ci_shared.safe_precommit", "run"]
        run = subprocess.Popen(command, cwd=repo, env=_env(repo, f"wait:{server.getsockname()[1]}"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            connection, _ = server.accept()  # the hook is at work
        finally:
            run.kill()
            run.wait()
        connection.close()
    assert (repo / "dirty.py").read_bytes() == _BASE.encode()

    done = _run("git", "commit", "-m", "mine", cwd=repo)
    assert done.returncode == 0 and "A RUN THAT WAS STOPPED LEFT UNSTAGED CHANGES OUT" in done.stdout and "\n  dirty.py\n" in done.stdout, done.stdout
    (command,) = [shlex.split(line) for line in done.stdout.splitlines() if " --restore " in line]
    restored = _run(*command, cwd=repo)
    assert restored.returncode == 0 and "1 of 1 file(s)" in restored.stdout, restored.stdout
    assert (repo / "dirty.py").read_bytes() == _BASE.replace("line 10\n", "UNSTAGED\n").encode()
    assert _git(repo, "status", "--porcelain").splitlines() == [" M dirty.py"]

    _edit(repo / "staged.py", 5, "MY NEXT CHANGE")
    _git(repo, "add", "staged.py")
    done = _run("git", "commit", "-m", "next", cwd=repo)
    assert done.returncode == 0 and "STOPPED" not in done.stdout and not (repo / ".git" / UNRESTORED_DIR).exists(), done.stdout


def test_a_commit_of_the_whole_tree_waits_for_the_run_that_has_changes_out(repo: Path) -> None:
    """``git commit -a`` had read the tree while ``dirty.py`` stood there without its change, so it left the change out of the commit without a word."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(60)
        command = [sys.executable, "-m", "py_ci_shared.safe_precommit", "run"]
        first = subprocess.Popen(command, cwd=repo, env=_env(repo, f"wait:{server.getsockname()[1]}"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        connection, _ = server.accept()  # its hook is at work
        with connection:
            commit = ["git", "commit", "-a", "-m", "all"]
            second = subprocess.Popen(commit, cwd=repo, env=_env(repo, ""), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
            assert second.stdout is not None
            said = next((line for line in second.stdout if "Waiting for it" in line), "it did not wait")
    assert first.wait(60) == 0
    refusal = second.communicate(timeout=60)[0]
    assert f"pid {first.pid}" in said and "dirty.py" in said, said + refusal
    assert second.returncode != 0 and _subject(repo) == "base" and "Commit again when that run is done" in refusal, refusal
    assert (repo / "dirty.py").read_bytes() == _BASE.replace("line 10\n", "UNSTAGED\n").encode()

    again = _run("git", "commit", "-a", "-m", "all", cwd=repo)
    assert again.returncode == 0 and _git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["dirty.py", "staged.py"], again.stdout
