"""Behavioral tests for the stash of unstaged changes in py_ci_shared.safe_precommit.

They enter the patched context manager directly, in a real git repository, and play the hooks or another session inside the `with` block.
`test_safe_precommit_end_to_end.py` has the same through a real `git commit` and `git push`.
"""

from __future__ import annotations

import os
import shlex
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
    # No exception: outside of a commit the hooks' own verdict stands, and the conflict is only reported.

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
    kept = [path for path in (repo / ".git" / UNRESTORED_DIR).glob("patch*") if path.is_file()]
    assert len(kept) == 1 and "line_d_UNSTAGED_EDIT" in kept[0].read_text()
    assert "line_d_UNSTAGED_EDIT" in (kept[0].with_name(f"{kept[0].name}-files") / "tracked.py").read_text(), "the complete file is beside the patch"
    assert any(r.levelno == logging.ERROR and "Could not restore" in r.getMessage() for r in caplog.records)
    err = capsys.readouterr().err
    assert "UNSTAGED CHANGES WERE NOT RESTORED" in err and kept[0].name in err
    assert "py_ci_shared.safe_precommit --restore" in err, "one command brings them back"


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


def _warnings(caplog) -> "list[str]":
    """What pre-commit's own log says at WARNING level, without the line that opens every stash."""
    return [r.getMessage() for r in caplog.records if r.name == "pre_commit" and r.levelname == "WARNING" and r.getMessage() != "Unstaged files detected."]


def _kept(repo: Path, name: str) -> "list[bytes]":
    """The copies of *name* that were made before it was put back to its stashed version."""
    from py_ci_shared.safe_precommit import UNRESTORED_DIR

    return [(folder / name).read_bytes() for folder in sorted((repo / ".git" / UNRESTORED_DIR).glob("patch*-replaced"))]


def test_an_edit_saved_while_the_hooks_run_is_kept(tmp_path, stash, capsys, caplog):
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
    (warning,) = _warnings(caplog)  # one line, no banner: a hook's own fix of a partly staged file ends the same way, on any day
    assert warning.startswith("mine.txt was changed while the hooks ran") and "-replaced" in warning
    assert capsys.readouterr().err == ""


def test_changes_that_do_not_overlap_are_both_kept(tmp_path, stash, caplog):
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
    (warning,) = _warnings(caplog)
    assert warning.startswith("clash.txt ")


def test_a_stashed_deletion_comes_back_over_a_file_written_again(tmp_path, stash):
    repo = _repo_of(tmp_path, {"gone.txt": _BASE})
    (repo / "gone.txt").unlink()
    with stash(repo):
        assert (repo / "gone.txt").exists()
        _write(repo / "gone.txt", "OTHER SESSION\n")
    assert not (repo / "gone.txt").exists()
    assert _kept(repo, "gone.txt") == [b"OTHER SESSION\n"]


def test_a_file_deleted_while_the_hooks_ran_gets_its_stashed_version_back(tmp_path, stash, caplog):
    repo = _repo_of(tmp_path, {"mine.txt": _BASE})
    _write(repo / "mine.txt", _BASE.replace("line_d", "line_d MINE"))
    with stash(repo):
        (repo / "mine.txt").unlink()
    assert (repo / "mine.txt").read_text() == _BASE.replace("line_d", "line_d MINE")
    assert _warnings(caplog) == ["mine.txt was gone; its unstaged version is back."]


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


