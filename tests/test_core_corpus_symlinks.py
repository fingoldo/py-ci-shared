"""A symlink in a corpus is never read as a corpus file: its target may sit outside the checkout."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from py_ci_shared._core import corpus
from py_ci_shared._core.corpus import iter_files


def _link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create a symlink on this machine ({type(exc).__name__}); needs developer mode or admin on Windows")


def test_a_symlink_to_a_file_outside_the_root_is_not_part_of_the_corpus(tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("SECRET = 1\n", encoding="utf-8")
    root = tmp_path / "repo"
    root.mkdir()
    (root / "real.py").write_text("X = 1\n", encoding="utf-8")
    _link(root / "linked.py", outside)

    found = [p.name for p in iter_files(root, ["*.py"], use_git=False)]

    assert found == ["real.py"]


def test_regular_files_are_still_found(tmp_path):
    (tmp_path / "a.py").write_text("A = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("B = 1\n", encoding="utf-8")

    assert [p.name for p in iter_files(tmp_path, ["*.py"], use_git=False)] == ["a.py", "b.py"]


def test_listing_is_sorted_by_posix_relative_path_and_skips_directories_and_missing_files(tmp_path):
    (tmp_path / "z.py").write_text("Z = 1\n", encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "m.py").write_text("M = 1\n", encoding="utf-8")
    (tmp_path / "dir.py").mkdir()

    found = [p.relative_to(tmp_path).as_posix() for p in iter_files(tmp_path, ["*.py"], use_git=False)]

    assert found == ["pkg/m.py", "z.py"]


def test_iter_files_pruned_drops_a_symlink_to_a_file_outside_the_root(tmp_path):
    # iter_files_pruned feeds gates that read every listed file; it must agree with iter_files about symlinks (audit 51-T1).
    from py_ci_shared._core.corpus import iter_files_pruned

    outside = tmp_path / "outside.py"
    outside.write_text("SECRET = 1\n", encoding="utf-8")
    root = tmp_path / "repo"
    root.mkdir()
    (root / "real.py").write_text("X = 1\n", encoding="utf-8")
    _link(root / "linked.py", outside)

    assert [p.name for p in iter_files_pruned(root, [".py"])] == ["real.py"]


@pytest.mark.parametrize("many", [False, True])
def test_a_long_listing_leaves_out_what_a_short_one_does(tmp_path, monkeypatch, many):
    """From fifty files on the folders are listed instead of asking the disk about each file."""
    monkeypatch.setattr(corpus, "_MANY_FILES", 1 if many else 1_000)
    asked: "list[str]" = []
    real = corpus._is_regular_file
    monkeypatch.setattr(corpus, "_is_regular_file", lambda path, root: (asked.append(path.name), real(path, root))[1])
    outside = tmp_path / "outside.py"
    outside.write_text("SECRET = 1\n", encoding="utf-8")
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "folder.py").mkdir()
    for name in ("a.py", "b.py", "pkg/m.py"):
        (root / name).write_text("X = 1\n", encoding="utf-8")
    listed = ["a.py", "b.py", "pkg/m.py", "folder.py", "gone.py", "nowhere/m.py"]  # git also lists what was deleted from the work tree
    if os.name != "nt" or _may_link(tmp_path):
        os.symlink(outside, root / "linked.py")
        listed.append("linked.py")
    monkeypatch.setattr(corpus, "git_listing", lambda *_, **__: listed)

    assert [path.relative_to(root).as_posix() for path in iter_files(root, ["*.py"])] == ["a.py", "b.py", "pkg/m.py"]
    assert sorted(asked) == (["gone.py", "m.py"] if many else sorted(Path(name).name for name in listed))


def _may_link(folder: Path) -> bool:
    try:
        os.symlink(folder / "nothing", folder / "probe")
    except (OSError, NotImplementedError):
        return False
    return True
