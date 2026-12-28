"""``run_in_step`` hands one file to every gate before going on, and each gate still gets its own result."""

from __future__ import annotations

import gc
import os
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from py_ci_shared._core import lockstep, scan_python
from py_ci_shared.code_audit._base import _iter_py_files

pytest_plugins = ["pytester"]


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
    log: "list[tuple[str, str]]" = []
    root = _corpus(tmp_path)
    outcomes = lockstep.run_in_step({name: _gate(root, name, log) for name in "abc"})
    assert [name for name, _ in log] == sorted(name for name, _ in log)
    assert [outcomes[name].result() for name in "abc"] == [4, 4, 4]


def test_a_failing_gate_raises_for_its_own_result_only(tmp_path):
    root = _corpus(tmp_path)

    def broken() -> None:
        next(iter(scan_python(root, use_git=False)))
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
    exec("def by_global():\n    wanted()\n", vars(module))
    checks.keep_selected([SimpleNamespace(function=module.by_global, module=module)])
    assert wanted() == 4
    assert {gate for _, gate in log} == {"a"}
    assert other() == 4
    assert {gate for _, gate in log} == {"a", "b"}


_INDIRECT = """
import functools

def by_helper():
    assert found()

@functools.lru_cache
def found():
    return [n for n in range(2) if held.results()]

def by_lambda():
    return (lambda: direct())()
"""


def test_a_check_reached_through_a_helper_or_held_by_an_object_belongs_to_the_test(tmp_path, caplog):
    root = _corpus(tmp_path)
    log: "list[tuple[str, str]]" = []
    checks = lockstep.SharedPass()
    handles = {name: checks.add(_gate(root, name, log)) for name in ("held", "direct", "unused")}
    module = ModuleType("test_indirect")
    module.held = SimpleNamespace(results=handles["held"], shared_pass=checks, check_name=handles["held"].check_name)  # type: ignore[attr-defined]
    module.direct = handles["direct"]  # type: ignore[attr-defined]
    exec(_INDIRECT, vars(module))
    checks.keep_selected([SimpleNamespace(function=getattr(module, name), module=module) for name in ("by_helper", "by_lambda")])
    assert handles["held"]() == 4
    assert {gate for _, gate in log} == {"held", "direct"}
    assert not caplog.records
    assert handles["unused"]() == 4
    assert "walks its files alone" in caplog.text


def test_a_check_reached_through_a_function_of_a_neighbour_module_belongs_to_the_test(tmp_path):
    checks = lockstep.SharedPass()
    near, far, unused = (checks.add(_gate(tmp_path, name, [])) for name in ("near", "far", "unused"))
    modules = {name: ModuleType(name) for name in ("meta.test_a", "meta.test_b", "elsewhere.c")}
    vars(modules["meta.test_b"]).update(near=near)
    vars(modules["elsewhere.c"]).update(far=far, unused=unused)
    exec("def current():\n    return near()\n", vars(modules["meta.test_b"]))
    exec("def other():\n    return far()\n", vars(modules["elsewhere.c"]))
    vars(modules["meta.test_a"]).update(current=modules["meta.test_b"].current, other=modules["elsewhere.c"].other)
    exec("def test():\n    return current(), other()\n", vars(modules["meta.test_a"]))
    ((_, names),) = checks._uses([SimpleNamespace(function=modules["meta.test_a"].test, module=modules["meta.test_a"])])
    assert names == {near.check_name}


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


_SPLIT_SUITE = """
import os, pathlib
import pytest
from py_ci_shared._core.lockstep import SharedPass

gates = SharedPass()

def check(name):
    with open(pathlib.Path(__file__).with_name(f"ran-{os.getpid()}.txt"), "a") as out:
        out.write(f"{name}\\n")
    return name

handles = {}
for number in range(8):
    globals()[f"h{number}"] = gates.add(check, f"c{number}")

def test_two():
    assert (h0(), h1()) == ("c0", "c1")

def test_one_of_them():
    assert h1() == "c1"

@pytest.mark.xdist_group("gpu")
def test_grouped():
    assert h2() == "c2"

def test_not_selected():
    assert h7() == "c7"

def test_a(): assert h3() == "c3"
def test_b(): assert h4() == "c4"
def test_c(): assert h5() == "c5"
def test_d(): assert h6() == "c6"
"""


def test_xdist_workers_split_the_pass_and_run_each_check_once(pytester):
    pytest.importorskip("xdist")
    pytester.makeconftest("import pytest\nfrom test_split import gates\n\n@pytest.hookimpl(hookwrapper=True, tryfirst=True)\ndef pytest_collection_modifyitems(items):\n    gates.share_out(items)\n    yield\n    gates.keep_selected(items)\n")
    pytester.makeini("[pytest]\npythonpath = .\n")
    pytester.makepyfile(test_split=_SPLIT_SUITE)
    result = pytester.runpytest_subprocess("-n", "2", "--dist", "loadgroup", "-k", "not not_selected", "-p", "no:randomly", "--no-cov")
    result.assert_outcomes(passed=7)
    ran = [path.read_text().split() for path in pytester.path.glob("ran-*.txt")]
    assert len(ran) == 2
    assert sorted(name for names in ran for name in names) == [f"c{n}" for n in range(7)]  # c7 belongs to no selected test


