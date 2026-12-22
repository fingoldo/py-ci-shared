"""Behavioral tests for the stash-restore race patch (py_ci_shared.safe_precommit).

Exercises the patched context manager directly against a real git repo, simulating the exact
race: unstaged changes get stashed, something ELSE (a concurrent session) mutates the same file
before the restore, so the restore-patch no longer applies. Unpatched pre_commit raises and would
abort the whole commit; the patched version must instead warn and let the `with` block exit
cleanly, leaving the patch file on disk untouched.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from py_ci_shared._core.git import git_env

pytest.importorskip("pre_commit")

REPO_ROOT = Path(__file__).resolve().parents[1]


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=git_env()).stdout


_BASE = "line_a\nline_b\nline_c\nline_d\nline_e\nline_f\nline_g\nline_h\n"


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    (repo / "tracked.py").write_text(_BASE)
    _git("add", "tracked.py", cwd=repo)
    _git("commit", "-q", "-m", "init", cwd=repo)
    return repo


def _unstaged_edit(repo: Path) -> None:
    """Modify line_d in place -- a real replacement (not a pure insertion), so a concurrent
    replacement of the SAME line makes the stashed patch's context genuinely stop matching."""
    text = _BASE.replace("line_d\n", "line_d_UNSTAGED_EDIT\n")
    (repo / "tracked.py").write_text(text)


def _concurrent_commit(repo: Path) -> None:
    """A DIFFERENT session's own commit landing on the SAME line while ours is stashed. This is
    the real production race: pre-commit's rollback-and-retry (`git checkout -- .`) successfully
    handles a mere WORKING-TREE conflict (it discards whatever's there and reapplies against clean
    HEAD) -- what it cannot handle is HEAD itself moving forward, because the stashed patch's
    context was computed against the OLD HEAD blob and no longer matches the NEW one."""
    text = _BASE.replace("line_d\n", "line_d_CONCURRENT_SESSION_COMMIT\n")
    (repo / "tracked.py").write_text(text)
    _git("commit", "-q", "-a", "-m", "concurrent session's own commit", cwd=repo)


def test_patch_stash_restore_survives_a_conflicting_concurrent_edit(tmp_path, monkeypatch):
    """Simulate the exact race: stash unstaged changes, mutate the file underneath (as a
    concurrent session would), then verify the patched restore does not raise.

    Applies the patch via ``monkeypatch.setattr`` (not the real ``patch_stash_restore()``, which
    mutates the shared ``pre_commit.staged_files_only`` module attribute directly and would leak
    across tests since nothing else undoes it) so pytest reverts it automatically on teardown --
    otherwise this test's patch would still be active in whichever OTHER test runs next under
    pytest-randomly's randomized ordering, corrupting e.g. the unpatched-control test below.
    """
    import pre_commit.staged_files_only as sfo

    from py_ci_shared.safe_precommit import _patched_unstaged_changes_cleared

    monkeypatch.setattr(sfo, "_unstaged_changes_cleared", _patched_unstaged_changes_cleared(sfo))

    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)

    # tracked.py is already at HEAD's _BASE content (nothing staged beyond init) -- the unstaged
    # edit below is what staged_files_only stashes and later tries to restore.
    _unstaged_edit(repo)

    patch_dir = repo / ".git" / "pc_patches"
    with sfo.staged_files_only(str(patch_dir)):
        # Inside the context, the working tree matches HEAD (unstaged edit stashed away).
        # Simulate a concurrent session editing the SAME line so the later patch-reapply
        # genuinely conflicts (context mismatch), not just an unrelated independent hunk.
        _concurrent_commit(repo)
    # No exception means the patched tail caught the un-restorable conflict and warned instead
    # of raising -- this is the whole point of the patch.

    # The concurrent edit must survive (we never silently discard it either).
    assert "line_d_CONCURRENT_SESSION_COMMIT" in (repo / "tracked.py").read_text()
    # The original unstaged edit must be preserved on disk as a patch file, not silently dropped.
    patches = list(patch_dir.glob("patch*"))
    assert patches, "the stashed-but-unrestorable patch file must be preserved, never deleted"
    assert "line_d_UNSTAGED_EDIT" in patches[0].read_text()