@pytest.mark.parametrize("error", [PermissionError(13, "held open"), OSError(28, "No space left on device")], ids=["held open", "disk full"])
def test_a_newer_version_that_cannot_be_kept_is_left_in_place(tmp_path, stash, monkeypatch, capsys, error):
    from py_ci_shared import _unstaged_files

    repo = _repo_of(tmp_path, {"mine.txt": _BASE})
    _write(repo / "mine.txt", _BASE.replace("line_d", "line_d MINE"))

    def refuse(real):
        def call(source, target, **kwargs):
            if "-replaced" in str(target):
                raise error
            return real(source, target, **kwargs)

        return call

    monkeypatch.setattr(_unstaged_files, "take_file", refuse(_unstaged_files.take_file))
    monkeypatch.setattr(_unstaged_files.shutil, "copy2", refuse(_unstaged_files.shutil.copy2))
    with stash(repo):
        _write(repo / "mine.txt", _BASE.replace("line_d", "line_d OTHER"))
    monkeypatch.undo()
    assert (repo / "mine.txt").read_text() == _BASE.replace("line_d", "line_d OTHER")
    err = capsys.readouterr().err
    assert "UNSTAGED CHANGES WERE NOT RESTORED" in err
    assert _run_printed(repo, err, monkeypatch) == 1 and _kept(repo, "mine.txt") == []
    assert "line_d OTHER\n" in (repo / "mine.txt").read_text() and "line_d MINE\n" in (repo / "mine.txt").read_text()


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
    monkeypatch.delattr(sfo, "cmd_output")
    assert safe_precommit.patch_stash_restore() is False
    assert sfo._unstaged_changes_cleared is original
    assert safe_precommit._verify_patch_target(sfo) == ["cmd_output"]


@pytest.mark.parametrize("newer", ["line_h", "line_c"])
def test_a_file_that_is_saved_again_with_more_changes_keeps_the_newest_version(tmp_path, stash, caplog, newer):
    """An editor or an agent holds the text in memory and writes all of it: the stashed change is in there already, and one more."""
    repo = _repo_of(tmp_path, {"mine.txt": _BASE})
    _write(repo / "mine.txt", _BASE.replace("line_a", "line_a MINE"))
    with stash(repo):
        _write(repo / "mine.txt", _BASE.replace("line_a", "line_a MINE").replace(newer, f"{newer} NEWER"))
    assert (repo / "mine.txt").read_text() == _BASE.replace("line_a", "line_a MINE").replace(newer, f"{newer} NEWER")
    assert _warnings(caplog) == [] and not (repo / ".git" / "safe-precommit-unrestored").exists()


def test_a_binary_file_that_is_saved_again_as_it_was_is_no_conflict(tmp_path, stash, caplog):
    repo = _repo_of(tmp_path, {"data.bin": "x"})
    (repo / "data.bin").write_bytes(b"\0MINE")
    with stash(repo):
        (repo / "data.bin").write_bytes(b"\0MINE")
    assert (repo / "data.bin").read_bytes() == b"\0MINE" and _warnings(caplog) == []


_ENDINGS = {
    "lf": lambda text: text.encode(),
    "crlf": lambda text: text.replace("\n", "\r\n").encode(),
    "mixed": lambda text: "".join(line + ("\r\n" if i % 2 else "\n") for i, line in enumerate(text.splitlines())).encode(),
}


