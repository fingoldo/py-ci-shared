"""``run_checks`` parses each file once for every check and gives each check its own verdict."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from py_ci_shared._core import lockstep, perfile, scan
from py_ci_shared._core.perfile import FileCheck, checked_per_file, run_check, run_checks


def _corpus(tmp_path: Path) -> Path:
    for index in range(3):
        (tmp_path / f"m{index}.py").write_text(f"value = {index}\n", encoding="utf-8")
    return tmp_path


def _names_check(root: Path, seen: "list[str]") -> FileCheck:
    def visit(parsed) -> None:
        assert isinstance(parsed.tree, ast.Module)
        seen.append(parsed.rel)

    def finish(result) -> int:
        result.assert_ok()
        return result.parsed_count

    return FileCheck(root, visit, finish, use_git=False)


def test_each_file_is_parsed_once_for_all_checks(tmp_path, monkeypatch):
    root, parsed = _corpus(tmp_path), []
    real = scan.parse_source
    monkeypatch.setattr(scan, "parse_source", lambda path: (parsed.append(Path(path).name), real(path))[1])
    first: "list[str]" = []
    second: "list[str]" = []
    outcomes = run_checks({"a": lambda: _names_check(root, first), "b": lambda: _names_check(root, second)})
    assert [outcomes[name].result() for name in ("a", "b")] == [3, 3]
    assert parsed == ["m0.py", "m1.py", "m2.py"]
    assert first == second == ["m0.py", "m1.py", "m2.py"]


def test_a_failing_check_leaves_the_others_running(tmp_path):
    root = _corpus(tmp_path)
    seen: "list[str]" = []

    def failing() -> FileCheck:
        def visit(parsed) -> None:
            raise ValueError(parsed.rel)

        return FileCheck(root, visit, lambda result: None, use_git=False)

    outcomes = run_checks({"bad": failing, "good": lambda: _names_check(root, seen)})
    with pytest.raises(ValueError, match=r"m0\.py"):
        outcomes["bad"].result()
    assert outcomes["good"].result() == 3


def test_an_unparsable_file_and_the_floor_reach_the_check(tmp_path):
    root = _corpus(tmp_path)
    (root / "broken.py").write_text("def (:\n", encoding="utf-8")
    with pytest.raises(scan.UnparsedFilesError, match=r"broken\.py"):
        run_check(_names_check(root, []))
    check = _names_check(root, [])
    check.min_files = 10
    with pytest.raises(scan.EmptyScanError):
        run_check(check)


def test_finish_cannot_walk_files_it_does_not_hold(tmp_path):
    check = FileCheck(_corpus(tmp_path), lambda parsed: None, list, use_git=False)
    with pytest.raises(TypeError, match="visit"):
        run_check(check)


def test_a_shared_pass_runs_a_marked_gate_through_its_per_file_form(tmp_path, monkeypatch):
    root, seen, walked = _corpus(tmp_path), [], []

    @checked_per_file(_names_check)
    def gate(path, out):
        raise AssertionError("the shared pass must use the per-file form")

    def unmarked() -> str:
        return "ran"

    shared = lockstep.SharedPass()
    marked, plain = shared.add(gate, root, seen), shared.add(unmarked)
    monkeypatch.setattr(perfile, "record_files_read", walked.append)
    assert (marked(), plain()) == (3, "ran")
    assert walked == [3]
