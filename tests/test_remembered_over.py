"""An answer worked out from several files is remembered for as long as each of them is the same."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from py_ci_shared._core.source import parse_file
from py_ci_shared._core.visit_cache import remembered_over


@pytest.fixture(autouse=True)
def _own_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.delenv("PY_CI_SHARED_NO_CACHE", raising=False)


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    long_ago = time.time() - 3600 + len(text)  # what was written just now may be written again within the same time stamp
    os.utime(path, (long_ago, long_ago))


def _ask(files: "list[Path]", caplog: Any, more: "tuple[Path, ...]" = ()) -> "tuple[Any, bool]":
    """The answer, and whether it was worked out."""
    given = tuple(files)
    caplog.clear()

    def make() -> "dict[str, int]":
        for path in more:
            path.read_text(encoding="utf-8")
        return {path.name: len(parse_file(path).body) for path in given}

    with caplog.at_level("DEBUG", logger="py_ci_shared._core.visit_cache"):
        answer = remembered_over(files, make, "root")
    return answer, not any("remembered answer" in line for line in caplog.messages)


def test_the_second_run_takes_the_answer_and_a_changed_file_makes_a_new_one(tmp_path, caplog):
    files = [tmp_path / "a.py", tmp_path / "b.py"]
    _write(files[0], "x = 1\n")
    _write(files[1], "x = 1\ny = 2\n")
    assert _ask(files, caplog) == ({"a.py": 1, "b.py": 2}, True)
    first, second = _ask(files, caplog), _ask(files, caplog)
    assert first == second == ({"a.py": 1, "b.py": 2}, False)
    assert first[0] is not second[0]  # nobody can change the answer of another
    _write(files[1], "x = 1\ny = 2\nz = 3\n")
    assert _ask(files, caplog) == ({"a.py": 1, "b.py": 3}, True)
    assert _ask(files[:1], caplog) == ({"a.py": 1}, True)  # other files are another question


def test_an_answer_that_reads_another_file_is_worked_out_every_time(tmp_path, caplog):
    files, other = [tmp_path / "a.py"], tmp_path / "other.txt"
    _write(files[0], "x = 1\n")
    _write(other, "text")
    assert [_ask(files, caplog, (other,))[1] for _ in range(3)] == [True, True, True]


def test_the_switch_turns_it_off(tmp_path, caplog, monkeypatch):
    _write(tmp_path / "a.py", "x = 1\n")
    assert _ask([tmp_path / "a.py"], caplog)[1]
    monkeypatch.setenv("PY_CI_SHARED_NO_CACHE", "1")
    assert _ask([tmp_path / "a.py"], caplog)[1]


def test_a_failure_goes_to_the_caller_and_is_not_remembered(tmp_path):
    _write(tmp_path / "a.py", "x = 1\n")

    def make() -> None:
        raise ValueError("no answer")

    for _ in range(2):
        with pytest.raises(ValueError, match="no answer"):
            remembered_over([tmp_path / "a.py"], make, "root")


def test_an_answer_within_an_answer_leaves_the_notes_of_the_outer_one(tmp_path, caplog):
    files, other = [tmp_path / "a.py", tmp_path / "b.py"], tmp_path / "other.txt"
    for path in (*files, other):
        _write(path, "x = 1\n")
    given = tuple(files)
    worked_out = "an answer is not remembered"

    def inner() -> int:
        return len(parse_file(given[0]).body)

    def outer() -> int:
        return remembered_over(given[:1], inner, "root") + len(parse_file(given[1]).body)

    def reads_more() -> int:
        text = other.read_text(encoding="utf-8")
        return remembered_over(given[:1], inner, "root") + len(text)

    with caplog.at_level("DEBUG", logger="py_ci_shared._core.visit_cache"):
        assert [remembered_over(files, outer, "root") for _ in range(2)] == [2, 2]
        assert not [line for line in caplog.messages if worked_out in line]
        caplog.clear()
        assert [remembered_over(files, reads_more, "root") for _ in range(2)] == [7, 7]
        assert len([line for line in caplog.messages if worked_out in line]) == 2