@pytest.mark.parametrize("autocrlf", ["true", "input", "false"])
@pytest.mark.parametrize("attributes", ["", "* text=auto\n", "*.txt text eol=lf\n"])
def test_an_untouched_file_gets_its_very_bytes_back(tmp_path, stash, autocrlf, attributes):
    """The way through the patch turned CRLF into LF, or LF into CRLF, wherever git converts line endings."""
    pairs = [(blob, work) for blob in _ENDINGS for work in _ENDINGS]
    repo = _repo_of(tmp_path, {"a.py": _BASE})
    for blob, work in pairs:
        (repo / f"{blob}_{work}.txt").write_bytes(_ENDINGS[blob](_BASE))
    _write(repo / ".gitattributes", attributes)
    _git("-c", "core.safecrlf=false", "add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "all line endings", cwd=repo)
    _git("config", "core.autocrlf", autocrlf, cwd=repo)
    before = {}
    for blob, work in pairs:
        before[f"{blob}_{work}.txt"] = _ENDINGS[work](_BASE.replace("line_d", "line_d MINE"))
        (repo / f"{blob}_{work}.txt").write_bytes(before[f"{blob}_{work}.txt"])
    with stash(repo):
        assert not any(b"MINE" in (repo / name).read_bytes() for name in before)
    assert {name: (repo / name).read_bytes() for name in before} == before


@pytest.mark.parametrize("work", ["lf", "crlf"])
def test_both_changes_meet_across_line_endings(tmp_path, stash, caplog, work):
    """git put the file there with LF; the other session changed that version, or saved its own with CRLF."""
    repo = _repo_of(tmp_path, {"mine.txt": _BASE})
    _git("config", "core.autocrlf", "input", cwd=repo)
    (repo / "mine.txt").write_bytes(_ENDINGS["crlf"](_BASE.replace("line_a", "line_a MINE")))
    with stash(repo):
        assert (repo / "mine.txt").read_bytes() == _BASE.encode()
        (repo / "mine.txt").write_bytes(_ENDINGS[work](_BASE.replace("line_h", "line_h OTHER")))
    assert (repo / "mine.txt").read_bytes() == _ENDINGS["crlf"](_BASE.replace("line_a", "line_a MINE").replace("line_h", "line_h OTHER"))
    assert _warnings(caplog) == []


def test_a_change_of_the_line_endings_by_the_other_session_stays(tmp_path, stash):
    repo = _repo_of(tmp_path, {"mine.txt": _BASE})
    _write(repo / "mine.txt", _BASE.replace("line_a", "line_a MINE"))
    with stash(repo):
        (repo / "mine.txt").write_bytes(_ENDINGS["crlf"](_BASE))
    assert (repo / "mine.txt").read_bytes() == _ENDINGS["crlf"](_BASE.replace("line_a", "line_a MINE"))


def test_a_file_too_big_to_hold_in_memory_is_merged_as_it_is(tmp_path, stash, monkeypatch, caplog):
    from py_ci_shared import _unstaged_files

    monkeypatch.setattr(_unstaged_files, "_BIGGEST", 10)
    repo = _repo_of(tmp_path, {"quiet.txt": _BASE, "again.txt": _BASE, "clash.txt": _BASE})
    for name in ("quiet.txt", "again.txt", "clash.txt"):
        _write(repo / name, _BASE.replace("line_d", "line_d MINE"))
    with stash(repo):
        _write(repo / "again.txt", _BASE.replace("line_d", "line_d MINE") + "MORE\n")
        _write(repo / "clash.txt", _BASE.replace("line_d", "line_d OTHER"))
    assert (repo / "quiet.txt").read_text() == (repo / "clash.txt").read_text() == _BASE.replace("line_d", "line_d MINE")
    assert (repo / "again.txt").read_text() == _BASE.replace("line_d", "line_d MINE") + "MORE\n"
    (warning,) = _warnings(caplog)
    assert warning.startswith("clash.txt ")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no executable bit and needs a privilege for links")
def test_the_executable_bit_and_a_link_come_back(tmp_path, stash):
    repo = _repo_of(tmp_path, {"tool.sh": _BASE, "both.sh": _BASE, "data": _BASE})
    (repo / "tool.sh").chmod(0o755)
    _write(repo / "both.sh", _BASE.replace("line_a", "line_a MINE"))
    (repo / "both.sh").chmod(0o755)
    (repo / "data").unlink()
    (repo / "data").symlink_to("tool.sh")
    with stash(repo):
        assert not os.access(repo / "tool.sh", os.X_OK) and not (repo / "data").is_symlink()
        _write(repo / "both.sh", _BASE.replace("line_h", "line_h OTHER"))
    assert os.access(repo / "tool.sh", os.X_OK) and os.access(repo / "both.sh", os.X_OK)
    assert (repo / "both.sh").read_text() == _BASE.replace("line_a", "line_a MINE").replace("line_h", "line_h OTHER")
    assert os.readlink(repo / "data") == "tool.sh"


@pytest.mark.parametrize("place", ["a directory where a file was", "a file where a directory was"])
def test_untracked_content_in_the_way_of_the_checkout_is_not_deleted(tmp_path, stash, place):
    """``git checkout`` clears the way for a tracked path: a directory of untracked files went without a word."""
    from pre_commit.errors import FatalError

    repo = _repo_of(tmp_path, {"data": _BASE, "pkg/sub/a.txt": _BASE, "edited.txt": _BASE})
    _write(repo / "edited.txt", "MINE\n")
    if place.startswith("a directory"):
        (repo / "data").unlink()
        precious = repo / "data" / "precious.txt"
    else:
        import shutil

        shutil.rmtree(repo / "pkg" / "sub")
        precious = repo / "pkg" / "sub"
    _write(precious, "untracked\n")
    with pytest.raises(FatalError, match="data is not what git tracks" if place.startswith("a directory") else "pkg/sub is not what git tracks"):
        with stash(repo):
            raise AssertionError("the hooks must not run")
    assert precious.read_text() == "untracked\n" and (repo / "edited.txt").read_text() == "MINE\n"


@pytest.mark.parametrize("step", ["take_file", "place_file"])
def test_a_run_that_stops_half_way_takes_nothing_away_and_no_hook_runs(tmp_path, stash, monkeypatch, capsys, step):
    """The disk gives up on the second of three files, before it is moved away or before its index version is put there."""
    from pre_commit.errors import FatalError

    from py_ci_shared import _unstaged_files

    names = ("a.txt", "bad.txt", "z.txt")
    repo = _repo_of(tmp_path, dict.fromkeys(names, _BASE))
    for name in names:
        _write(repo / name, _BASE.replace("line_d", f"line_d MINE {name}"))
    real = getattr(_unstaged_files, step)

    def stops(source, target):
        if "bad.txt" in (str(source), str(target)):
            monkeypatch.setattr(_unstaged_files, step, real)
            raise OSError(5, "Input/output error", "bad.txt")
        return real(source, target)

    monkeypatch.setattr(_unstaged_files, step, stops)
    with pytest.raises(FatalError, match=r"(?s)no hook ran.*Input/output error"):
        with stash(repo):
            raise AssertionError("the hooks must not run")
    assert [(repo / name).read_text() for name in names] == [_BASE.replace("line_d", f"line_d MINE {name}") for name in names]
    assert capsys.readouterr().err == "" and not (repo / ".git" / "safe-precommit-unrestored").exists()


def test_a_git_that_cannot_write_the_index_versions_moves_nothing(tmp_path, stash):
    """Another session took one of the files out of the index in this moment."""
    from pre_commit.errors import FatalError

    from py_ci_shared import _unstaged_files

    repo = _repo_of(tmp_path, {"a.txt": _BASE, "b.txt": _BASE})
    for name in ("a.txt", "b.txt"):
        _write(repo / name, _BASE + "MINE\n")
    real = _unstaged_files.Stash._export

    def export(self, names, into, **shield):
        _git("rm", "-q", "--cached", "b.txt", cwd=repo)
        return real(self, names, into, **shield)

    with pytest.MonkeyPatch.context() as patched, pytest.raises(FatalError, match=r"(?s)no hook ran.*b.txt is not in the cache"):
        patched.setattr(_unstaged_files.Stash, "_export", export)
        with stash(repo):
            raise AssertionError("the hooks must not run")
    assert (repo / "a.txt").read_text() == (repo / "b.txt").read_text() == _BASE + "MINE\n"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to replace a file that a program holds open")
def test_a_file_held_open_by_another_program_costs_no_edit(tmp_path, stash, capsys):
    from pre_commit.errors import FatalError

    repo = _repo_of(tmp_path, {"clean.txt": _BASE, "data.csv": _BASE})
    for name in ("clean.txt", "data.csv"):
        _write(repo / name, _BASE + "MINE\n")
    with open(repo / "data.csv", "rb"):
        with pytest.raises(FatalError, match="no hook ran"):
            with stash(repo):
                raise AssertionError("the hooks must not run")
        assert (repo / "clean.txt").read_text() == (repo / "data.csv").read_text() == _BASE + "MINE\n"
    assert capsys.readouterr().err == ""


def test_the_index_moved_so_the_commit_is_refused(tmp_path, monkeypatch, caplog):
    """The conflict used to stop the commit by accident; without it, a file that no hook saw went into HEAD."""
    import pre_commit.staged_files_only as sfo
    from pre_commit.errors import FatalError

    from py_ci_shared.safe_precommit import _patched_unstaged_changes_cleared

    def run(committing: bool, act) -> None:
        with _patched_unstaged_changes_cleared(sfo, committing)(str(tmp_path / "cache")):
            act()

    repo = _repo_of(tmp_path, {"mine.txt": _BASE, "staged.txt": _BASE})
    monkeypatch.chdir(repo)

    def dirty() -> None:
        _write(repo / "mine.txt", _BASE.replace("line_d", "line_d MINE"))

    def stage(text: str = "OTHER") -> None:
        _write(repo / "mine.txt", _BASE.replace("line_d", f"line_d {text}"))
        _git("add", "mine.txt", cwd=repo)

    dirty()
    with pytest.raises(FatalError, match=r"the index was changed while the hooks ran.*no hook checked"):
        run(True, stage)
    _git("reset", "-q", "--hard", cwd=repo)
    dirty()
    run(False, stage)  # a push, or a run by hand: the index is not its business
    _git("reset", "-q", "--hard", cwd=repo)
    dirty()
    with pytest.raises(FatalError, match=r"moved HEAD from \w{10} to \w{10} while the hooks ran, so git refuses this commit"):
        run(True, lambda: _concurrent(repo))
    _git("reset", "-q", "--hard", cwd=repo)
    dirty()
    run(True, lambda: _git("add", "staged.txt", cwd=repo))  # nothing conflicts, nothing is lost: as with plain pre-commit

    class HookError(RuntimeError):
        pass

    def stage_and_fail() -> None:
        stage("AGAIN")
        raise HookError

    with pytest.raises(HookError):  # the hooks' own failure is the one that is reported
        run(True, stage_and_fail)


def _concurrent(repo: Path) -> None:
    _write(repo / "mine.txt", _BASE.replace("line_d", "line_d COMMITTED"))
    _git("commit", "-q", "-a", "-m", "the other session's commit", cwd=repo)


def _run_printed(repo: Path, err: str, monkeypatch) -> int:
    """Run the command of the banner, split as a shell does it, inside the repository. Returns its exit code: 1 where it leaves conflict markers."""
    from py_ci_shared.safe_precommit import main

    (line,) = [line for line in err.splitlines() if "--restore" in line]
    command = shlex.split(line)
    assert command[:3] == [Path(sys.executable).as_posix(), "-m", "py_ci_shared.safe_precommit"]
    monkeypatch.chdir(repo)
    return main(command[3:])


@pytest.mark.parametrize("later", ["", "LATER\n"], ids=["as committed", "edited again after the commit"])
def test_the_printed_command_brings_the_change_back_and_leaves_the_index_alone(tmp_path, stash, monkeypatch, capsys, later):
    """``git apply --3way``, which the banner named once, stages what it restores, and it refuses all files when one of them is not as the index has it."""
    repo = _repo_of(tmp_path, {"mine 1.txt": _BASE, "fits.txt": _BASE})
    for name in ("mine 1.txt", "fits.txt"):
        _write(repo / name, _BASE.replace("line_d", "line_d MINE"))
    with stash(repo):
        _write(repo / "mine 1.txt", _BASE.replace("line_d", "line_d OTHER"))
        _git("commit", "-q", "-a", "-m", "the other session's commit", cwd=repo)
        _write(repo / "mine 1.txt", _BASE.replace("line_d", "line_d OTHER") + later)
    err = capsys.readouterr().err
    assert "UNSTAGED CHANGES WERE NOT RESTORED" in err and "\n  mine 1.txt\n" in err and "fits.txt" not in err
    assert (repo / "fits.txt").read_text() == _BASE.replace("line_d", "line_d MINE")
    (folder,) = (repo / ".git" / "safe-precommit-unrestored").glob("patch*-files")
    assert str(folder) in err and (folder / "mine 1.txt").read_text() == _BASE.replace("line_d", "line_d MINE")
    assert _run_printed(repo, err, monkeypatch) == 1
    text = (repo / "mine 1.txt").read_text()
    assert "line_d MINE\n" in text and "line_d OTHER\n" in text and text.endswith("line_h\n" + later)
    assert _git("diff", "--cached", "--name-only", cwd=repo) == "" and _git("ls-files", "--unmerged", cwd=repo) == ""
    assert not (repo / ".git" / "safe-precommit-unrestored").exists()


def test_a_folder_emptied_while_the_hooks_run_costs_no_change(tmp_path, stash, monkeypatch, capsys):
    """Somebody tidies up in ``.git``. The patch in the cache of pre-commit is still there."""
    import shutil

    repo = _repo_of(tmp_path, {"a.txt": _BASE, "b.txt": _BASE, "gone.txt": _BASE})
    for name in ("a.txt", "b.txt"):
        _write(repo / name, _BASE.replace("line_d", "line_d MINE"))
    (repo / "gone.txt").unlink()
    with stash(repo):
        shutil.rmtree(repo / ".git" / "safe-precommit-unrestored")
        _write(repo / "b.txt", _BASE.replace("line_d", "line_d OTHER"))
    assert (repo / "a.txt").read_text() == _BASE.replace("line_d", "line_d MINE") and not (repo / "gone.txt").exists()
    assert (repo / "b.txt").read_text() == _BASE.replace("line_d", "line_d OTHER")
    err = capsys.readouterr().err
    assert "\n  b.txt\n" in err and "a.txt" not in err
    _write(repo / "b.txt", _BASE)
    assert _run_printed(repo, err, monkeypatch) == 0
    assert (repo / "b.txt").read_text() == _BASE.replace("line_d", "line_d MINE") and _git("diff", "--cached", "--name-only", cwd=repo) == ""


def test_a_deletion_that_the_other_session_overtook_is_one_line_and_blocks_no_other_file(tmp_path, stash, monkeypatch, capsys, caplog):
    """There is nothing to save of a deletion."""
    repo = _repo_of(tmp_path, {"gone.txt": _BASE, "mine.txt": _BASE})
    (repo / "gone.txt").unlink()
    _write(repo / "mine.txt", _BASE.replace("line_d", "line_d MINE"))
    with stash(repo):
        for name in ("gone.txt", "mine.txt"):
            _write(repo / name, _BASE.replace("line_d", "line_d OTHER"))
        _git("commit", "-q", "-a", "-m", "the other session's commit", cwd=repo)
    assert (repo / "gone.txt").read_text() == _BASE.replace("line_d", "line_d OTHER")
    (warning,) = _warnings(caplog)
    assert warning.startswith("gone.txt had been deleted and was changed while the hooks ran")
    err = capsys.readouterr().err
    assert "\n  mine.txt\n" in err and "gone.txt" not in err
    assert _run_printed(repo, err, monkeypatch) == 1
    assert "line_d MINE\n" in (repo / "mine.txt").read_text() and (repo / "gone.txt").exists()


def _stopped_run(repo: Path, monkeypatch, pid: int = 99999999, only_the_patch: bool = False) -> Path:
    """What a run that was killed leaves behind: the changes are out, and the patch names a process that is gone."""
    import pre_commit.staged_files_only as sfo

    from py_ci_shared import _unstaged_files, safe_precommit

    monkeypatch.chdir(repo)
    tree, changes = safe_precommit._unstaged(sfo)
    with monkeypatch.context() as other:
        other.setattr(_unstaged_files.os, "getpid", lambda: pid)
        left = _unstaged_files.write_down(sfo, str(repo.parent / "cache"), repo / ".git" / safe_precommit.UNRESTORED_DIR, tree, changes)
    left.take_out()
    if only_the_patch:  # as an earlier version of this module left it
        import shutil

        shutil.rmtree(left.files)
        left.copy.write_bytes(changes)
    monkeypatch.setattr(_unstaged_files, "_probe_pid", lambda pid, started: pid != 99999999)
    return left.copy


@pytest.mark.parametrize("only_the_patch", [False, True], ids=["whole files", "only the patch"])
def test_the_run_after_a_killed_one_says_what_is_missing_until_it_is_back(tmp_path, stash, monkeypatch, capsys, only_the_patch):
    repo = _repo_of(tmp_path, {"a.txt": _BASE, "b.txt": _BASE})
    for name in ("a.txt", "b.txt"):
        _write(repo / name, _BASE.replace("line_d", "line_d MINE"))
    copy = _stopped_run(repo, monkeypatch, only_the_patch=only_the_patch)
    assert (repo / "a.txt").read_text() == (repo / "b.txt").read_text() == _BASE
    with stash(repo):
        pass
    err = capsys.readouterr().err
    assert "A RUN THAT WAS STOPPED LEFT UNSTAGED CHANGES OUT" in err and "\n  a.txt\n  b.txt\n" in err and copy.as_posix() in err

    _write(repo / "a.txt", _BASE.replace("line_d", "line_d MINE"))  # its session did that one again by hand
    with stash(repo):
        pass
    err = capsys.readouterr().err
    assert "\n  b.txt\n" in err and "a.txt" not in err
    assert _run_printed(repo, err, monkeypatch) == 0
    assert (repo / "b.txt").read_text() == _BASE.replace("line_d", "line_d MINE") and _git("diff", "--cached", "--name-only", cwd=repo) == ""
    assert not copy.exists()
    with stash(repo):
        pass
    assert capsys.readouterr().err == "" and not copy.parent.exists()


def test_the_leftovers_of_a_killed_run_go_when_somebody_put_the_changes_back(tmp_path, stash, monkeypatch, capsys):
    repo = _repo_of(tmp_path, {"a.txt": _BASE})
    _write(repo / "a.txt", "MINE\n")
    copy = _stopped_run(repo, monkeypatch)
    _write(repo / "a.txt", "MINE\n")
    with stash(repo):
        pass
    assert capsys.readouterr().err == "" and not copy.parent.exists() and (repo / "a.txt").read_text() == "MINE\n"


def test_the_patch_of_a_run_that_is_still_at_work_is_left_alone(tmp_path, stash, monkeypatch, capsys):
    repo = _repo_of(tmp_path, {"a.txt": _BASE})
    _write(repo / "a.txt", "MINE\n")
    copy = _stopped_run(repo, monkeypatch, os.getpid())
    with stash(repo):
        pass
    assert copy.exists() and capsys.readouterr().err == ""


def test_a_pid_that_a_later_process_got_counts_as_stopped(tmp_path, stash, monkeypatch, capsys):
    from py_ci_shared import _unstaged_files

    repo = _repo_of(tmp_path, {"a.txt": _BASE})
    _write(repo / "a.txt", "MINE\n")
    copy = _stopped_run(repo, monkeypatch, os.getpid())
    monkeypatch.setattr(_unstaged_files, "_process_create_time", lambda pid: copy.stat().st_mtime + 60)
    with stash(repo):
        pass
    assert "A RUN THAT WAS STOPPED" in capsys.readouterr().err


def test_every_change_is_on_the_disk_while_the_hooks_run(tmp_path, stash):
    repo = _repo_of(tmp_path, {"a.txt": _BASE})
    _write(repo / "a.txt", "MINE\n")
    folder = repo / ".git" / "safe-precommit-unrestored"
    with stash(repo):
        (copy,) = folder.glob("running-patch*")
        assert b"+MINE" in copy.read_bytes()
        assert (folder / f"{copy.name[len('running-') :]}-files" / "a.txt").read_text() == "MINE\n"
    assert not folder.exists()


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["hook-impl", "--config=.pre-commit-config.yaml", "--hook-type=pre-commit", "--hook-dir", "x", "--"], True),
        (["hook-impl", "--hook-type", "pre-merge-commit", "--"], True),
        (["hook-impl", "--hook-type=pre-push", "--hook-dir", "x", "--", "origin", "url"], False),
        (["run", "--hook-stage", "pre-commit"], False),
        (["install", "--hook-type", "pre-commit"], False),
        ([], False),
    ],
)
def test_only_the_hook_of_a_commit_answers_for_the_index(args, expected):
    from py_ci_shared.safe_precommit import _is_commit_hook

    assert _is_commit_hook(args) is expected


def test_a_name_is_printed_as_one_argument():
    from py_ci_shared._unstaged_files import _shell_word

    assert [_shell_word(name) for name in ("src/a-b_1.py", "a b.txt", "[id].tsx", "$x.py")] == ["src/a-b_1.py", '"a b.txt"', '"[id].tsx"', "'$x.py'"]


def test_the_command_for_a_python_with_a_space_in_its_path_has_a_line_for_powershell(tmp_path, monkeypatch, capsys):
    """A quoted first word is a string there: ``Unexpected token '-m'``."""
    from py_ci_shared import _unstaged_files

    for python, lines in (("C:/Program Files/Python311/python.exe", 2), ("C:/Python311/python.exe", 1)):
        monkeypatch.setattr(_unstaged_files.sys, "executable", python)
        _unstaged_files.print_banner("OUT.", ["a.txt"], tmp_path / "patch1-1", str(tmp_path / "none"))
        printed = [line for line in capsys.readouterr().err.splitlines() if "--restore" in line]
        assert len(printed) == lines and [line.startswith("  & ") for line in printed] == [False, True][:lines]
