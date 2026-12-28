"""The on-disk cache of PASSED gate results: a repeat on an unchanged tree is not re-run, and nothing else is ever replayed."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import gate_cache, runner
from py_ci_shared._core.config import GateRun, RepoConfig

PACKAGE = Path(gate_cache.__file__).parents[1]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repository with one source file, a private cache directory, and a gate that records each call."""
    root = tmp_path / "repo"
    root.mkdir()
    (root / "module.py").write_text("X = 1\n", encoding="utf-8")
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "tmp"))
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.delenv(gate_cache.NO_CACHE_ENV, raising=False)
    calls: list[str] = []
    behaviour = {"outcome": "pass"}

    def fake_gate(**_kwargs):
        calls.append("call")
        if behaviour["outcome"] == "fail":
            raise AssertionError("seeded failure")

    monkeypatch.setattr(runner, "resolve_gate", lambda run: (fake_gate, 0.0))
    run = GateRun(name="fake", module="fake_module", entry=None, kwargs={})
    config = RepoConfig(repo_root=root, gates=(run,))
    return config, run, calls, behaviour


def test_a_repeat_on_an_unchanged_tree_is_not_re_run(repo):
    config, run, calls, _ = repo
    first = runner.run_gate(config, run)
    second = runner.run_gate(config, run)
    assert first.status == second.status == runner.PASSED
    assert calls == ["call"]
    assert "cached" in second.message


def test_a_changed_file_is_a_miss_once_the_shared_digests_are_forgotten(repo):
    config, run, calls, _ = repo
    runner.run_gate(config, run)
    (config.repo_root / "module.py").write_text("X = 2\n", encoding="utf-8")
    gate_cache.forget_tree_digests()
    runner.run_gate(config, run)
    assert calls == ["call", "call"]


def test_gates_of_one_process_share_one_tree_walk(repo, monkeypatch):
    config, run, calls, _ = repo
    walks: list[str] = []
    real = gate_cache._stat_entries

    def counting(path, rel_dir, out):
        if not rel_dir and not Path(path).samefile(PACKAGE):  # the package itself is looked at once per process, by whichever test is first
            walks.append(path)
        return real(path, rel_dir, out)

    monkeypatch.setattr(gate_cache, "_stat_entries", counting)
    gate_cache.forget_tree_digests()
    runner.run_gate(config, run)
    runner.run_gate(config, run)
    runner.run_gate(config, run)
    assert len(walks) == 1
    assert calls == ["call"]


def test_a_failure_is_never_replayed(repo):
    config, run, calls, behaviour = repo
    behaviour["outcome"] = "fail"
    assert runner.run_gate(config, run).status == runner.FAILED
    assert runner.run_gate(config, run).status == runner.FAILED
    assert calls == ["call", "call"]


def test_refresh_always_runs_the_gate(repo):
    config, run, calls, _ = repo
    runner.run_gate(config, run)
    runner.run_gate(config, run, refresh=True)
    assert calls == ["call", "call"]


def test_the_switch_turns_the_cache_off(repo, monkeypatch):
    config, run, calls, _ = repo
    monkeypatch.setenv(gate_cache.NO_CACHE_ENV, "1")
    runner.run_gate(config, run)
    runner.run_gate(config, run)
    assert calls == ["call", "call"]


def test_a_network_gate_is_never_cached(repo):
    config, _, calls, _ = repo
    run = GateRun(name="fake", module="fake_module", entry=None, kwargs={"network": True})
    runner.run_gate(config, run)
    runner.run_gate(config, run)
    assert calls == ["call", "call"]


def test_a_verdict_from_another_interpreter_is_not_replayed(tmp_path, monkeypatch):
    """40-F2: the key had no interpreter identity, so a PASS from one Python build replayed under another."""
    args = (tmp_path, "fake_module", None, {}, 0.0, "tree")
    monkeypatch.setattr(gate_cache, "_interpreter_identity", lambda: "CPython 3.9.13")
    old = gate_cache.key_for(*args)
    monkeypatch.setattr(gate_cache, "_interpreter_identity", lambda: "CPython 3.14.0")
    new = gate_cache.key_for(*args)
    assert old is not None and new is not None and old != new


def test_a_verdict_of_this_package_as_it_was_is_not_replayed(repo, monkeypatch, tmp_path):
    """An editable install changes without a new version: the repaired gate went on replaying the PASS of the broken one."""
    config, run, calls, _ = repo
    package = tmp_path / "py_ci_shared"
    for name in ("_core/gate_cache.py", "a_gate.py", "__pycache__/a_gate.cpython-311.pyc"):
        (package / name).parent.mkdir(parents=True, exist_ok=True)
        (package / name).write_text("X = 1\n", encoding="utf-8")
    monkeypatch.setattr(gate_cache, "__file__", str(package / "_core" / "gate_cache.py"))

    def judged_again() -> bool:
        before = len(calls)
        gate_cache._package_identity.cache_clear()  # as in the next process
        runner.run_gate(config, run)
        return len(calls) > before

    try:
        assert judged_again() and not judged_again()
        (package / "a_gate.py").write_text("X = 1  # repaired\n", encoding="utf-8")
        assert judged_again() and not judged_again()
        (package / "__pycache__" / "a_gate.cpython-311.pyc").write_text("compiled again", encoding="utf-8")
        assert not judged_again()
    finally:
        gate_cache._package_identity.cache_clear()


