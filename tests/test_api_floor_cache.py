"""The api_floor result cache: a file whose bytes, floor and vermin version were analysed before is not analysed again."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from py_ci_shared import api_floor
from py_ci_shared._core import CorpusError


@pytest.fixture
def fake_vermin(tmp_path, monkeypatch):
    """Redirect the cache to a throwaway home and replace vermin by a recorder, which fails on the files named in the second list."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setattr(api_floor, "_vermin_version", lambda: "9.9")
    monkeypatch.setattr(api_floor, "_vermin_config", lambda target: target)
    calls: list[str] = []
    failing: list[str] = []

    def lines(path, source, config):
        calls.append(path)
        if path in failing:
            raise MemoryError("the paging file is too small")
        return ["3:1:!2:3.10:'str.removeprefix' member"] if source.startswith(b"NEW") else []

    monkeypatch.setattr(api_floor, "_vermin_lines", lines)
    return calls, failing


def _source(tmp_path: Path, name: str, text: str) -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _run(paths: "list[str]", target: str, *, allow_unparsed: bool = False) -> "list[tuple[str, int, str, str]]":
    """The hits of every file, and the gate's verdict on the ones that vermin had no answer for."""
    failed: "list[str]" = []
    hits = [hit for path in paths for hit in api_floor._run_vermin(path, target, api_floor._vermin_version(), failed)]
    api_floor._no_answer(api_floor._vermin_version(), failed, len(paths), allow_unparsed=allow_unparsed)
    return hits


def test_a_second_run_over_unchanged_files_does_not_start_vermin(tmp_path, fake_vermin):
    calls, _ = fake_vermin
    clean = _source(tmp_path, "clean.py", "x = 1\n")
    newer = _source(tmp_path, "newer.py", "NEW api used here\n")

    first = _run([clean, newer], "3.9")
    second = _run([clean, newer], "3.9")

    assert calls == [clean, newer], "the second run must come from the cache"
    assert second == first and [h[3] for h in first] == ["'str.removeprefix' member"]


def test_an_edited_file_is_analysed_again_and_its_neighbours_are_not(tmp_path, fake_vermin):
    calls, _ = fake_vermin
    stable = _source(tmp_path, "stable.py", "x = 1\n")
    edited = _source(tmp_path, "edited.py", "y = 1\n")
    _run([stable, edited], "3.9")
    calls.clear()

    Path(edited).write_text("NEW api now\n", encoding="utf-8")
    hits = _run([stable, edited], "3.9")

    assert calls == [edited], "only the changed file is sent to vermin"
    assert [h[3] for h in hits] == ["'str.removeprefix' member"]


def test_a_different_floor_is_a_different_cache_entry(tmp_path, fake_vermin):
    calls, _ = fake_vermin
    source = _source(tmp_path, "m.py", "x = 1\n")

    _run([source], "3.9")
    _run([source], "3.10")

    assert len(calls) == 2


def test_a_file_that_vermin_fails_on_is_named_and_not_remembered(tmp_path, fake_vermin, caplog):
    """Its empty answer went into the cache as "clean", for as long as the file stayed the same."""
    calls, failing = fake_vermin
    first, broken, last = (_source(tmp_path, f"{name}.py", f"NEW api {name}\n") for name in ("first", "broken", "last"))
    failing.append(broken)

    with pytest.raises(CorpusError, match=r"no answer for 1 of 3 file\(s\)") as error:
        _run([first, broken, last], "3.9")
    assert f"{broken}: MemoryError: the paging file is too small" in str(error.value)
    hits = _run([first, broken, last], "3.9", allow_unparsed=True)
    assert [h[0] for h in hits] == [first, last]
    assert broken in caplog.text

    failing.clear()
    calls.clear()
    assert [h[0] for h in _run([first, broken, last], "3.9")] == [first, broken, last]
    assert calls == [broken], "the answers for the other two are kept"


def test_a_corrupt_cache_entry_is_a_miss(tmp_path, fake_vermin):
    calls, _ = fake_vermin
    source = _source(tmp_path, "m.py", "x = 1\n")
    _run([source], "3.9")
    for entry in (tmp_path / "home").rglob("*.json"):
        entry.write_text("not json", encoding="utf-8")

    _run([source], "3.9")

    assert len(calls) == 2


@pytest.mark.parametrize(
    "printed", ["RuntimeError: If running `Processor.process()` outside of", "other.py:7:1:!2:3.12:'a' member", "{path}:::!2:3.12:'a' member"]
)
def test_a_line_that_is_no_answer_is_an_error(tmp_path, monkeypatch, printed):
    path = _source(tmp_path, "m.py", "x = 1\n")
    answer = SimpleNamespace(output_text=lambda: f"{path}:1:0:!2:3.11:'b' member\n" + printed.format(path=path) + "\n")
    monkeypatch.setattr("vermin.visit", lambda source, config, path: answer)
    with pytest.raises(ValueError, match="vermin printed"):
        api_floor._vermin_lines(path, b"x = 1\n", None)


def test_two_files_with_identical_bytes_each_report_under_their_own_path(tmp_path, fake_vermin):
    """The cache key is the file's bytes, so the stored result must not carry the first file's path."""
    first = _source(tmp_path, "first.py", "NEW api")
    second = _source(tmp_path, "second.py", "NEW api")

    _run([first], "3.9")
    hits = _run([second], "3.9")

    assert [h[0] for h in hits] == [second]
