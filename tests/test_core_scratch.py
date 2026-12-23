"""``_core.scratch``: the folders of a run go with it, those of a killed run go at the next one, and a copy never copies itself."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile

import pytest

from py_ci_shared._core.scratch import copy_tree, remove_tree, scratch_dir


@pytest.fixture
def temp(tmp_path, monkeypatch):
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def _left_behind(folder, owner: str):
    folder.mkdir()
    (folder / "repo").mkdir()
    (folder / "repo" / ".env").write_text("PASSWORD=hunter2\n", encoding="utf-8")
    if owner:
        (folder / "owner.pid").write_text(owner, encoding="ascii")
    return folder


def _dead_process() -> int:
    proc = subprocess.Popen([sys.executable, "-c", ""])
    proc.wait()
    return proc.pid


def test_the_folder_goes_at_the_end_also_after_an_error(temp):
    with scratch_dir("sweep_") as folder:
        assert folder.parent == temp and folder.name.startswith("sweep_")
        (folder / "x").write_text("x", encoding="utf-8")
    assert not folder.exists()
    with pytest.raises(ZeroDivisionError), scratch_dir("sweep_") as folder:
        raise ZeroDivisionError
    assert os.listdir(temp) == []


def test_what_a_killed_run_left_goes_at_the_next_start(temp):
    """A killed mutation sweep left a whole copy of the repository in the temporary folder, its ``.env`` included, and nothing ever removed it."""
    dead = _left_behind(temp / "sweep_dead", f"{_dead_process()} 1000.0")
    reused = _left_behind(temp / "sweep_reused", f"{os.getpid()} 1000.0")
    with scratch_dir("sweep_"):
        assert not dead.exists()
        assert not reused.exists(), "the number belongs to another process by now"


def test_a_folder_that_is_not_surely_left_over_stays(temp):
    with scratch_dir("sweep_") as running:
        kept = [
            _left_behind(temp / "sweep_unknown", ""),
            _left_behind(temp / "sweep_garbled", "no number"),
            _left_behind(temp / "other_dead", f"{_dead_process()} 1000.0"),
        ]
        with scratch_dir("sweep_"):
            assert running.is_dir() and all(folder.is_dir() for folder in kept)


def test_a_folder_that_cannot_be_removed_is_named(tmp_path, monkeypatch):
    from py_ci_shared._core import scratch

    def busy(path, **_kwargs):
        raise_error = _kwargs.get("onexc") or _kwargs["onerror"]
        raise_error(lambda _name: (_ for _ in ()).throw(PermissionError("in use")), str(path), None)

    folder = tmp_path / "held"
    folder.mkdir()
    monkeypatch.setattr(scratch.shutil, "rmtree", busy)
    monkeypatch.setattr(scratch.time, "sleep", lambda _s: None)
    with pytest.warns(UserWarning, match="could not remove the scratch folder .*held.*in use"):
        remove_tree(folder)


def test_a_copy_inside_its_source_does_not_copy_itself(tmp_path):
    """With the temporary folder in the checkout a copy went into itself until the recursion limit."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    target = repo / ".tmp" / "sweep_1" / "repo"
    target.mkdir(parents=True)
    (target.parent / "owner.pid").write_text("1", encoding="ascii")
    copy_tree(repo, target)
    files = sorted(path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file())
    assert files == [".tmp/sweep_1/owner.pid", "pkg/mod.py"]


def test_the_names_to_leave_out_are_left_out(tmp_path):
    import shutil

    repo = tmp_path / "repo"
    for name in ("a.py", "a.pyc", "build/x.py"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("", encoding="utf-8")
    copy_tree(repo, tmp_path / "out", ignore=shutil.ignore_patterns("*.pyc", "build"))
    copy_tree(repo, repo / "out", ignore=shutil.ignore_patterns("*.pyc", "build"))
    assert os.listdir(tmp_path / "out") == os.listdir(repo / "out") == ["a.py"]