def test_the_suite_does_not_use_the_cache_of_the_user():
    assert not gate_cache.enabled()


def test_a_network_gate_whose_network_flag_is_only_a_signature_default_is_never_cached(repo, monkeypatch):
    """40-F1: a config table that omits ``network`` left the run cacheable, so a PASS that needed the network was replayed."""
    config, _, calls, _ = repo

    def network_by_default(repo_root, network: bool = True):
        calls.append("call")

    monkeypatch.setattr(runner, "resolve_gate", lambda run: (network_by_default, 0.0))
    run = GateRun(name="fake", module="fake_module", entry=None, kwargs={})
    runner.run_gate(config, run)
    runner.run_gate(config, run)
    assert calls == ["call", "call"]


def test_an_unwritable_cache_costs_only_the_next_run(repo, monkeypatch):
    config, run, calls, _ = repo

    blocker = config.repo_root / "not_a_directory"
    blocker.write_text("a file where the cache directory should be\n", encoding="utf-8")
    monkeypatch.setattr(gate_cache, "_store_path", lambda _root: blocker / "cache.json")
    assert runner.run_gate(config, run).status == runner.PASSED
    assert calls == ["call"]


def test_without_a_home_directory_every_run_is_a_real_one(repo, monkeypatch):
    """``Path.home()`` raises ``RuntimeError``, which ended every gate with an error although only the memory of the last run was missing."""
    config, run, calls, _ = repo

    def nobody(_cls):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr("pathlib.Path.home", classmethod(nobody))
    assert [runner.run_gate(config, run).status for _ in range(2)] == [runner.PASSED] * 2
    assert calls == ["call", "call"]


def test_a_home_directory_inside_the_repository_remembers_nothing(repo, monkeypatch):
    """``HOME=<repository>/.home``: the record itself changed the tree, so no entry was ever found again, and ``git status`` showed the file."""
    config, run, calls, _ = repo
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: config.repo_root / ".home"))
    assert [runner.run_gate(config, run).status for _ in range(2)] == [runner.PASSED] * 2
    assert calls == ["call", "call"] and not (config.repo_root / ".home").exists()


def test_a_repository_in_a_folder_whose_name_is_no_text(repo, tmp_path):
    """A folder name that is no UTF-8 reaches Python with a lone surrogate, and ``record`` failed to encode it."""
    root = tmp_path / "caf\udce9"
    try:
        root.mkdir()
    except (OSError, ValueError):
        pytest.skip("this file system takes only UTF-8 names")
    gate_cache.tree_digest(root)
    gate_cache.record(root, "key")
    assert gate_cache.lookup(root, "key") and not gate_cache.lookup(root, "other")


def test_the_tree_digest_ignores_agent_worktrees_under_dot_claude(tmp_path):
    """``.claude/worktrees`` holds complete repo copies; hashing them made a cache lookup cost tens of seconds (audit 48-F1)."""
    root = tmp_path / "repo"
    (root / ".claude" / "worktrees" / "x").mkdir(parents=True)
    (root / "module.py").write_text("X = 1\n", encoding="utf-8")
    copy = root / ".claude" / "worktrees" / "x" / "module.py"
    copy.write_text("X = 1\n", encoding="utf-8")
    assert not [entry for entry in gate_cache._stat_signature(root) if entry[0].startswith(".claude")]
    before = gate_cache.tree_digest(root)
    gate_cache.forget_tree_digests()
    copy.write_text("X = 2\n", encoding="utf-8")
    assert gate_cache.tree_digest(root) == before
    gate_cache.forget_tree_digests()


def test_a_verdict_from_another_tool_version_is_not_replayed(tmp_path, monkeypatch):
    """40-F2: the key carried no installed-tool version, so a verdict from one ruff or mypy replayed under another."""
    args = (tmp_path, "fake_module", None, {}, 0.0, "tree")
    monkeypatch.setattr(gate_cache, "_tool_identity", lambda: {"ruff": "0.16.10", "mypy": "2.1.0", "black": None})
    old = gate_cache.key_for(*args)
    monkeypatch.setattr(gate_cache, "_tool_identity", lambda: {"ruff": "0.17.0", "mypy": "2.1.0", "black": None})
    new = gate_cache.key_for(*args)
    assert old is not None and new is not None and old != new