def test_a_part_that_a_later_hook_splits_over_groups_is_reported(pytester):
    """A hook that groups some tests of a part after the split sends them to another worker, which runs the whole part again: 15 minutes in mlframe."""
    pytest.importorskip("xdist")
    pytester.makeconftest(
        "import pytest\nfrom test_split import gates\n\n@pytest.hookimpl(hookwrapper=True, tryfirst=True)\ndef pytest_collection_modifyitems(items):\n"
        "    gates.share_out(items)\n    for item in items:\n        if item.name == 'test_two':\n            item.add_marker(pytest.mark.xdist_group('late'))\n"
        "    yield\n    gates.keep_selected(items)\n"
    )
    pytester.makeini("[pytest]\npythonpath = .\n")
    pytester.makepyfile(test_split=_SPLIT_SUITE)
    result = pytester.runpytest_subprocess("-n", "2", "--dist", "loadgroup", "-p", "no:randomly", "--no-cov")
    result.assert_outcomes(passed=8, warnings=2)  # one from each worker
    result.stdout.fnmatch_lines(["*several xdist groups*late*test_two*"])


def test_the_parts_are_even_and_keep_the_checks_of_a_test_together():
    parts = lockstep._parts([{"a", "b"}, {"b", "c"}, {"d"}, {"e"}, {"f"}], 2, {})
    assert parts["a"] == parts["b"] == parts["c"] != parts["d"]
    assert sorted(parts.values()) == [0, 0, 0, 1, 1, 1]


def test_a_gate_of_many_checks_does_not_get_a_worker_as_full_as_the_others():
    """The code audit is a hundred scanners in one call: counted as one check, its worker ran on for minutes after the others were done."""
    from py_ci_shared.code_audit_meta import assert_no_new_code_audit_findings

    gates = lockstep.SharedPass()
    gates.add(assert_no_new_code_audit_findings, "src", "baseline.json")
    gates.add(assert_no_new_code_audit_findings, "tests", "baseline.json", checks=["bare_except", "sleep_then_assert"])
    gates.add(len, "abc")
    assert gates._weight["0"] > 50 and (gates._weight["1"], gates._weight["2"]) == (2, 1)
    parts = lockstep._parts([{"audit"}, *({f"c{n}"} for n in range(5))], 2, {"audit": 5})
    assert [name for name, part in parts.items() if part == parts["audit"]] == ["audit"]


@pytest.fixture
def parsed_files(monkeypatch) -> "list[str]":
    """The name of every file that is really parsed, with a parse cache that holds one small file."""
    from py_ci_shared._core import source

    monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", "0")
    source.clear_parse_cache()
    parsed: "list[str]" = []
    monkeypatch.setattr(source, "_on_parse", [lambda path: parsed.append(path.name)])
    return parsed


def test_the_gates_that_a_gate_starts_join_the_pass(tmp_path, parsed_files):
    root = _corpus(tmp_path)
    log: "list[tuple[str, str]]" = []

    def group() -> "list[int]":
        return [outcome.result() for outcome in lockstep.run_in_step({name: _gate(root, name, log) for name in "bc"}).values()]

    outcomes = lockstep.run_in_step({"a": _gate(root, "a", log), "group": group, "empty": lambda: lockstep.run_in_step({})})
    assert (outcomes["a"].result(), outcomes["group"].result(), outcomes["empty"].result()) == (4, [4, 4], {})
    assert [name for name, _ in log] == sorted(name for name, _ in log)
    assert sorted(parsed_files) == [f"m{index}.py" for index in range(4)]


def test_a_pass_with_per_file_checks_other_gates_and_the_code_audit_parses_each_file_once(tmp_path, parsed_files, monkeypatch):
    from py_ci_shared._core.perfile import FileCheck, checked_per_file, run_check
    from py_ci_shared.code_audit import registry

    monkeypatch.setattr(registry._scan_cache, "load", lambda *_: None)
    root = _corpus(tmp_path)
    for path in root.iterdir():
        os.utime(path, (1_700_000_000, 1_700_000_000))  # the cache does not trust the times of a file that was just written
    seen: "list[str]" = []

    def factory() -> FileCheck:
        return FileCheck(root, lambda parsed: seen.append(parsed.rel), lambda scan: scan.parsed_count, use_git=False)

    checks = lockstep.SharedPass()
    per_file = checks.add(checked_per_file(factory)(lambda: run_check(factory())))
    in_step = checks.add(_gate(root, "loop", []))
    audit = checks.add(registry.run_all_checked, root)
    assert (per_file(), in_step(), audit()) == (4, 4, ([], {}))
    assert len(seen) == 4
    assert sorted(parsed_files) == [f"m{index}.py" for index in range(4)]


def test_a_gate_that_says_it_is_heavy_weighs_that_much_in_the_pass() -> None:
    """Three workers of one mlframe run took 861, 670 and 544 s, because every gate counted the same."""
    from py_ci_shared._core.lockstep import SharedPass
    from py_ci_shared.code_audit_meta import assert_no_new_code_audit_findings
    from py_ci_shared.stub_signature_parity import assert_stub_signature_parity
    from py_ci_shared.unsafe_deserialization import assert_unsafe_deserialization

    gates = SharedPass()
    handles = [
        gates.add(assert_unsafe_deserialization, "src"),
        gates.add(assert_stub_signature_parity, root="tests"),
        gates.add(assert_no_new_code_audit_findings, "src", "baseline.json", checks=[f"scanner_{n}" for n in range(10)]),
    ]
    assert [gates._weight[handle.check_name] for handle in handles] == [1, 10, 8]
