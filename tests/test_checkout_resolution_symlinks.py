"""The resolution probe copies the repository; a symlink in it must stay a link, not turn into the target's files."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from py_ci_shared import checkout_resolution


def test_a_repo_symlink_to_a_directory_outside_the_repo_is_not_copied_as_files(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("private", encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    try:
        os.symlink(outside, repo / "docs", target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create a symlink here ({type(exc).__name__}); needs developer mode or admin on Windows")
    workdir = tmp_path / "work"
    workdir.mkdir()

    checkout_resolution._run_probe_in_a_copy(repo, "pkg", workdir, timeout=120, pytest_args=(), plugin_autoload=False)

    copied = Path(workdir / "copy" / "docs")
    assert copied.is_symlink(), "the link must be copied as a link, not as the target's files"


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    return repo


def test_a_folder_named_copy_that_somebody_else_made_is_not_deleted(tmp_path):
    """``workdir / "copy"`` was removed whatever it was: a thesis in the work folder, or the repository's own ``copy`` when *workdir* is the repository."""
    repo = _repo(tmp_path)
    own = tmp_path / "work" / "copy" / "thesis.txt"
    own.parent.mkdir(parents=True)
    own.write_text("mine", encoding="utf-8")
    with pytest.raises(RuntimeError, match="was not made by this check"):
        checkout_resolution._fresh_copy(repo, tmp_path / "work")
    assert own.read_text(encoding="utf-8") == "mine"


def test_a_work_folder_inside_the_checkout_is_not_copied_into_itself(tmp_path):
    repo = _repo(tmp_path)
    copy = checkout_resolution._fresh_copy(repo, repo / ".tmp")
    assert sorted(path.name for path in copy.iterdir()) == [".copy-made-by-checkout-resolution", ".tmp", "pkg"]
    assert not list((copy / ".tmp").iterdir())
    assert checkout_resolution._fresh_copy(repo, repo / ".tmp") == copy, "its own earlier copy is replaced"


def test_the_probe_is_never_written_through_a_linked_tests_folder(tmp_path):
    repo, real = _repo(tmp_path), tmp_path / "real_tests"
    real.mkdir()
    try:
        os.symlink(real, repo / "tests", target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create a symlink here ({type(exc).__name__}); needs developer mode or admin on Windows")
    tests = checkout_resolution._tests_of(checkout_resolution._fresh_copy(repo, tmp_path / "work"))
    (tests / "probe.py").write_text("", encoding="utf-8")
    assert list(real.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="junctions exist on Windows only")
def test_what_lies_behind_a_junction_is_not_copied(tmp_path):
    """A junction is no symbolic link to Python, so ``symlinks=True`` did not cover it, and the files behind it were copied."""
    import _winapi

    repo, outside = _repo(tmp_path), tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("private", encoding="utf-8")
    for name in ("data", "tests"):
        _winapi.CreateJunction(str(outside), str(repo / name))
    copy = checkout_resolution._fresh_copy(repo, tmp_path / "work")
    (checkout_resolution._tests_of(copy) / "probe.py").write_text("", encoding="utf-8")
    assert not (copy / "data").exists() and [path.name for path in outside.iterdir()] == ["secret.txt"]


@pytest.mark.parametrize("plugin_autoload", [True, False])
def test_the_probe_does_not_get_the_repository_of_a_git_hook(tmp_path, monkeypatch, plugin_autoload):
    import subprocess

    seen = {}

    def run(cmd, **kwargs):
        seen.update(kwargs["env"])
        return subprocess.CompletedProcess(cmd, 0, stdout="RESOLVED: here\n", stderr="")

    monkeypatch.setenv("GIT_DIR", str(tmp_path / "victim" / ".git"))
    monkeypatch.setattr(checkout_resolution.subprocess, "run", run)
    checkout_resolution.resolved_in_a_copy(_repo(tmp_path), "pkg", tmp_path / "work", plugin_autoload=plugin_autoload)
    assert "GIT_DIR" not in seen and seen.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD") == (None if plugin_autoload else "1")


def test_an_earlier_copy_with_a_read_only_file_is_replaced(tmp_path):
    """Windows does not delete such a file. The mark was gone by then, so the next call refused the folder as one of the user's."""
    repo = tmp_path / "repo"
    repo.mkdir()
    locked = repo / "locked.bin"
    locked.write_bytes(b"x")
    locked.chmod(0o444)
    copy = checkout_resolution._fresh_copy(repo, tmp_path / "work")
    assert checkout_resolution._fresh_copy(repo, tmp_path / "work") == copy and (copy / "locked.bin").is_file()
    locked.chmod(0o644)
    (copy / "locked.bin").chmod(0o644)