def test_unpatched_pre_commit_would_raise_on_the_same_race(tmp_path, monkeypatch):
    """Control: without the patch, pre_commit's own staged_files_only raises on this exact race
    (pins that the scenario above is a real bug in upstream pre-commit, not a strawman)."""
    import pre_commit.staged_files_only as sfo
    from pre_commit.util import CalledProcessError

    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    _unstaged_edit(repo)

    patch_dir = repo / ".git" / "pc_patches"
    with pytest.raises(CalledProcessError):
        with sfo.staged_files_only(str(patch_dir)):
            _concurrent_commit(repo)


def test_patch_stash_restore_is_a_noop_when_pre_commit_missing(monkeypatch):
    """patch_stash_restore() must degrade gracefully (return False, never raise) if pre_commit
    isn't importable -- py-ci-shared is deliberately dependency-free."""
    from py_ci_shared import safe_precommit

    monkeypatch.setitem(sys.modules, "pre_commit.staged_files_only", None)
    monkeypatch.delitem(sys.modules, "pre_commit.staged_files_only", raising=False)
    import builtins

    real_import = builtins.__import__

    def _blocked_import(name, *a, **kw):
        if name == "pre_commit.staged_files_only" or name.startswith("pre_commit"):
            raise ImportError("simulated: pre-commit not installed")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", _blocked_import)
    assert safe_precommit.patch_stash_restore() is False


def test_a_failed_restore_is_loud_and_keeps_a_copy_under_the_git_dir(tmp_path, monkeypatch, caplog, capsys):
    """The unrestored edits must not live only in pre-commit's cache dir, and the report must not be a quiet warning."""
    import logging

    import pre_commit.staged_files_only as sfo

    from py_ci_shared.safe_precommit import UNRESTORED_DIR, _patched_unstaged_changes_cleared

    monkeypatch.setattr(sfo, "_unstaged_changes_cleared", _patched_unstaged_changes_cleared(sfo))
    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    _unstaged_edit(repo)
    patch_dir = tmp_path / "cache" / "patches"
    with caplog.at_level(logging.INFO, logger="pre_commit"):
        with sfo.staged_files_only(str(patch_dir)):
            _concurrent_commit(repo)
    kept = list((repo / ".git" / UNRESTORED_DIR).glob("patch*"))
    assert len(kept) == 1 and "line_d_UNSTAGED_EDIT" in kept[0].read_text()
    assert any(r.levelno == logging.ERROR and "Could not restore" in r.getMessage() for r in caplog.records)
    err = capsys.readouterr().err
    assert "UNSTAGED CHANGES WERE NOT RESTORED" in err and "git apply" in err and kept[0].name in err


def test_a_clean_restore_keeps_no_copy_and_prints_nothing(tmp_path, monkeypatch, capsys):
    import pre_commit.staged_files_only as sfo

    from py_ci_shared.safe_precommit import UNRESTORED_DIR, _patched_unstaged_changes_cleared

    monkeypatch.setattr(sfo, "_unstaged_changes_cleared", _patched_unstaged_changes_cleared(sfo))
    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    _unstaged_edit(repo)
    with sfo.staged_files_only(str(tmp_path / "cache")):
        pass
    assert "line_d_UNSTAGED_EDIT" in (repo / "tracked.py").read_text()
    assert not (repo / ".git" / UNRESTORED_DIR).exists()
    assert "NOT RESTORED" not in capsys.readouterr().err


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _repo_of(tmp_path: Path, files: "dict[str, str]") -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    _git("config", "core.autocrlf", "false", cwd=repo)
    for name, text in files.items():
        _write(repo / name, text)
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "init", cwd=repo)
    return repo


@pytest.fixture
def stash(tmp_path, monkeypatch):
    """``stash(repo)`` is pre-commit's own stash-and-restore around the hooks, with the patched restore in it."""
    import pre_commit.staged_files_only as sfo

    from py_ci_shared.safe_precommit import _patched_unstaged_changes_cleared

    monkeypatch.setattr(sfo, "_unstaged_changes_cleared", _patched_unstaged_changes_cleared(sfo))

    def enter(repo: Path):
        monkeypatch.chdir(repo)
        return sfo.staged_files_only(str(tmp_path / "cache"))

    return enter


