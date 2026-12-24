"""A remembered PASS is replayed only while everything the gate read still says the same: files, git, the day, packages, settings."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from py_ci_shared._core import gate_cache, inputs, runner
from py_ci_shared._core.baseline import atomic_write_text
from py_ci_shared._core.config import GateRun, RepoConfig
from py_ci_shared._core.git import GitError, git_env, run_git
from py_ci_shared._core.outcome import add_note
from py_ci_shared.commit_metadata import assert_commit_metadata
from py_ci_shared.external_fact_tables import assert_external_fact_tables_current

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


class Repo:
    """A repository with one commit, and a runner that acts as a new process for every call."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self._monkeypatch = monkeypatch
        root.mkdir()
        (root / "module.py").write_text("X = 1\n", encoding="utf-8")
        self.git("init", "-q")
        self.commit("first")

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True, env=git_env())

    def commit(self, message: str, *options: str) -> None:
        self.git("add", "module.py")
        self.git("-c", "user.name=A", "-c", "user.email=a@example.invalid", "commit", "-q", "--no-verify", "--allow-empty", "-m", message, *options)

    def result_of(self, gate, *, forget: bool = True, **kwargs) -> runner.GateResult:
        if forget:
            gate_cache.forget_tree_digests()
        self._monkeypatch.setattr(runner, "resolve_gate", lambda run: (gate, 0.0))
        run = GateRun(name="fake", module=gate.__module__, entry=gate.__name__, kwargs=kwargs)
        return runner.run_gate(RepoConfig(repo_root=self.root, gates=(run,)), run)

    def run(self, gate, **kwargs) -> runner.GateResult:
        result = self.result_of(gate, **kwargs)
        assert result.status == runner.PASSED, result.message
        return result

    def is_replayed(self, gate, **kwargs) -> bool:
        return self.run(gate, **kwargs).cached


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.delenv(gate_cache.NO_CACHE_ENV, raising=False)
    gate_cache.forget_tree_digests()
    return Repo(tmp_path / "repo", monkeypatch)


def reads_files(repo_root):
    """Asks git nothing."""


def reads_index(repo_root):
    run_git(repo_root, "ls-files", "--cached", check=True)


def reads_day(repo_root):
    inputs.utc_now()


def test_a_commit_replays_a_gate_that_reads_only_files(repo):
    repo.run(reads_files)
    repo.commit("second")
    assert repo.is_replayed(reads_files)


def test_a_staged_file_re_runs_a_gate_that_reads_git(repo):
    (repo.root / "new.py").write_text("Y = 1\n", encoding="utf-8")
    repo.run(reads_index)
    assert repo.is_replayed(reads_index)
    repo.git("add", "new.py")
    assert not repo.is_replayed(reads_index)
    assert repo.is_replayed(reads_index)


@pytest.mark.parametrize("change", [("commit", "--amend"), ("tag", "v1"), ("checkout", "-q", "-b", "other")])
def test_an_amended_commit_a_new_tag_and_another_branch_re_run_it(repo, change):
    repo.run(reads_index)
    assert repo.is_replayed(reads_index)
    if change[0] == "commit":
        repo.commit("another message", *change[1:])
    else:
        repo.git(*change)
    assert not repo.is_replayed(reads_index)


def test_git_asked_from_a_worker_thread_counts(repo):
    def asks_in_a_thread(repo_root):
        worker = threading.Thread(target=reads_index, args=(repo_root,))
        worker.start()
        worker.join()

    repo.run(asks_in_a_thread)
    repo.git("tag", "v1")
    assert not repo.is_replayed(asks_in_a_thread)


