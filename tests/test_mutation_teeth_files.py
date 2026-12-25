"""Which files a mutation sweep may touch: its own copy of the repository, its own cache and its own checkpoint."""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from py_ci_shared import _mutation_cache, mutation_teeth
from py_ci_shared._mutation_checkpoint import SweepCheckpoint
from py_ci_shared.host_gate_lock import _probe_pid
from py_ci_shared.mutation_teeth import MutationHarnessError, MutationRun


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "mod.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (root / "test_mod.py").write_text("from mod import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8")
    return root


def _without_drive(path: Path) -> str:
    return path.as_posix()[len(path.drive) :]


@pytest.mark.parametrize("form", ["whole", "without the drive", "up and down again"])
def test_a_path_that_leads_to_the_real_file_is_refused(repo, form):
    """``sandbox / "/Temp/repo/mod.py"`` is the file of the checkout on Windows: the defect was planted there and never taken out again."""
    module = repo / "mod.py"
    path = {"whole": module.as_posix(), "without the drive": _without_drive(module), "up and down again": f"../{repo.name}/mod.py"}[form]
    before = module.read_bytes()
    with pytest.raises(MutationHarnessError, match="must be relative to `repo_root`"):
        mutation_teeth.assert_revert_fails_tests(path, "a + b", "a - b", ["test_mod.py"], repo)
    with pytest.raises(MutationHarnessError, match="must be relative to `repo_root`"):
        mutation_teeth.find_surviving_mutants(path, ["test_mod.py"], repo, use_cache=False)
    assert module.read_bytes() == before


# ---- the cache ----


def _run() -> MutationRun:
    return MutationRun(survivors=[], mutants_run=2, killed=2, truncated=False, candidates_total=2)


_NOT_A_CACHE = {
    "notes.md": b"# Notes\n\n- one\n",
    "list.json": b"[1, 2, 3]\n",
    "almost.json": b'{"a": 1,}\n',
    "settings.json": b'{\n    "theme": "dark",\n    "size": {"w": 3}\n}\n',
    "picture.png": b"\x89PNG\r\n\x1a\n\x00\xff",
}


@pytest.mark.parametrize("name", _NOT_A_CACHE)
def test_a_file_that_is_no_cache_is_neither_read_nor_replaced(tmp_path, caplog, name):
    path = tmp_path / name
    path.write_bytes(_NOT_A_CACHE[name])
    with caplog.at_level(logging.WARNING):
        assert mutation_teeth._load_cached_run(path, Path("mod.py"), "key") is None
    assert "cannot be read as a mutation cache" in caplog.text, "said before the sweep, not an hour later"
    with pytest.warns(UserWarning, match="is no mutation cache, delete it or name another file"):
        mutation_teeth._store_cached_run(path, Path("mod.py"), "key", _run())
    assert path.read_bytes() == _NOT_A_CACHE[name]


@pytest.mark.parametrize("before", [None, b"", b"{}\n", b'{"old.py": {"fingerprint": "f"}}\n'], ids=["no file", "empty", "no entry", "of an earlier version"])
def test_a_cache_is_extended(tmp_path, before):
    path = tmp_path / "cache" / "teeth.json"
    if before is not None:
        path.parent.mkdir()
        path.write_bytes(before)
    mutation_teeth._store_cached_run(path, Path("mod.py"), "key", _run())
    assert set(json.loads(path.read_text(encoding="utf-8"))) >= {"mod.py"} | ({"old.py"} if before and b"old" in before else set())
    replay = mutation_teeth._load_cached_run(path, Path("mod.py"), "key")
    assert replay is not None and replay.killed == 2 and mutation_teeth._load_cached_run(path, Path("mod.py"), "other key") is None


