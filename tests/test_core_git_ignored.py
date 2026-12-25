"""Which files git ignores, for a walk that reads the disk by itself (``_core.corpus.git_ignored``)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from py_ci_shared._core import corpus
from py_ci_shared._core.corpus import git_ignored

from _git_repo_helper import make_repo


def _files(root: Path, *names: str) -> Path:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x = 1\n", encoding="utf-8")
    return root


@pytest.fixture
def commands(monkeypatch) -> "list[str]":
    """The git commands that the function starts."""
    started: "list[str]" = []
    real = corpus._git

    def recorded(root, *args, **kwargs):
        started.append(args[0])
        return real(root, *args, **kwargs)

    monkeypatch.setattr(corpus, "_git", recorded)
    return started


def test_patterns_folders_and_names_with_spaces(tmp_path):
    root = make_repo(tmp_path, {".gitignore": "local*.py\nout/\n", "pkg/local_kept.py": "", "pkg/a.py": ""} | {"pkg/deep/.gitignore": "x.py\n"})
    names = ["pkg/a.py", "pkg/new.py", "pkg/local1.py", "pkg/deep/x.py", "pkg/deep/local \u0438\u043c\u044f.py", "out/deep/y.py"]
    _files(root, *names)
    assert git_ignored(root, names) == {"pkg/local1.py", "pkg/deep/x.py", "pkg/deep/local \u0438\u043c\u044f.py", "out/deep/y.py"}
    assert git_ignored(root / "pkg", ["a.py", "local1.py", "deep/x.py"]) == {"local1.py", "deep/x.py"}, "the names are those below the folder asked for"


def test_a_tracked_file_is_not_ignored_whatever_the_patterns_say(tmp_path):
    root = make_repo(tmp_path, {"build/kept.py": "", "a.py": ""})
    _files(root, "build/other.py")
    (root / ".gitignore").write_text("build/\n", encoding="utf-8")
    assert git_ignored(root, ["a.py", "build/kept.py", "build/other.py"]) == {"build/other.py"}
    assert git_ignored(root / "build", ["kept.py", "other.py"]) == {"other.py"}


def test_a_folder_that_is_named_is_read_although_git_ignores_it(tmp_path):
    root = make_repo(tmp_path, {".gitignore": "out/\n", "a.py": ""})
    _files(root, "out/x.py")
    assert git_ignored(root / "out", ["x.py"]) == frozenset()


def test_a_repository_inside_is_not_judged_by_the_patterns_of_the_outer_one(tmp_path):
    root = make_repo(tmp_path, {".gitignore": "local*.py\n", "a.py": ""})
    make_repo(root / "clone", {"sub/local1.py": ""})
    make_repo(root / "module", {"local2.py": ""})
    subprocess.run(["git", "-c", "advice.addEmbeddedRepo=false", "add", "module"], cwd=root, check=True, capture_output=True)  # as a submodule is added
    _files(root, "local3.py")
    assert git_ignored(root, ["clone/sub/local1.py", "module/local2.py", "local3.py"]) == {"local3.py"}


def test_git_is_not_started_outside_a_repository_nor_twice_for_the_same_files(tmp_path, commands):
    plain = _files(tmp_path / "plain", "a.py")
    assert git_ignored(plain, ["a.py"]) == frozenset() and commands == []
    root = make_repo(tmp_path / "repo", {".gitignore": "local*.py\n", "a.py": ""})
    assert git_ignored(root, ["a.py"]) == frozenset() and commands == ["ls-files"], "nothing is asked about tracked files"
    _files(root, "local1.py")
    for _ in range(3):
        assert git_ignored(root, ["a.py", "local1.py"]) == {"local1.py"}
    assert commands == ["ls-files", "ls-files", "check-ignore"]


def test_a_git_that_gives_no_answer_hides_nothing_and_says_so(tmp_path, caplog):
    (tmp_path / ".git").mkdir()
    _files(tmp_path, "a.py")
    assert git_ignored(tmp_path, ["a.py"]) == frozenset()
    assert "does not say which files" in caplog.text and "not a git repository" in caplog.text
