"""A folder is listed from the listing of the folder around it, and that gives what a listing of its own gives."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from py_ci_shared._core import corpus
from py_ci_shared._core.corpus import iter_files, listings_shared
from py_ci_shared._core.scan import corpora_shared, corpus_pairs


def _git(folder: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    names = "src/pkg/a.py src/pkg/build/b.py src/pkg/deep/c.py src/pkg-x/d.py tests/t.py ignored/e.py data/kept.py data/left.py build/f.py clone/g.py".split()
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"x = 1\n")
    _git(root, "init", "-q")
    _git(root / "clone", "init", "-q")
    (root / ".gitignore").write_bytes(b"ignored/\ndata/left.py\n")
    _git(root, "add", "-f", "src/pkg", "data/kept.py", "build/f.py")
    return root


_FOLDERS = ["", "src", "src/pkg", "src/pkg/build", "src/pkg/deep", "src/pkg-x", "tests", "ignored", "data", "build", "clone"]


@pytest.mark.parametrize("use_git", [None, False])
@pytest.mark.parametrize("order", [_FOLDERS, _FOLDERS[::-1]], ids=["outer-first", "inner-first"])
def test_a_folder_holds_the_same_files_whichever_listing_they_come_from(repo: Path, use_git, order: "list[str]") -> None:
    alone = {name: iter_files(repo / name, use_git=use_git) for name in order}
    with listings_shared():
        shared = {name: iter_files(repo / name, use_git=use_git) for name in order}
    assert shared == alone
    assert [path.name for path in alone["src/pkg"]] == ["a.py", "b.py", "c.py"] or use_git is False


def test_git_lists_a_repository_once_for_all_of_its_folders(repo: Path, monkeypatch) -> None:
    asked: "list[tuple[Path, bool]]" = []
    real = corpus._ls_files
    monkeypatch.setattr(corpus, "_ls_files", lambda root, args, **options: (asked.append((root, "--others" in args)), real(root, args, **options))[1])
    with listings_shared():
        for folder, patterns in (("src", ("*.py",)), ("src/pkg", ("*.txt", "*.py")), ("tests", ("*.py",)), ("", ("t*.py",))):
            assert iter_files(repo / folder, patterns)
    assert asked == [(repo, True), (repo, False)]  # what there is, and which of it is tracked: a tracked build/ is a real package


def test_a_pattern_with_a_folder_is_held_against_the_path_below_the_root_that_was_given(repo: Path) -> None:
    with listings_shared():
        assert [path.name for path in iter_files(repo, ("src/pkg/*.py",))] == ["a.py", "b.py", "c.py"]
        assert iter_files(repo / "src", ("src/pkg/*.py",)) == []


def test_a_list_of_folders_is_in_the_order_of_paths_and_names_a_file_once(repo: Path) -> None:
    options = dict(rel_root=repo, patterns=("*.py",), exclude=(), include_untracked=True, use_git=None, include_stubs=False)
    entries = [repo / "tests", repo / "src", repo / "src" / "pkg", repo / "src" / "pkg" / ".." / "pkg" / "a.py"]
    with corpora_shared():
        paths = [path for path, _ in corpus_pairs(entries, **options)[0]]  # type: ignore[arg-type]
    assert paths == sorted(paths)
    assert [path.name for path in paths] == ["a.py", "b.py", "c.py", "d.py", "t.py"]