def test_waiting_for_the_lock_is_said_once(tmp_path, caplog):
    """The wait logged two warnings at every attempt, twenty times a second for up to a minute."""
    cache = tmp_path / "teeth.json"
    held, release = threading.Event(), threading.Event()

    def holder():
        with _mutation_cache._cache_lock(cache):
            held.set()
            release.wait(30)

    thread = threading.Thread(target=holder)
    thread.start()
    try:
        assert held.wait(30)
        with caplog.at_level(logging.WARNING), pytest.raises(TimeoutError), _mutation_cache._cache_lock(cache, timeout=0.4):
            pass
    finally:
        release.set()
        thread.join()
    assert [record.getMessage() for record in caplog.records] == [f"mutation teeth: another process is writing {cache}; waiting for it, 0.4 s at most"]
    caplog.clear()
    with caplog.at_level(logging.WARNING), _mutation_cache._cache_lock(cache):
        assert not caplog.records


# ---- the checkpoint ----


@pytest.mark.parametrize("text", ["VALUE = 1\n", '{"key": "k"}\n', '["key"]\n'])
def test_a_file_that_is_no_checkpoint_is_refused(tmp_path, repo, text):
    path = tmp_path / "source.py"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(MutationHarnessError, match="is no checkpoint of a sweep"):
        mutation_teeth.find_surviving_mutants("mod.py", ["test_mod.py"], repo, use_cache=False, checkpoint_path=path)
    assert path.read_text(encoding="utf-8") == text


def test_a_checkpoint_is_read_whatever_was_torn(tmp_path):
    path = tmp_path / "checkpoint.jsonl"
    first = SweepCheckpoint(path, "k")
    first.record("m1", {"survivors": 1}, {"seconds": 1.0})
    first.record("m2", {}, {"seconds": 1.0})
    whole = path.read_bytes()
    path.write_bytes(whole + '{"budget": {}, "filed": {}, "key": "k", "mutant": "é'.encode()[:-1])  # inside a character
    assert set(SweepCheckpoint(path, "k").done) == {"m1", "m2"}
    assert SweepCheckpoint(path, "another key").done == {}
    for torn in (whole[:20], b"", b"\n"):
        path.write_bytes(torn)
        assert SweepCheckpoint(path, "k").done == {}


# ---- the copy ----


def test_a_killed_sweep_leaves_its_copy_only_until_the_next_one(tmp_path, repo, monkeypatch):
    """The process of the sweep is ended from outside while the tests run, as a closed terminal or a cancelled job does."""
    temp = tmp_path / "temp"
    temp.mkdir()
    (repo / ".env").write_text("PASSWORD=hunter2\n", encoding="utf-8")
    started = tmp_path / "started"
    (repo / "test_mod.py").write_text(
        "import os, pathlib, time\nfrom mod import add\n\n\n"
        f"def test_add():\n    pathlib.Path({str(started)!r}).write_text(str(os.getpid()))\n    time.sleep(60)\n",
        encoding="utf-8",
    )
    code = f"from py_ci_shared.mutation_teeth import find_surviving_mutants as f\nf('mod.py', ['test_mod.py'], {str(repo)!r}, use_cache=False)\n"
    env = {**os.environ, "TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp), "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    sweep = subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 240  # a busy disk; the loop ends as soon as the sweep has written the file, or has ended itself
        while not (started.exists() and started.read_text()) and time.monotonic() < deadline and sweep.poll() is None:
            threading.Event().wait(0.05)
        assert started.exists() and started.read_text(), f"the sweep never reached the tests (exit code so far: {sweep.poll()})"
    finally:
        sweep.kill()
        sweep.wait()
    tests = int(started.read_text())
    os.kill(tests, signal.SIGTERM)  # they hold the folder for as long as they run
    deadline = time.monotonic() + 30
    while _probe_pid(tests, None) is not False and time.monotonic() < deadline:
        threading.Event().wait(0.05)
    left = [folder for folder in temp.iterdir() if folder.name.startswith("mutation_teeth_")]
    assert len(left) == 1 and (left[0] / "repo" / ".env").is_file()

    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    (repo / "test_mod.py").write_text("from mod import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8")
    mutation_teeth.assert_revert_fails_tests("mod.py", "a + b", "a - b", ["test_mod.py"], repo)
    assert not left[0].exists()
