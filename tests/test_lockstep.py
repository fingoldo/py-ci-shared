"""``run_in_step`` hands one file to every gate before going on, and each gate still gets its own result."""

from __future__ import annotations

import gc
from pathlib import Path
from types import SimpleNamespace

import pytest

from py_ci_shared._core import lockstep, scan_python
from py_ci_shared.code_audit._base import _iter_py_files


def _corpus(tmp_path: Path) -> Path:
    for index in range(4):
        (tmp_path / f"m{index}.py").write_text(f"value = {index}\n", encoding="utf-8")
    return tmp_path


def _gate(root: Path, name: str, log: "list[tuple[str, str]]"):
    def call() -> int:
        count = 0
        for parsed in scan_python(root, use_git=False):
            log.append((parsed.path.name, name))
            count += 1
        return count

    return call


def test_every_gate_sees_a_file_before_any_gate_sees_the_next(tmp_path):
    pytest.importorskip("greenlet")
    log: "list[tuple[str, str]]" = []
    root = _corpus(tmp_path)
    outcomes = lockstep.run_in_step({name: _gate(root, name, log) for name in "abc"})
    assert [name for name, _ in log] == sorted(name for name, _ in log)
    assert [outcomes[name].result() for name in "abc"] == [4, 4, 4]


def test_a_failing_gate_raises_for_its_own_result_only(tmp_path):
    root = _corpus(tmp_path)

    def broken() -> None:
        for _ in scan_python(root, use_git=False):
            pytest.fail("finding")

    outcomes = lockstep.run_in_step({"broken": broken, "fine": _gate(root, "fine", [])})
    assert outcomes["fine"].result() == 4
    with pytest.raises(pytest.fail.Exception, match="finding"):
        outcomes["broken"].result()


def test_without_greenlet_the_gates_run_one_after_another(tmp_path, monkeypatch):
    monkeypatch.setattr(lockstep, "greenlet", None)
    log: "list[tuple[str, str]]" = []
    root = _corpus(tmp_path)
    outcomes = lockstep.run_in_step({name: _gate(root, name, log) for name in "ab"})
    assert [gate for _, gate in log] == ["a"] * 4 + ["b"] * 4
    assert outcomes["b"].result() == 4


def test_a_gate_that_starts_its_second_loop_waits_for_the_others(tmp_path):
    pytest.importorskip("greenlet")
    log: "list[tuple[str, str]]" = []
    root = _corpus(tmp_path)

    def twice(name: str):
        def call() -> None:
            for loop in ("first", "second"):
                for parsed in scan_python(root, use_git=False):
                    log.append((loop, parsed.path.name))

        return call

    lockstep.run_in_step({name: twice(name) for name in "abc"})
    files = [f"m{index}.py" for index in range(4)]
    assert log == [(loop, file) for loop in ("first", "second") for file in files for _ in "abc"]


def test_a_shared_pass_runs_everything_once_on_the_first_result(tmp_path):
    root = _corpus(tmp_path)
    log: "list[tuple[str, str]]" = []
    checks = lockstep.SharedPass()
    first = checks.add(_gate(root, "a", log))
    second = checks.add(_gate(root, "b", log))
    assert log == []
    assert (second(), first(), second()) == (4, 4, 4)
    assert len(log) == 8


def test_the_scanners_of_code_audit_are_handed_their_files_in_step(tmp_path):
    pytest.importorskip("greenlet")
    root = _corpus(tmp_path)
    log: "list[str]" = []

    def walk() -> None:
        for path in _iter_py_files(root, frozenset()):
            log.append(path.name)

    lockstep.run_in_step({"a": walk, "b": walk})
    assert log == [f"m{index}.py" for index in range(4) for _ in "ab"]


def test_only_the_checks_of_the_selected_tests_run_together(tmp_path):
    root = _corpus(tmp_path)
    log: "list[tuple[str, str]]" = []
    checks = lockstep.SharedPass()
    wanted = checks.add(_gate(root, "a", log))
    other = checks.add(_gate(root, "b", log))

    module = SimpleNamespace(wanted=wanted, other=other)
    # A test reads its handle as a module global, so the function is compiled as one of a module.
    exec("def by_global():\n    wanted()\n", namespace := {})
    checks.keep_selected([SimpleNamespace(function=namespace["by_global"], module=module)])
    assert wanted() == 4
    assert {gate for _, gate in log} == {"a"}
    assert other() == 4
    assert {gate for _, gate in log} == {"a", "b"}


def test_a_scan_in_step_leaves_the_garbage_collector_on(tmp_path):
    for i in range(3):
        (tmp_path / f"m{i}.py").write_text("x = 1\n", encoding="utf-8")
    seen = []

    def gate():
        for _ in scan_python(tmp_path):
            pass

    def probe():
        seen.extend(gc.isenabled() for _ in lockstep.paced([tmp_path / f"m{i}.py" for i in range(3)], lambda p: p))

    for outcome in lockstep.run_in_step({"gate": gate, "probe": probe}).values():
        outcome.result()
    assert seen == [True, True, True]


def test_the_results_of_a_shared_pass_hold_no_trees_and_share_the_paths(tmp_path):
    root = _corpus(tmp_path)
    results = lockstep.run_in_step({name: lambda: scan_python(root, use_git=False) for name in ("a", "b")})
    first, second = (results[name].result() for name in ("a", "b"))
    assert [type(parsed).__name__ for parsed in first.files] == ["LazyParsedFile"] * 4
    assert all(one.path is two.path for one, two in zip(first.files, second.files))
