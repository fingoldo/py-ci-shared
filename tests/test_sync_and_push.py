"""``sync_and_push`` against real repositories: a bare origin and two clones, no mocked git."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from py_ci_shared import sync_and_push as sp
from py_ci_shared._core.git import git_text, run_git


def _git(repo: Path, *args: str) -> str:
    return git_text(run_git(repo, *args, check=True).stdout).strip()


def _commit_file(repo: Path, name: str, text: str, message: str) -> None:
    (repo / name).write_bytes(text.encode("utf-8"))
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", message)


def _configure(repo: Path) -> None:
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "Test"), ("commit.gpgsign", "false"), ("core.autocrlf", "input")):
        _git(repo, "config", key, value)


class World:
    """A bare ``origin`` with its first commit pushed from ``a``; ``b`` is a second clone, standing for another session."""

    def __init__(self, root: Path, template: "Path | None" = None) -> None:
        self.origin = root / "origin.git"
        self.a = root / "a"
        self.b = root / "b"
        self.logs = root / "logs"
        if template is not None:
            self._copy_of(template)
            return
        _git(root, "init", "-q", "--bare", "-b", "master", str(self.origin))
        _git(root, "init", "-q", "-b", "master", str(self.a))
        _configure(self.a)
        _git(self.a, "remote", "add", "origin", str(self.origin))
        _commit_file(self.a, "base.txt", "base\n", "base")
        _git(self.a, "push", "-q", "origin", "master")
        _git(root, "clone", "-q", str(self.origin), str(self.b))
        _configure(self.b)

    def _copy_of(self, template: Path) -> None:
        """The same world as the steps above build (about a dozen git runs), copied from one built once: only the origin's path inside the clones' config differs."""
        for name in ("origin.git", "a", "b"):
            shutil.copytree(template / name, self.origin.parent / name)
        old = template / "origin.git"
        for repo in (self.a, self.b):
            config = repo / ".git" / "config"
            text = config.read_bytes().decode("utf-8")
            # git writes a Windows path into its config with every backslash doubled, so that spelling is replaced too.
            spellings = ((str(old), str(self.origin)), (old.as_posix(), self.origin.as_posix()))
            for before, after in (*spellings, *((b.replace("\\", "\\\\"), a.replace("\\", "\\\\")) for b, a in spellings)):
                text = text.replace(before, after)
            config.write_bytes(text.encode("utf-8"))

    def origin_has(self, name: str) -> bool:
        return run_git(self.origin, "cat-file", "-e", f"master:{name}").returncode == 0

    def hook(self, script: str) -> None:
        path = self.a / ".git" / "hooks" / "pre-push"
        path.write_bytes(("#!/bin/sh\n" + script).encode("utf-8"))
        path.chmod(0o755)  # git runs a hook only when it is executable (POSIX); Windows ignores the bit


@pytest.fixture(scope="module")
def _world_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("world_template")
    World(root)
    return root


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _world_template: Path) -> World:
    monkeypatch.setattr(sp.time, "sleep", lambda _s: None)
    return World(tmp_path, _world_template)


def test_an_up_to_date_branch_is_pushed(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    _commit_file(world.a, "a.txt", "a\n", "a")
    assert sp.sync_and_push(world.a, "master", logdir=world.logs) == sp.EXIT_OK
    assert world.origin_has("a.txt")
    assert "ahead=1 behind=0" in capsys.readouterr().out


def test_what_arrived_is_merged_before_the_push(world: World) -> None:
    _commit_file(world.b, "b.txt", "b\n", "b")
    _git(world.b, "push", "-q", "origin", "master")
    _commit_file(world.a, "a.txt", "a\n", "a")
    assert sp.sync_and_push(world.a, "master", logdir=world.logs) == sp.EXIT_OK
    assert world.origin_has("a.txt") and world.origin_has("b.txt"), "the other session's commit must survive the push"


def test_a_conflict_stops_the_loop_and_leaves_the_merge_for_a_human(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    _commit_file(world.b, "base.txt", "from b\n", "b edits base")
    _git(world.b, "push", "-q", "origin", "master")
    _commit_file(world.a, "base.txt", "from a\n", "a edits base")
    assert sp.sync_and_push(world.a, "master", logdir=world.logs) == sp.EXIT_CONFLICT
    assert (world.a / ".git" / "MERGE_HEAD").exists(), "nothing is reset: the half-finished merge is left in place"
    assert "base.txt" in capsys.readouterr().out
    assert not world.origin_has("a.txt")


def test_a_remote_that_moves_under_the_push_is_retried(world: World) -> None:
    moved = world.a.parent / "moved.flag"
    world.hook(
        f'if [ ! -f "{moved.as_posix()}" ]; then\n'
        f'  touch "{moved.as_posix()}"\n'
        "  unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE\n"
        f'  cd "{world.b.as_posix()}" && echo x > late.txt && git add late.txt && git commit -q -m late && git push -q origin HEAD:master\n'
        "fi\nexit 0\n"
    )
    _commit_file(world.a, "a.txt", "a\n", "a")
    assert sp.sync_and_push(world.a, "master", logdir=world.logs) == sp.EXIT_OK
    assert world.origin_has("a.txt") and world.origin_has("late.txt")


def test_a_failing_pre_push_hook_stops_without_another_try(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    runs = world.a.parent / "runs.txt"
    world.hook(f'echo run >> "{runs.as_posix()}"\necho "my gate error: unused import" >&2\nexit 1\n')
    _commit_file(world.a, "a.txt", "a\n", "a")
    assert sp.sync_and_push(world.a, "master", logdir=world.logs) == sp.EXIT_HOOK_FAILED
    assert runs.read_text(encoding="utf-8").split() == ["run"], "a hook failure is not fixed by pushing again"
    assert "unused import" in capsys.readouterr().out
    assert not world.origin_has("a.txt")


def test_a_detached_head_needs_an_explicit_branch(world: World) -> None:
    _git(world.a, "checkout", "-q", "--detach")
    assert sp.sync_and_push(world.a, logdir=world.logs) == sp.EXIT_NO_REMOTE


def test_a_branch_that_cannot_be_fetched_gives_up_after_the_attempts(world: World) -> None:
    assert sp.sync_and_push(world.a, "no-such-branch", max_attempts=2, logdir=world.logs) == sp.EXIT_GAVE_UP


def test_the_checked_out_branch_is_the_default(world: World) -> None:
    _commit_file(world.a, "a.txt", "a\n", "a")
    assert sp.sync_and_push(world.a, logdir=world.logs) == sp.EXIT_OK
    assert world.origin_has("a.txt")


def test_the_command_line_syncs_the_repository_it_runs_in(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    _commit_file(world.a, "a.txt", "a\n", "a")
    monkeypatch.chdir(world.a)
    assert sp.main(["--max-attempts", "2", "--log-dir", str(world.logs)]) == sp.EXIT_OK
    assert world.origin_has("a.txt")


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        ("mixed line ending....................Failed\n- hook id: mixed-line-ending\n", True),
        ("mixed line ending....Failed\nmypy....Failed\n", False),
        ("black....Failed\n", False),
        ("everything Passed\n", False),
    ],
)
def test_only_the_line_ending_hook_failing_is_worth_a_retry(log: str, expected: bool) -> None:
    assert sp._only_line_ending_hook_failed(log) is expected


def test_without_a_log_dir_the_logs_go_to_a_fresh_private_directory(world: World, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    world.hook('echo "my gate error: unused import" >&2\nexit 1\n')
    _commit_file(world.a, "a.txt", "a\n", "a")
    assert sp.sync_and_push(world.a, "master") == sp.EXIT_HOOK_FAILED
    line = next(ln for ln in capsys.readouterr().out.splitlines() if "full log:" in ln)
    log = Path(line.split("full log: ", 1)[1].rstrip("):"))
    assert log.parent.name.startswith("sync_and_push_") and log.parent != Path(tempfile_root()), "a private subdirectory, not the shared temp root"
    assert log.exists()


def tempfile_root() -> str:
    import tempfile

    return tempfile.gettempdir()


_MISSING = 'echo "python.exe: No module named host_gate_lock" >&2\nexit 1\n'


def test_a_lock_module_that_vanished_mid_push_is_repaired_and_the_push_retried(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    flag = world.a.parent / "gone.flag"
    world.hook(f'if [ ! -f "{flag.as_posix()}" ]; then\n  touch "{flag.as_posix()}"\n  {_MISSING}fi\nexit 0\n')
    repairs: list[int] = []
    monkeypatch.setattr(sp, "_repair_install", lambda: repairs.append(1) or True)
    _commit_file(world.a, "a.txt", "a\n", "a")
    assert sp.sync_and_push(world.a, "master", logdir=world.logs) == sp.EXIT_OK
    assert repairs == [1] and world.origin_has("a.txt")


def test_an_install_that_cannot_be_repaired_stops_with_the_environment_code(world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    world.hook(_MISSING)
    monkeypatch.setattr(sp, "_repair_install", lambda: False)
    _commit_file(world.a, "a.txt", "a\n", "a")
    assert sp.sync_and_push(world.a, "master", logdir=world.logs) == sp.EXIT_ENVIRONMENT
    assert sp.ENV_CHECKOUT in capsys.readouterr().out and not world.origin_has("a.txt")


def test_the_repair_needs_a_py_ci_shared_checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(sp.ENV_CHECKOUT, raising=False)
    assert sp._repair_install() is False
    monkeypatch.setenv(sp.ENV_CHECKOUT, str(tmp_path))
    assert sp._repair_install() is False, "a directory without a pyproject.toml is no checkout"


@pytest.mark.parametrize("line", ["python.exe: No module named py_ci_shared.host_gate_lock", "No module named 'py_ci_shared.host_gate_lock'", "python.exe: No module named host_gate_lock"])
def test_the_vanished_lock_is_recognised_in_either_quoting(line: str) -> None:
    assert sp._LOCK_MISSING.search(line)


def test_a_hook_whose_output_says_rejected_is_reported_after_one_run(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    """The word used to read as "the remote moved": the hook ran six times and the finding was never printed."""
    runs = world.a.parent / "runs.txt"
    finding = "FAILED tests/test_api.py::test_a_bad_token_is_rejected - assert 200 == 401"
    world.hook(f'echo run >> "{runs.as_posix()}"\necho "{finding}"\necho "non-fast-forward, fetch first, cannot lock"\nexit 1\n')
    _commit_file(world.a, "a.txt", "a\n", "a")
    assert sp.sync_and_push(world.a, "master", logdir=world.logs) == sp.EXIT_HOOK_FAILED
    assert runs.read_text(encoding="utf-8").split() == ["run"]
    assert finding in capsys.readouterr().out


@pytest.mark.parametrize(
    "line, moved",
    [
        (" ! [rejected]        HEAD -> master (fetch first)", True),
        (" ! [rejected]        HEAD -> master (non-fast-forward)", True),
        (" ! [remote rejected] HEAD -> master (cannot lock ref 'refs/heads/master': is at 1 but expected 2)", True),
        (" ! [remote rejected] HEAD -> master (failed to lock)", True),
        (" ! [remote rejected] HEAD -> master (incorrect old value provided)", True),
        (" ! [remote rejected] HEAD -> master (protected branch hook declined)", False),
        (" ! [remote rejected] HEAD -> master (pre-receive hook declined)", False),
        ("error: failed to push some refs to 'origin'", False),
        ("tests/test_block.py: the request was [rejected]", False),
    ],
)
def test_only_gits_own_line_about_a_moved_ref_is_worth_a_retry(line: str, moved: bool) -> None:
    out = f"To origin\n{line}\nerror: failed to push some refs to 'origin'\n"
    assert (sp._REMOTE_MOVED.search(out) is not None) is moved


def test_pushing_to_another_branch_than_the_checked_out_one_is_announced(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    _git(world.a, "checkout", "-q", "-b", "feature")
    _commit_file(world.a, "f.txt", "f\n", "f")
    assert sp.sync_and_push(world.a, "master", logdir=world.logs) == sp.EXIT_OK
    assert capsys.readouterr().out.startswith("pushing the commit checked out here (feature) to origin/master\n")
    assert world.origin_has("f.txt")
    assert sp.sync_and_push(world.b, "master", logdir=world.logs) == sp.EXIT_OK
    assert "checked out here" not in capsys.readouterr().out


@pytest.mark.parametrize("arrives", ["a deletion", "many files"])
def test_a_merge_is_finished_after_a_hook_has_rewritten_a_file(world: World, arrives: str) -> None:
    """``git add`` got the name of the deleted file, or more names than fit into a command line, and then staged nothing: "could not commit the merge after 3
    tries"."""
    _commit_file(world.b, "text.txt", "one\n", "text")
    if arrives == "a deletion":
        _git(world.b, "rm", "-q", "base.txt")
    else:
        folder = world.b / ("long_folder_name_" * 5)
        folder.mkdir()
        for number in range(400):
            (folder / f"file_{number:03}.txt").write_text("x\n", encoding="utf-8")
        _git(world.b, "add", "-A")
    _git(world.b, "commit", "-q", "-m", "more")
    _git(world.b, "push", "-q", "origin", "HEAD:master")
    _commit_file(world.a, "mine.txt", "mine\n", "mine")
    hook = world.a / ".git" / "hooks" / "pre-merge-commit"
    hook.write_bytes(b"#!/bin/sh\ngrep -q fixed text.txt && git diff --quiet -- text.txt && exit 0\necho fixed > text.txt\nexit 1\n")
    hook.chmod(0o755)
    commit = world.a / ".git" / "hooks" / "pre-commit"
    commit.write_bytes(hook.read_bytes())
    commit.chmod(0o755)
    assert sp.sync_and_push(world.a, "master", logdir=world.logs) == sp.EXIT_OK
    assert run_git(world.origin, "show", "master:text.txt").stdout == b"fixed\n" and world.origin_has("mine.txt")
    assert world.origin_has("base.txt") is (arrives != "a deletion")


def test_a_line_ending_hook_that_rewrote_a_committed_file_ends_the_loop_at_once(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    """The push takes the commit, and the fix lies in the working tree: every retry ran all hooks again for the same answer."""
    _commit_file(world.a, "a.txt", "a\n", "a")
    world.hook('echo run >> .git/runs\necho fixed > a.txt\necho "mixed line ending....................Failed"\nexit 1\n')
    assert sp.sync_and_push(world.a, "master", logdir=world.logs) == sp.EXIT_HOOK_FAILED
    assert "rewrote files that are committed (a.txt): commit the fix" in capsys.readouterr().out
    assert (world.a / ".git" / "runs").read_text(encoding="utf-8").split() == ["run"]
