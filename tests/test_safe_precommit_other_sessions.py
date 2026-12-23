"""``safe_precommit`` while another session saves, deletes, commits or runs hooks in the same checkout, or somebody presses Ctrl+C, at every moment of a run.

The module makes its steps through a handful of functions. Each test here lets something happen before the first of them, then before the second one, and so on.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from py_ci_shared._core.git import git_env

pytest.importorskip("pre_commit")

_BASE = "".join(f"line {number}\n" for number in range(1, 31))
_MINE = _BASE.replace("line 10\n", "MINE\n")
_LATER = _MINE.replace("line 20\n", "LATER\n")
_CLASH = _BASE.replace("line 10\n", "OTHER\n")

#: Between any two of these calls another program may do something.
_STEPS = ("run_git", "take_file", "place_file", "look_at", "_give_back", "_write_into")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=git_env()).stdout


def _write(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


@pytest.fixture(scope="module")
def template(tmp_path_factory) -> Path:
    """The repository that every test gets a copy of: to make one takes git four processes."""
    repo = tmp_path_factory.mktemp("template") / "repo"
    (repo / "sub").mkdir(parents=True)
    for name in ("sub/mine.txt", "quiet.txt", "staged.txt"):
        _write(repo / name, _BASE)
    _git(repo, "init", "-q")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


class _Checkout:
    """A repository with the unstaged change ``MINE`` in two files, whose runs count their steps and let *act* happen before one of them."""

    def __init__(self, template: Path, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import pre_commit.staged_files_only as sfo

        from py_ci_shared import _unstaged_files, safe_precommit

        self.repo = Path(shutil.copytree(template, root / "repo"))
        self.cache = root / "cache"
        self.file = self.repo / "sub" / "mine.txt"
        self.quiet = self.repo / "quiet.txt"
        self.folder = self.repo / ".git" / safe_precommit.UNRESTORED_DIR
        self.reset()
        self.clear = safe_precommit._patched_unstaged_changes_cleared(sfo)
        self.steps = 0
        self.act = lambda step: None
        for name in _STEPS:
            monkeypatch.setattr(_unstaged_files, name, self._counted(getattr(_unstaged_files, name)))
        monkeypatch.chdir(self.repo)

    def _counted(self, real):
        def call(*args, **kwargs):
            self.steps += 1
            self.act(self.steps)
            return real(*args, **kwargs)

        return call

    def reset(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
        self.file.parent.mkdir(exist_ok=True)
        for path in (self.file, self.quiet):
            _write(path, _MINE)

    def run(self, act=lambda step: None, hooks=lambda: None) -> int:
        """One run with *act* before each step; returns the number of steps."""
        self.steps, self.act = 0, act
        try:
            with self.clear(str(self.cache)):
                hooks()
        finally:
            self.act = lambda step: None
        return self.steps

    def kept(self) -> "list[str]":
        return [path.read_text() for path in self.folder.rglob("*") if path.is_file() and "-replaced" in str(path)]


@pytest.fixture
def checkout(template, tmp_path, monkeypatch):
    return _Checkout(template, tmp_path, monkeypatch)


def _once(when: int, act):
    """*act* before the step with the number *when*, and never again."""

    def at(step: int) -> None:
        if step == when:
            act()

    return at


def _edit(path: Path) -> None:
    """A tool that reads the file, changes a line and writes it back. It does nothing when the file is not there."""
    if path.exists():
        _write(path, path.read_text().replace("line 20\n", "LATER\n"))


@pytest.mark.parametrize("save", [lambda path: _write(path, _LATER), _edit], ids=["an editor writes its text", "a tool changes a line"])
def test_a_save_is_kept_at_whatever_moment_it_comes(checkout, caplog, save):
    """The file was read, then git started, then the checkout wrote over it: 12 of 53 saves in that quarter of a second were gone without a word."""
    steps = checkout.run()
    assert steps > 10
    for when in range(1, steps + 1):
        checkout.reset()
        saved = []

        def act() -> None:
            save(checkout.file)
            saved.append("LATER\n" in (checkout.file.read_text() if checkout.file.exists() else ""))  # noqa: B023

        checkout.run(_once(when, act))
        assert checkout.file.read_text() == (_LATER if saved == [True] else _MINE), f"a save before step {when} of {steps}"
        assert checkout.quiet.read_text() == _MINE and not checkout.folder.exists(), when
    assert [record.getMessage() for record in caplog.records if record.levelname == "ERROR"] == []


def test_a_save_that_does_not_fit_is_kept_beside_the_unstaged_version(checkout):
    """Both sessions changed the same line. Whichever version is in the file afterwards, the other one is not lost, unless it was simply saved over before."""
    steps = checkout.run()
    outcomes = set()
    for when in range(1, steps + 1):
        checkout.reset()
        checkout.run(_once(when, lambda: _write(checkout.file, _CLASH)))
        now, kept = checkout.file.read_text(), checkout.kept()
        outcomes.add((now, tuple(kept)))
        assert (now, kept) in ((_CLASH, []), (_MINE, [_CLASH])), when
        assert checkout.quiet.read_text() == _MINE, when
    assert outcomes == {(_CLASH, ()), (_MINE, (_CLASH,))}


def test_a_file_that_is_saved_all_the_time_ends_the_run_and_keeps_the_last_version(checkout, capsys):
    """Every step finds another version, so nothing can be moved in between."""
    from pre_commit.errors import FatalError

    def act(step: int) -> None:
        _write(checkout.file, _MINE + f"{step}\n")

    with pytest.raises(FatalError, match=r"(?s)no hook ran.*saves this file again and again"):
        checkout.run(act)
    last = checkout.file.read_text()
    assert last.startswith(_MINE) and int(last.splitlines()[-1]) > 20
    assert checkout.quiet.read_text() == _MINE


def test_a_deletion_at_any_moment_ends_in_the_unstaged_version_or_in_none(checkout, caplog):
    steps = checkout.run()
    for when in range(1, steps + 1):
        checkout.reset()
        checkout.run(_once(when, lambda: checkout.file.unlink(missing_ok=True)))
        assert not checkout.file.exists() or checkout.file.read_text() == _MINE, when
        assert checkout.quiet.read_text() == _MINE and not checkout.folder.exists(), when


def test_ctrl_c_at_any_moment_leaves_the_changes_in_place(checkout, capsys):
    """The checkout stood before the ``try`` whose ``finally`` puts the changes back, so Ctrl+C at that moment left the files out, and one of them deleted."""
    steps = checkout.run()
    for when in range(1, steps + 1):
        checkout.reset()
        with pytest.raises(KeyboardInterrupt):
            checkout.run(_once(when, lambda: signal.raise_signal(signal.SIGINT)), hooks=lambda: None)
        assert checkout.file.read_text() == checkout.quiet.read_text() == _MINE, when
        assert not checkout.folder.exists(), when
    assert capsys.readouterr().err == ""


def test_somebody_who_leans_on_ctrl_c_gets_the_changes_back_too(checkout, capsys):
    """The second one, while the changes were coming back, left all of them out."""
    steps = checkout.run()
    for when in range(1, steps + 1):
        checkout.reset()
        with pytest.raises(KeyboardInterrupt):
            checkout.run(lambda step, first=when: signal.raise_signal(signal.SIGINT) if step >= first else None)
        assert checkout.file.read_text() == checkout.quiet.read_text() == _MINE, when
        assert not checkout.folder.exists(), when
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler and capsys.readouterr().err == ""


def test_an_end_that_nobody_foresaw_prints_the_way_back(checkout, monkeypatch, capsys):
    from py_ci_shared import _unstaged_files

    def broken(self, name):
        raise RuntimeError("a mistake in this module")

    monkeypatch.setattr(_unstaged_files.Stash, "_bring_back", broken)
    with pytest.raises(RuntimeError, match="a mistake in this module"):
        checkout.run()
    err = capsys.readouterr().err
    assert "NOT ALL UNSTAGED CHANGES ARE BACK" in err and "\n  quiet.txt\n  sub/mine.txt\n" in err and "--restore" in err


def test_a_directory_that_had_to_be_made_for_the_hooks_goes_again(checkout):
    """All its files had been deleted, and the directory with them."""
    shutil.rmtree(checkout.file.parent)

    def hooks() -> None:
        assert checkout.file.read_text() == _BASE

    checkout.run(hooks=hooks)
    assert not checkout.file.parent.exists()
    checkout.run(hooks=lambda: _write(checkout.file.parent / "new.txt", "untracked\n"))
    assert [path.name for path in checkout.file.parent.iterdir()] == ["new.txt"]


def test_a_file_that_was_there_before_is_the_same_file_afterwards(checkout):
    """A tool that goes by the time of a file must not find 200 new ones after each commit."""
    os.utime(checkout.quiet, (1_600_000_000, 1_600_000_000))
    before = os.stat(checkout.quiet)
    checkout.run()
    after = os.stat(checkout.quiet)
    assert (after.st_mtime_ns, after.st_ino) == (before.st_mtime_ns, before.st_ino)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to move a file that a program holds open")
def test_a_file_that_a_program_opened_during_the_hooks_gets_its_version_back(checkout, capsys):
    """It cannot be moved, but it can be written."""
    handles = []
    checkout.run(hooks=lambda: handles.append(open(checkout.file, "rb")))
    try:
        assert checkout.file.read_text() == _MINE and not checkout.folder.exists() and capsys.readouterr().err == ""
    finally:
        handles[0].close()


def test_a_folder_that_cannot_be_made_ends_the_run_before_anything_is_moved(checkout):
    """The banner named a patch with all the files, and its commands listed only the one that was missing, so they failed."""
    from pre_commit.errors import FatalError

    checkout.folder.write_text("a file of that name")
    with pytest.raises(FatalError, match="no safe place while the hooks run, so no hook ran"):
        checkout.run(hooks=lambda: pytest.fail("the hooks must not run"))
    assert checkout.file.read_text() == checkout.quiet.read_text() == _MINE
    checkout.folder.unlink()


# -- the command of the banner ----------------------------------------------------------------------------------------------------


def _command(err: str) -> "list[str]":
    (line,) = [line for line in err.splitlines() if "--restore" in line]
    return ["--restore", line.partition("--restore ")[2].strip().strip("'\"")]


def test_a_file_that_somebody_committed_and_one_that_he_removed_come_back(checkout, capsys):
    """``git add``, ``git apply --3way`` and ``git restore`` all failed because of the removed file, and then the other one did not come back either."""
    from py_ci_shared.safe_precommit import main

    def hooks() -> None:
        _write(checkout.file, _CLASH)
        _git(checkout.repo, "rm", "-q", "quiet.txt")
        _git(checkout.repo, "commit", "-q", "-a", "-m", "the other session")

    checkout.run(hooks=hooks)
    err = capsys.readouterr().err
    assert "\n  quiet.txt\n  sub/mine.txt\n" in err and checkout.file.read_text() == _CLASH and not checkout.quiet.exists()
    assert main(_command(err)) == 1
    assert checkout.quiet.read_text() == _MINE
    text = checkout.file.read_text()
    assert text.count("MINE\n") == text.count("OTHER\n") == 1 and "<<<<<<< what was there\n" in text and ">>>>>>> unstaged version\n" in text
    assert _git(checkout.repo, "diff", "--cached", "--name-only") == "" and not checkout.folder.exists()
    assert "2 of 2 file(s) have their unstaged changes back." in capsys.readouterr().out


@pytest.mark.parametrize("step", ["take_file", "place_file"])
def test_a_run_killed_between_two_steps_can_be_put_back(checkout, monkeypatch, capsys, step):
    """One file was missing altogether then, and ``git apply`` refuses all files for one that is missing."""
    import pre_commit.staged_files_only as sfo

    from py_ci_shared import _unstaged_files, safe_precommit

    class KilledError(BaseException):
        pass

    real = getattr(_unstaged_files, step)

    def killed(source, target):
        if "mine.txt" in str(target):
            raise KilledError
        return real(source, target)

    with monkeypatch.context() as run, pytest.raises(KilledError):
        run.setattr(_unstaged_files, step, killed)
        run.setattr(_unstaged_files.os, "getpid", lambda: 99999999)
        tree, changes = safe_precommit._unstaged(sfo)
        _unstaged_files.write_down(sfo, str(checkout.cache), checkout.folder, tree, changes).take_out()
    assert checkout.quiet.read_text() == _BASE and checkout.file.exists() is (step == "take_file")
    monkeypatch.setattr(_unstaged_files, "_probe_pid", lambda pid, started: pid != 99999999)
    checkout.run()
    err = capsys.readouterr().err
    assert "A RUN THAT WAS STOPPED LEFT UNSTAGED CHANGES OUT" in err
    assert safe_precommit.main(_command(err)) == 0
    assert checkout.file.read_text() == checkout.quiet.read_text() == _MINE and not checkout.folder.exists()


def test_the_command_keeps_both_versions_of_a_binary_file(checkout, capsys):
    from py_ci_shared.safe_precommit import main

    checkout.quiet.write_bytes(b"\0MINE")

    def hooks() -> None:
        checkout.quiet.write_bytes(b"\0OTHER")
        _git(checkout.repo, "commit", "-q", "-a", "-m", "the other session")

    checkout.run(hooks=hooks)
    assert main(_command(capsys.readouterr().err)) == 0
    assert checkout.quiet.read_bytes() == b"\0MINE" and checkout.kept() == ["\0OTHER"]


def test_the_command_refuses_what_it_cannot_use(checkout, template, tmp_path, monkeypatch, capsys):
    from py_ci_shared.safe_precommit import main

    other = _Checkout(template, tmp_path / "second", monkeypatch)
    monkeypatch.chdir(checkout.repo)

    def hooks() -> None:
        _write(checkout.file, _CLASH)
        _git(checkout.repo, "commit", "-q", "-a", "-m", "the other session")

    checkout.run(hooks=hooks)
    command = _command(capsys.readouterr().err)
    assert main(["--restore"]) == main(["--restore", "no such patch"]) == main([*command, "more"]) == 2
    assert capsys.readouterr().err.count("takes the path of the patch that the banner names") == 3
    monkeypatch.chdir(other.repo)
    assert main(command) == 2 and "does not belong to the checkout" in capsys.readouterr().err
    monkeypatch.chdir(tmp_path)
    assert main(command) == 2
    monkeypatch.chdir(checkout.repo)
    running = checkout.folder / f"running-patch1-{os.getpid()}"
    shutil.copy(command[1], running)
    assert main(["--restore", str(running)]) == 2 and "is still at work" in capsys.readouterr().err
    running.write_text("no patch")
    os.replace(running, checkout.folder / "patch1-1")
    assert main(["--restore", str(checkout.folder / "patch1-1")]) == 2 and "git cannot read the patch" in capsys.readouterr().err
    assert checkout.file.read_text() == _CLASH


# -- two runs in one checkout -----------------------------------------------------------------------------------------------------


def _warnings(caplog) -> "list[str]":
    return [r.getMessage() for r in caplog.records if r.name == "pre_commit" and r.levelname == "WARNING" and r.getMessage() != "Unstaged files detected."]


def test_a_second_run_waits_names_the_files_and_then_goes_on_beside_the_first(checkout, monkeypatch, caplog):
    from py_ci_shared import safe_precommit

    monkeypatch.setattr(safe_precommit, "_WAIT_S", 0.2)

    def hooks() -> None:
        assert os.environ[safe_precommit._AT_WORK] == str(checkout.folder)
        monkeypatch.delenv(safe_precommit._AT_WORK)  # as in another process
        _write(checkout.repo / "staged.txt", _LATER)
        checkout.run()
        assert (checkout.repo / "staged.txt").read_text() == _LATER and checkout.file.read_text() == _BASE

    checkout.run(hooks=hooks)
    waits, goes_on = _warnings(caplog)
    assert waits.startswith(f"another run (pid {os.getpid()}) is at work in this checkout and has the unstaged changes of quiet.txt, sub/mine.txt out")
    assert "a commit made now does not contain them" in waits and "still at work" in goes_on
    assert checkout.file.read_text() == checkout.quiet.read_text() == _MINE and not checkout.folder.exists()


def test_a_run_that_a_hook_starts_does_not_wait_for_its_own_parent(checkout, caplog):
    checkout.run(hooks=checkout.run)
    assert _warnings(caplog) == [] and checkout.file.read_text() == _MINE


def test_a_run_without_unstaged_changes_keeps_nobody_waiting(checkout, monkeypatch, caplog):
    from py_ci_shared import safe_precommit

    _git(checkout.repo, "checkout", "--", ".")

    def hooks() -> None:
        monkeypatch.delenv(safe_precommit._AT_WORK, raising=False)
        checkout.reset()
        checkout.run()

    checkout.run(hooks=hooks)
    assert _warnings(caplog) == [] and checkout.file.read_text() == _MINE


@pytest.mark.parametrize("complete", [False, True])
def test_a_commit_of_everything_is_refused_when_it_lacks_changes_that_were_out(checkout, monkeypatch, complete):
    """``git commit -a`` had read the working tree while the other run had the changes out: exit 0, and the commit held another session's file only."""
    import pre_commit.staged_files_only as sfo
    from pre_commit.errors import FatalError

    from py_ci_shared import safe_precommit

    index = checkout.repo / ".git" / "index.lock"
    away = {}

    def hooks() -> None:
        away.update(safe_precommit._holds(sfo, checkout.folder)[1])
        shutil.copy(checkout.repo / ".git" / "index", index)

    checkout.run(hooks=hooks)
    assert sorted(away) == ["quiet.txt", "sub/mine.txt"]
    safe_precommit._refuse_a_commit_without(sfo, away)  # no `git commit -a`
    monkeypatch.setenv("GIT_INDEX_FILE", str(index))
    if complete:
        subprocess.run(["git", "add", "-u"], cwd=checkout.repo, env={**git_env(), "GIT_INDEX_FILE": str(index)}, check=True, capture_output=True)
        safe_precommit._refuse_a_commit_without(sfo, away)
        return
    with pytest.raises(FatalError, match=r"unstaged changes of quiet.txt, sub/mine.txt out of it, so the commit would not contain them. Commit again"):
        safe_precommit._refuse_a_commit_without(sfo, away)


def test_a_long_list_of_files_is_cut():
    from py_ci_shared.safe_precommit import _some

    assert _some(["a", "b"]) == "a, b" and _some([str(number) for number in range(12)]) == "0, 1, 2, 3, 4, 5, 6, 7, 8, 9 and 2 more files"
