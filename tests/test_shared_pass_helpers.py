"""Helpers of the shared pass that a wrong answer of would show only in a big repository or in a second run."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from py_ci_shared import _gate_run, unresolved_module_attributes
from py_ci_shared._core import Finding, UnparsedFilesError
from py_ci_shared._core.errors import EmptyScanError
from py_ci_shared._core.gate_scan import findings_under
from py_ci_shared._core.lockstep import SharedPass
from py_ci_shared._core.perfile import FileCheck, checked_per_file, collected_over, run_check
from py_ci_shared._core.visit_cache import _Remembered
from py_ci_shared._core.visit_state import Collected
from py_ci_shared.code_audit.dead_import import _importing_files, _is_consumed_by_another_files_from_import
from py_ci_shared.kwarg_forwarding import _defined_where, _file_facts
from py_ci_shared.pytest_markers import _used_check
from py_ci_shared.vacuous_loop_assertions import find_floorless_loops


def _write(root: Path, **files: str) -> Path:
    for name, text in files.items():
        (root / f"{name}.py").write_text(text, encoding="utf-8")
    return root


def _remembered(files: int) -> _Remembered:
    return _Remembered("identity", "state", Collected(lambda: None), files)


def test_all_files_are_placed_at_once_as_one_after_the_other():
    names = {place: 1000 - 7 * place for place in range(40)}
    before = _remembered(40)
    for place in range(0, 40, 2):  # every second file was seen, every fourth gave something
        before.learned(place, f"given {place % 8}".encode() if place % 4 == 0 else before.nothing)
    data = before.dump(names, set(names.values()))
    now = {place: names[(place + 3) % 40] for place in range(40)}  # the files stand elsewhere in the next walk, and three are new
    now.update({0: 1, 1: 2, 2: 3})

    from py_ci_shared._core.folders import Listing

    one_by_one, at_once = _remembered(40), _remembered(40)
    for check in (one_by_one, at_once):
        check.load(data, Listing())
    for place, name in now.items():
        one_by_one.place(place, name)
    at_once.place_all({name: place for place, name in now.items()}, {})
    assert at_once.known == one_by_one.known and sum(at_once.known) > 10
    assert at_once.facts == one_by_one.facts
    given = [at_once.of(place) for place in range(40)]
    assert given == [one_by_one.of(place) for place in range(40)] and len(set(given)) == 3


def test_a_check_that_was_broken_off_runs_once_more_without_the_cache(tmp_path, monkeypatch):
    """A visit that changed something and then failed cannot be taken back: the check starts from the beginning, and its answer is the one without a cache."""
    home = str(tmp_path / "home")
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    monkeypatch.delenv("PY_CI_SHARED_NO_CACHE", raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    _write(repo, a="x = 1\n", b="y = 2\n")
    begun: "list[int]" = []

    def check() -> FileCheck:
        begun.append(1)
        seen = {"files": 0}

        def visit(parsed: Any) -> None:
            seen["files"] += 1  # a count in place is nothing that a run can add up again
            if parsed.rel == "b.py":
                raise ValueError(f"file {seen['files']} is a bad one")

        return FileCheck(repo, visit, lambda scan: None, use_git=False)

    @checked_per_file(check)
    def gate() -> None:
        run_check(check())

    shared = SharedPass()
    shared.add(int)
    with pytest.raises(ValueError, match="file 2 is a bad one"):
        shared.add(gate)()
    assert 1 <= len(begun) <= 2


def test_collected_over_gives_the_items_in_order_and_counts_the_files(tmp_path):
    _write(tmp_path, b="x = 1\ny = 2\n", a="z = 3\n", broken="def\n")
    found, scan = collected_over(tmp_path, lambda parsed: [f"{parsed.rel}:{node.lineno}" for node in parsed.tree.body], use_git=False)
    assert found == ["a.py:1", "b.py:1", "b.py:2"]
    assert scan.parsed_count == 2 and [problem.rel for problem in scan.unparsed] == ["broken.py"]
    with pytest.raises(TypeError, match="finish"):
        list(scan)


def test_findings_under_sorts_skips_and_refuses_what_it_cannot_judge(tmp_path):
    _write(tmp_path, b="x = 1\n", a="x = 1\n", skipped="x = 1\n")

    def twice(parsed: Any) -> "list[Finding]":
        return [Finding(parsed.rel, 1, "rule", "message")] * 2

    asked: "dict[str, Any]" = {"order": lambda f: f.path, "min_files": 1, "allow_unparsed": False, "use_git": False}
    assert [f.path for f in findings_under(tmp_path, twice, **asked)] == ["a.py", "a.py", "b.py", "b.py", "skipped.py", "skipped.py"]
    assert [f.path for f in findings_under(tmp_path, twice, **asked, exclude=("skip",), unique=True)] == ["a.py", "b.py"]
    with pytest.raises(EmptyScanError):
        findings_under(tmp_path, twice, **{**asked, "min_files": 9})
    _write(tmp_path, broken="def\n")
    with pytest.raises(UnparsedFilesError):
        findings_under(tmp_path, twice, **asked)
    assert len(findings_under(tmp_path, twice, **{**asked, "allow_unparsed": True})) == 6


def test_the_folders_of_a_scan_know_a_broken_link(tmp_path):
    _write(tmp_path, there="")
    (tmp_path / "package").mkdir()
    try:
        os.symlink(tmp_path / "gone.py", tmp_path / "link.py")
    except OSError:
        pytest.skip("this account may not make links")
    disk = unresolved_module_attributes._Disk()
    assert disk.entries(str(tmp_path)) == {"there.py": False, "package": True, "link.py": None}
    assert disk.is_file(tmp_path / "there.py")
    assert not any(disk.is_file(tmp_path / name) for name in ("link.py", "package", "none.py", "THERE.py"))
    assert disk.entries(str(tmp_path / "none")) == {}


def test_the_markers_of_a_file_with_a_syntax_error_are_used_too(tmp_path):
    mark = "pytest." + "mark"  # whole, it would be a marker of this file
    _write(tmp_path, a=f"import pytest\npytestmark = {mark}.slow\n", b=f"import pytest\n@{mark}.gpu\ndef (\n", c="x = 1\n")
    files = [tmp_path / name for name in ("a.py", "b.py", "c.py")]
    got: "list[dict[str, list[str]]]" = []
    run_check(_used_check(files, tmp_path, allow_unparsed=False, give=got.append))
    assert got == [{"slow": ["a.py"], "gpu": ["b.py"]}]


def test_a_name_is_consumed_by_the_import_of_another_file_only():
    a, b = Path("a.py"), Path("b.py")
    importing = _importing_files({"one", "two", "three"}, {a: {"one", "two"}, b: {"two", "other"}})
    assert importing == {"one": [a], "two": [a, b], "three": []}
    assert [_is_consumed_by_another_files_from_import(name, a, importing) for name in ("one", "two", "three")] == [False, True, False]


def test_a_function_that_two_files_define_is_not_followed_through_a_module(tmp_path):
    _write(tmp_path, a="def once(): ...\ndef twice(): ...\n", b="def twice(): ...\n")
    found, _ = collected_over(tmp_path, lambda parsed: [_file_facts(parsed)], use_git=False)
    files = {file.path: file for file in found}
    defined = _defined_where(files)
    assert {name: [key for key, _ in found] for name, found in defined.items()} == {"once": ["a.py::once"], "twice": ["a.py::twice", "b.py::twice"]}


def test_a_loop_belongs_to_the_scope_that_holds_its_statement(tmp_path):
    body = "for x in items():\n{0}    assert x\n"
    _write(
        tmp_path,
        test_a="def items():\n    return []\n\n\ndef test_outer():\n    def inner():\n        " + body.format("        ") + "    inner()\n\n\nclass TestIt:\n    " + body.format("    "),
    )
    found = find_floorless_loops([tmp_path / "test_a.py"], tmp_path)
    assert [loop.lineno for loop in found] == [7]  # that of the class body runs at import and is no test


def test_the_scan_of_a_check_refuses_to_name_its_files(tmp_path):
    """An empty list would read as "no file": a gate that counts them would report that it read nothing."""
    _write(tmp_path, a="x = 1\n", b="y = 2\n")
    _, scan = collected_over(tmp_path, lambda parsed: (), use_git=False)
    with pytest.raises(TypeError, match="parsed_count"):
        len(scan.files)
    assert "checked=2" in repr(scan)


def test_the_note_of_a_passing_gate_counts_the_files_of_a_check(tmp_path, monkeypatch):
    _write(tmp_path, a="x = 1\n", b="y = 2\n")
    _, scan = collected_over(tmp_path, lambda parsed: (), use_git=False)
    notes: "list[str]" = []
    monkeypatch.setattr(_gate_run, "add_note", notes.append)
    _gate_run.enforce_findings([], scan, gate="g", flag="--f", min_files=1, baseline_path=None, refresh=None, request=None, guidance="")
    assert len(notes) == 1 and "2" in notes[0]