def test_an_ignored_file_that_is_force_added_re_runs_every_gate(repo):
    """The file does not change, but git lists it now, so every gate has one more file to judge."""
    (repo.root / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
    (repo.root / "secret.txt").write_text("key\n", encoding="utf-8")
    repo.run(reads_files)
    assert repo.is_replayed(reads_files)
    repo.git("add", "-f", "secret.txt")
    assert not repo.is_replayed(reads_files)


def _set_day(monkeypatch, year: int) -> None:
    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(year, 12, 22, 10, tzinfo=tz)

    monkeypatch.setattr(inputs, "datetime", Clock)


def test_another_day_re_runs_a_gate_that_reads_the_clock_and_no_other(repo, monkeypatch):
    _set_day(monkeypatch, 2026)
    repo.run(reads_day)
    repo.run(reads_files)
    assert repo.is_replayed(reads_day)
    _set_day(monkeypatch, 2027)
    assert not repo.is_replayed(reads_day)
    assert repo.is_replayed(reads_files)


def test_a_variable_that_a_file_refers_to_re_runs_the_gate(repo, monkeypatch):
    """``-r ${SEED_SET}.txt``: which file a gate reads is decided by the environment."""

    def reads_requirements(repo_root):
        inputs.environment_value("SEED_SET")

    monkeypatch.delenv("SEED_SET", raising=False)
    repo.run(reads_requirements)
    repo.run(reads_files)
    assert repo.is_replayed(reads_requirements)
    monkeypatch.setenv("SEED_SET", "a-secret-value")
    assert not repo.is_replayed(reads_requirements)
    assert repo.is_replayed(reads_requirements)
    assert repo.is_replayed(reads_files)
    stored = [path.read_text(encoding="utf-8") for path in gate_cache._store_dir().iterdir()]
    assert any("env:SEED_SET" in text for text in stored) and not any("a-secret-value" in text for text in stored)


def test_an_expired_fact_table_and_a_trailer_added_by_an_amend_are_found(repo, monkeypatch):
    """The two real gates the defect was found with."""
    source = "# Source: https://example.com/prices (verified 2026-12-20)\n_PRICING = {'a': 1.0, 'b': 2.0, 'c': 3.0}\n"
    (repo.root / "module.py").write_text(source, encoding="utf-8")
    repo.commit("facts")
    _set_day(monkeypatch, 2026)
    tables = {"module.py:_PRICING": 30}
    repo.run(assert_external_fact_tables_current, tables=tables)
    assert repo.is_replayed(assert_external_fact_tables_current, tables=tables)
    repo.run(assert_commit_metadata, forbidden_trailers=["Reviewed-By"])
    assert repo.is_replayed(assert_commit_metadata, forbidden_trailers=["Reviewed-By"])

    _set_day(monkeypatch, 2027)
    expired = repo.result_of(assert_external_fact_tables_current, tables=tables)
    assert expired.status == runner.FAILED and "_PRICING" in expired.message

    repo.commit("facts\n\nReviewed-By: nobody", "--amend")
    amended = repo.result_of(assert_commit_metadata, forbidden_trailers=["Reviewed-By"])
    assert amended.status == runner.FAILED and "Reviewed-By" in amended.message


def test_a_gate_that_asks_another_machine_is_never_replayed(repo):
    def asks_the_remote(repo_root):
        run_git(repo_root, "ls-remote", str(repo_root))

    repo.run(asks_the_remote)
    assert not repo.is_replayed(asks_the_remote)


def test_the_temporary_repository_of_a_gate_does_not_stop_the_replay(repo, tmp_path):
    def makes_its_own_repository(repo_root):
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        run_git(scratch, "init", "-q", check=True)
        shutil.rmtree(scratch, onerror=lambda func, path, _: (os.chmod(path, 0o700), func(path)))

    repo.run(makes_its_own_repository)
    assert repo.is_replayed(makes_its_own_repository)


def test_a_git_that_does_not_answer_is_not_remembered(repo, monkeypatch):
    def fails(*args, **kwargs):
        raise GitError("git is gone")

    repo.run(reads_index)
    monkeypatch.setattr(gate_cache, "run_git", fails)
    assert not repo.is_replayed(reads_index)
    assert not repo.is_replayed(reads_index)


def test_an_argument_outside_the_repository_is_not_remembered(repo, tmp_path):
    def reads_clones(repo_root, clones):
        """Reads *clones*."""

    (tmp_path / "sibling").mkdir()
    for outside in (str(tmp_path / "sibling"), "../sibling", {"clones": [tmp_path / "sibling"]}):
        repo.run(reads_clones, clones=outside)
        assert not repo.is_replayed(reads_clones, clones=outside), outside
    for inside in ("module.py", "docs/*.md", str(repo.root), "../not/there", "a sentence with a / in it"):
        repo.run(reads_clones, clones=inside)
        assert repo.is_replayed(reads_clones, clones=inside), inside


@pytest.mark.parametrize("relative", [False, True])
def test_a_gate_that_rewrites_a_file_does_not_hide_the_change_from_the_next_one(repo, relative):
    def rewrites(repo_root):
        atomic_write_text(Path("module.py") if relative else repo.root / "module.py", "X = 2\n")

    repo.run(reads_files)
    assert repo.is_replayed(reads_files)
    repo.run(rewrites, forget=False)
    assert not repo.run(reads_files, forget=False).cached


def test_an_installed_package_and_a_changed_setting_re_run_every_gate(repo, tmp_path, monkeypatch):
    packages = tmp_path / "site-packages"
    packages.mkdir()
    monkeypatch.setattr(sys, "path", [*sys.path, str(packages)])
    repo.run(reads_files)
    assert repo.is_replayed(reads_files)
    os.utime(packages, ns=(1, 1))
    assert not repo.is_replayed(reads_files)
    monkeypatch.setenv("PY_CI_SHARED_MAX_SCANNED_BYTES", "12345")
    assert not repo.is_replayed(reads_files)
    monkeypatch.setenv("PY_CI_SHARED_CLI", "1")  # how a run was started is not part of the verdict
    assert repo.is_replayed(reads_files)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


@pytest.mark.parametrize("folder", ["src/pkg/venv", "node_modules", ".claude/commands"])
def test_a_tracked_file_in_a_folder_that_is_left_out_counts(repo, folder):
    """A package may be called ``venv``. The gates judge what git tracks there, and the digest left the folder out by its name."""
    tracked, untracked = repo.root / folder / "m.py", repo.root / folder / "other.py"
    _write(tracked, "X = 1\n")
    repo.git("add", "-f", str(tracked))
    repo.run(reads_files)
    assert repo.is_replayed(reads_files)
    _write(tracked, "X = 2\n")
    assert not repo.is_replayed(reads_files)
    _write(untracked, "X = 1\n")
    repo.run(reads_files)
    _write(untracked, "X = 2\n")  # what nobody tracks there is a cache or another checkout
    assert repo.is_replayed(reads_files)


def test_an_ignored_file_is_not_read_and_still_counts(repo, monkeypatch):
    """A checkout can hold more ignored data than the machine has memory. Its size and time say that it changed."""
    _write(repo.root / ".gitignore", "data/\n")
    _write(repo.root / "data" / "big.bin", "0" * 1000)
    read = []
    real = gate_cache.read_bytes_cached
    monkeypatch.setattr(gate_cache, "read_bytes_cached", lambda path: read.append(Path(path).name) or real(path))
    repo.run(reads_files)
    assert sorted(set(read)) == [".gitignore", "module.py"]
    assert repo.is_replayed(reads_files)
    _write(repo.root / "data" / "big.bin", "0" * 1001)
    assert not repo.is_replayed(reads_files)


def test_a_large_file_is_read_in_blocks_and_has_the_same_digest(tmp_path, monkeypatch):
    path = tmp_path / "table.csv"
    path.write_bytes(b"0123456789" * 300_000)
    whole = gate_cache._content_digest(path, path.stat().st_size)
    monkeypatch.setattr(gate_cache, "_READ_WHOLE", 1000)
    monkeypatch.setattr(gate_cache, "read_bytes_cached", lambda _path: pytest.fail("the whole file at once"))
    assert gate_cache._content_digest(path, path.stat().st_size) == whole
    assert gate_cache._content_digest(tmp_path / "gone.csv", 5000) == b"<unreadable>"


def judges_after_the_repair(repo_root):
    """The second gate of a run."""


@pytest.mark.parametrize("name", ["module.py", "new_module.py"])
def test_a_pass_on_a_file_that_was_edited_during_the_run_does_not_stand_for_the_old_text(repo, name):
    """The digest is made before the first gate. The second one passed on the repaired file, and the old text, back after ``git stash``, had its PASS."""
    path = repo.root / name
    before = path.read_bytes() if path.exists() else None
    repo.run(reads_files)
    _write(path, "X = 'repaired'\n")
    repo.run(judges_after_the_repair, forget=False)
    if before is None:
        path.unlink()
    else:
        path.write_bytes(before)
    assert not repo.is_replayed(judges_after_the_repair)
    assert repo.is_replayed(reads_files)  # passed before the edit


def test_a_log_that_grows_during_the_run_does_not_matter(repo):
    """Git ignores it, so no gate judges it."""
    _write(repo.root / ".gitignore", "*.log\n")
    repo.run(reads_files)
    _write(repo.root / "run.log", "started\n")
    repo.run(judges_after_the_repair, forget=False)
    (repo.root / "run.log").unlink()
    assert repo.is_replayed(judges_after_the_repair)


def test_a_replayed_pass_says_what_was_not_checked(repo):
    """From the second run on the row said only that nothing had changed, and whoever read it believed that everything had been judged."""

    def checks_one_of_two(repo_root):
        add_note("the pin lag was NOT checked")

    assert repo.run(checks_one_of_two).note == "the pin lag was NOT checked"
    replayed = repo.run(checks_one_of_two)
    assert replayed.cached and replayed.note == "the pin lag was NOT checked"


def test_another_upstream_of_the_branch_re_runs_a_gate_that_reads_git(repo):
    """``git branch -u`` changes which commits ``@{upstream}..HEAD`` names. No ref and no file shows it, only git's configuration."""
    repo.git("branch", "base")
    repo.run(reads_index)
    assert repo.is_replayed(reads_index)
    repo.git("branch", "-u", "base")
    assert not repo.is_replayed(reads_index)


def test_an_argument_in_a_folder_that_is_left_out_is_not_remembered(repo):
    """``hooks_dir = ".git/hooks"``: a hook was changed there and the gate went on passing."""

    def reads_hooks(repo_root, hooks):
        """Reads *hooks*."""

    for left_out in (".git/hooks", repo.root / ".git" / "hooks", repo.root / ".claude", [".claude/commands/*.md"]):
        repo.run(reads_hooks, hooks=left_out)
        assert not repo.is_replayed(reads_hooks, hooks=left_out), left_out
    for a_word in ("node_modules/", ".git", "venv", ["__pycache__/", ".venv"]):  # what to leave out, not where to look
        repo.run(reads_hooks, hooks=a_word)
        assert repo.is_replayed(reads_hooks, hooks=a_word), a_word


def _link(link: Path, target: Path) -> None:
    """A junction on Windows, which is no symbolic link to Python, and a symbolic link elsewhere."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _unlink(link):
    """Take away what ``_link`` made: Windows sees a junction as a folder."""
    if os.name == "nt":
        os.rmdir(link)
    else:
        link.unlink()


def test_a_linked_folder_is_not_entered(repo, tmp_path):
    """A junction in ``src`` that leads to ``src`` was walked 32 times over, and one that leads to a data disk was read whole."""
    _write(repo.root / ".gitignore", "loop\ndata\n")
    (tmp_path / "disk").mkdir()
    (tmp_path / "other").mkdir()
    _write(tmp_path / "disk" / "big.bin", "0" * 1000)
    _link(repo.root / "loop", repo.root)
    _link(repo.root / "data", tmp_path / "disk")
    seen = [name for name, _, _ in gate_cache._stat_signature(repo.root)]
    assert [name for name in seen if "/" in name and "->" not in name] == []
    assert sorted(name.partition(" -> ")[0] for name in seen if "->" in name) == ["data", "loop"]
    repo.run(reads_files)
    assert repo.is_replayed(reads_files)
    _unlink(repo.root / "data")
    _link(repo.root / "data", tmp_path / "other")
    assert not repo.is_replayed(reads_files)


@pytest.mark.parametrize("content", ['{"passed": ["a", "b"]}', "[]", '{"passed": {"a": 1}}', '{"passed": {"a": {"clock": "2026-12-24"}}}', "not json"])
def test_an_older_or_damaged_store_reads_as_empty(repo, content):
    store = gate_cache._store_path(repo.root)
    store.write_text(content, encoding="utf-8")
    assert not repo.is_replayed(reads_files)
    assert repo.is_replayed(reads_files)
    assert [sorted(entry) for entry in json.loads(store.read_text(encoding="utf-8"))["passed"].values()] == [["inputs", "note"]]


def test_a_program_that_appears_on_the_path_re_runs_the_gate_that_looked_for_it_and_no_other(repo, tmp_path, monkeypatch):
    def looks_for_a_tool(repo_root):
        inputs.find_program("zz_probe_tool")

    tools = tmp_path / "tools"
    tools.mkdir()
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    repo.run(looks_for_a_tool)
    repo.run(reads_files)
    assert repo.is_replayed(looks_for_a_tool)
    for name in ("zz_probe_tool", "zz_probe_tool.bat"):
        (tools / name).write_text("", encoding="utf-8")
        (tools / name).chmod(0o755)
    assert not repo.is_replayed(looks_for_a_tool)
    assert repo.is_replayed(reads_files)
