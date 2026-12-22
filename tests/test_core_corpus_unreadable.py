"""A directory the corpus cannot list is an error, never a smaller corpus that passes."""

from __future__ import annotations

import errno
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from py_ci_shared._core import CorpusError, git_listing, iter_files
from py_ci_shared._core.corpus import iter_files_pruned
from py_ci_shared._core.git import git_env
from py_ci_shared.code_audit._base import _iter_py_files

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

_EVERYONE = "*S-1-1-0"


def _icacls(directory: Path, *args: str) -> None:
    subprocess.run(["icacls", str(directory), *args], check=True, capture_output=True)


@contextmanager
def _locked(directory: Path) -> Iterator[None]:
    """*directory* cannot be listed while the block runs. Only listing is denied: a full denial on Windows also covers the right to undo it."""
    mode = directory.stat().st_mode
    if sys.platform == "win32":
        _icacls(directory, "/deny", f"{_EVERYONE}:(RD)")
    else:
        directory.chmod(0o300)
    try:
        try:
            os.listdir(directory)
        except PermissionError:
            yield
        else:
            pytest.skip("this user can list every directory")
    finally:
        if sys.platform == "win32":
            _icacls(directory, "/remove:d", _EVERYONE)
        else:
            directory.chmod(mode)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=git_env())


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for rel in ("a.py", "closed/b.py"):
        path = tmp_path / rel
        path.parent.mkdir(exist_ok=True)
        path.write_text("x = 1\n", encoding="utf-8")
    return tmp_path


def _names(files: "list[Path]") -> list[str]:
    return [path.name for path in files]


def test_the_walk_raises_and_names_the_directory(tree):
    assert _names(iter_files(tree, use_git=False)) == ["a.py", "b.py"]  # control: readable, both files are there
    with _locked(tree / "closed"), pytest.raises(CorpusError, match=r"cannot list the directory 'closed'.*add it to \.gitignore"):
        iter_files(tree, use_git=False)
    with _locked(tree / "closed"), pytest.raises(CorpusError, match="cannot list the directory 'closed'"):
        iter_files_pruned(tree, (".py",))


def test_the_walk_of_the_code_audit_raises_too(tree):
    assert _names(list(_iter_py_files(tree, frozenset()))) == ["a.py", "b.py"]
    with _locked(tree / "closed"):
        assert _names(list(_iter_py_files(tree, frozenset({"closed"})))) == ["a.py"]
        with pytest.raises(CorpusError, match="cannot list the directory 'closed'"):
            list(_iter_py_files(tree, frozenset()))


@needs_git
def test_git_mode_raises_although_git_only_warns(tree):
    _git(tree, "init", "-q")
    assert _names(iter_files(tree)) == ["a.py", "b.py"]
    with _locked(tree / "closed"), pytest.raises(CorpusError, match="cannot list the directory 'closed'"):
        iter_files(tree)
    with _locked(tree / "closed"), pytest.raises(CorpusError, match="cannot list the directory 'closed'"):
        git_listing(tree)


@needs_git
def test_a_tracked_file_that_cannot_be_looked_at_raises(tree, monkeypatch):
    """The index lists it, so git says nothing: only the look at the file itself fails. A file that is gone is still no error."""
    _git(tree, "init", "-q")
    _git(tree, "add", "a.py", "closed/b.py")
    real, reason = os.lstat, [PermissionError(errno.EACCES, "Permission denied")]

    def lstat(path, **kwargs):
        if Path(path).name == "b.py":
            raise reason[0]
        return real(path, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    with pytest.raises(CorpusError, match=r"cannot list the directory 'closed'.*Permission denied"):
        iter_files(tree, include_untracked=False)
    reason[0] = FileNotFoundError(errno.ENOENT, "No such file or directory")
    assert _names(iter_files(tree, include_untracked=False)) == ["a.py"]


@needs_git
@pytest.mark.parametrize("use_git", [None, False])
def test_an_excluded_directory_is_not_an_error(tree, use_git):
    _git(tree, "init", "-q")
    with _locked(tree / "closed"):
        assert _names(iter_files(tree, exclude={"closed", ".git"}, use_git=use_git)) == ["a.py"]
        assert _names(iter_files_pruned(tree, (".py",), {"closed", ".git"})) == ["a.py"]


@needs_git
@pytest.mark.parametrize("use_git", [None, False])
def test_a_directory_that_git_ignores_is_not_an_error(tree, use_git):
    """A database volume of another user inside a checkout is no part of the repository."""
    _git(tree, "init", "-q")
    (tree / ".gitignore").write_text("closed/\n", encoding="utf-8")
    with _locked(tree / "closed"):
        assert _names(iter_files(tree, use_git=use_git)) == ["a.py"]
        assert _names(iter_files_pruned(tree, (".py",))) == ["a.py"]


def test_a_directory_that_vanishes_during_the_walk_is_not_an_error(tree, monkeypatch):
    real = os.scandir

    def scandir(path):
        if Path(path).name == "closed":
            raise FileNotFoundError(2, "No such file or directory", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert _names(iter_files(tree, use_git=False)) == ["a.py"]


def test_the_pruned_walk_of_a_file_or_a_missing_root_stays_empty(tree):
    assert iter_files_pruned(tree / "missing") == []
    assert iter_files_pruned(tree / "a.py") == []