def _kept(repo: Path, name: str) -> "list[bytes]":
    """The copies of *name* that were made before it was put back to its stashed version."""
    from py_ci_shared.safe_precommit import UNRESTORED_DIR

    return [(folder / name).read_bytes() for folder in sorted((repo / ".git" / UNRESTORED_DIR).glob("patch*-replaced"))]


def test_an_edit_saved_while_the_hooks_run_is_kept(tmp_path, stash, capsys):
    """Another session saves two files during the hooks: one the stash never touched, and one it did, on the same line."""
    repo = _repo_of(tmp_path, {"mine.txt": _BASE, "other.txt": _BASE})
    _write(repo / "mine.txt", _BASE.replace("line_d", "line_d MINE"))
    with stash(repo):
        assert (repo / "mine.txt").read_text() == _BASE
        _write(repo / "mine.txt", _BASE.replace("line_d", "line_d OTHER SESSION"))
        _write(repo / "other.txt", _BASE + "OTHER SESSION\n")
    assert (repo / "other.txt").read_text() == _BASE + "OTHER SESSION\n"
    assert (repo / "mine.txt").read_text() == _BASE.replace("line_d", "line_d MINE")
    assert _kept(repo, "mine.txt") == [_BASE.replace("line_d", "line_d OTHER SESSION").encode()]
    err = capsys.readouterr().err
    assert "FILES CHANGED WHILE THE HOOKS RAN" in err and "mine.txt" in err and "-replaced" in err
    assert "other.txt" not in err and "NOT RESTORED" not in err


def test_changes_that_do_not_overlap_are_both_kept(tmp_path, stash, capsys):
    """One conflicting file must not cost another one the edit that does fit beside the stashed change."""
    repo = _repo_of(tmp_path, {"clash.txt": _BASE, "fits.txt": _BASE, "quiet.txt": _BASE})
    for name in ("clash.txt", "fits.txt", "quiet.txt"):
        _write(repo / name, _BASE.replace("line_b", "line_b MINE"))
    with stash(repo):
        _write(repo / "clash.txt", _BASE.replace("line_b", "line_b OTHER"))
        _write(repo / "fits.txt", _BASE + "OTHER\n")
    assert (repo / "fits.txt").read_text() == _BASE.replace("line_b", "line_b MINE") + "OTHER\n"
    assert (repo / "quiet.txt").read_text() == _BASE.replace("line_b", "line_b MINE")
    assert (repo / "clash.txt").read_text() == _BASE.replace("line_b", "line_b MINE")
    assert _kept(repo, "clash.txt") == [_BASE.replace("line_b", "line_b OTHER").encode()]
    err = capsys.readouterr().err
    assert "clash.txt" in err and "fits.txt" not in err and "quiet.txt" not in err


def test_a_stashed_deletion_comes_back_over_a_file_written_again(tmp_path, stash):
    repo = _repo_of(tmp_path, {"gone.txt": _BASE})
    (repo / "gone.txt").unlink()
    with stash(repo):
        assert (repo / "gone.txt").exists()
        _write(repo / "gone.txt", "OTHER SESSION\n")
    assert not (repo / "gone.txt").exists()
    assert _kept(repo, "gone.txt") == [b"OTHER SESSION\n"]


def test_a_file_deleted_while_the_hooks_ran_gets_its_stashed_version_back(tmp_path, stash, capsys):
    repo = _repo_of(tmp_path, {"mine.txt": _BASE})
    _write(repo / "mine.txt", _BASE.replace("line_d", "line_d MINE"))
    with stash(repo):
        (repo / "mine.txt").unlink()
    assert (repo / "mine.txt").read_text() == _BASE.replace("line_d", "line_d MINE")
    err = capsys.readouterr().err
    assert "mine.txt" in err and "it had been deleted" in err


def test_what_was_there_stays_when_the_stashed_version_fits_nothing(tmp_path, stash, capsys):
    """The other session committed the same lines: neither the working copy nor the committed version takes the stashed change."""
    repo = _repo_of(tmp_path, {"edited.txt": _BASE, "deleted.txt": _BASE, "fits.txt": _BASE})
    for name in ("edited.txt", "deleted.txt", "fits.txt"):
        _write(repo / name, _BASE.replace("line_d", "line_d MINE"))
    with stash(repo):
        for name in ("edited.txt", "deleted.txt"):
            _write(repo / name, _BASE.replace("line_d", "line_d COMMITTED"))
        _git("commit", "-q", "-a", "-m", "the other session's commit", cwd=repo)
        _write(repo / "edited.txt", "OTHER SESSION, after its commit\n")
        (repo / "deleted.txt").unlink()
    assert (repo / "edited.txt").read_text() == "OTHER SESSION, after its commit\n"
    assert not (repo / "deleted.txt").exists()
    assert (repo / "fits.txt").read_text() == _BASE.replace("line_d", "line_d MINE")
    assert "UNSTAGED CHANGES WERE NOT RESTORED" in capsys.readouterr().err


def test_a_binary_file_changed_on_both_sides_is_kept_and_put_back(tmp_path, stash):
    repo = _repo_of(tmp_path, {"data.bin": "x"})
    (repo / "data.bin").write_bytes(bytes(range(256)))
    _git("commit", "-q", "-a", "-m", "binary", cwd=repo)
    (repo / "data.bin").write_bytes(bytes(range(256)) + b"MINE\0")
    with stash(repo):
        (repo / "data.bin").write_bytes(b"OTHER\0" + bytes(range(256)))
    assert (repo / "data.bin").read_bytes() == bytes(range(256)) + b"MINE\0"
    assert _kept(repo, "data.bin") == [b"OTHER\0" + bytes(range(256))]


@pytest.mark.parametrize("name", ["pages/[id].tsx", "docs/план é.txt", "a b/c{1}.txt", "-dash.txt"])
def test_a_name_that_reads_as_a_pattern_or_an_option_is_restored_like_any_other(tmp_path, stash, name):
    repo = _repo_of(tmp_path, {name: _BASE, "clash.txt": _BASE})
    for each in (name, "clash.txt"):
        _write(repo / each, _BASE.replace("line_d", "line_d MINE"))
    with stash(repo):
        for each in (name, "clash.txt"):
            _write(repo / each, _BASE.replace("line_d", "line_d OTHER"))
    assert (repo / name).read_text() == _BASE.replace("line_d", "line_d MINE")
    assert _kept(repo, name) == [_BASE.replace("line_d", "line_d OTHER").encode()]


def test_a_newer_version_that_cannot_be_copied_is_left_in_place(tmp_path, stash, monkeypatch, capsys):
    from py_ci_shared import safe_precommit

    repo = _repo_of(tmp_path, {"mine.txt": _BASE})
    _write(repo / "mine.txt", _BASE.replace("line_d", "line_d MINE"))
    real_copy = safe_precommit.shutil.copy2

    def refuse(source, target, **kwargs):
        if "-replaced" in str(target):
            raise PermissionError(13, "no room for a copy", str(target))
        return real_copy(source, target, **kwargs)

    monkeypatch.setattr(safe_precommit.shutil, "copy2", refuse)
    with stash(repo):
        _write(repo / "mine.txt", _BASE.replace("line_d", "line_d OTHER"))
    assert (repo / "mine.txt").read_text() == _BASE.replace("line_d", "line_d OTHER")
    assert "UNSTAGED CHANGES WERE NOT RESTORED" in capsys.readouterr().err


def test_a_failing_hook_still_fails_after_a_conflict(tmp_path, stash):
    """The restore decides nothing about the hooks' own verdict."""
    repo = _repo_of(tmp_path, {"mine.txt": _BASE})
    _write(repo / "mine.txt", _BASE.replace("line_d", "line_d MINE"))
    with pytest.raises(RuntimeError, match="the hook failed"):
        with stash(repo):
            _write(repo / "mine.txt", _BASE.replace("line_d", "line_d OTHER"))
            raise RuntimeError("the hook failed")
    assert (repo / "mine.txt").read_text() == _BASE.replace("line_d", "line_d MINE")


def test_the_patch_is_not_applied_when_an_attribute_it_calls_is_missing(monkeypatch):
    import pre_commit.staged_files_only as sfo

    from py_ci_shared import safe_precommit

    original = sfo._unstaged_changes_cleared
    monkeypatch.delattr(sfo, "_CHECKOUT_CMD")
    assert safe_precommit.patch_stash_restore() is False
    assert sfo._unstaged_changes_cleared is original
    assert safe_precommit._verify_patch_target(sfo) == ["_CHECKOUT_CMD"]
