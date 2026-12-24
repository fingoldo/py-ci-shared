"""The ordinary life of a baseline ends green: findings are accepted, one of them is fixed, the refresh that the message names is run, and nothing else
has changed, so nothing may be red.

The refresh and the readers live in different modules, and each was right by its own tests: the refresh of a plain list wrote a blank note for each entry
that it kept, and ``findings_ratchet``, which reads such a list, refuses a blank note.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from py_ci_shared.baseline_ratchet import Baseline as RatchetBaseline
from py_ci_shared.meta_test_utils import findings_ratchet
from py_ci_shared._core.baseline import Baseline
from py_ci_shared._core.errors import BaselineError

_REASON = "kept: vendored code"
_COMMENT = "why this file exists"

# Every shape that the loader documents, with two accepted findings.
_WITHOUT_A_REASON: "dict[str, object]" = {
    "a list of keys": ["a", "b"],
    "key: count": {"a": 1, "b": 1},
    "entries without a note": {"schema": 1, "gate": "g", "entries": {"a": {"count": 1}, "b": {"count": 1}}},
}
_WITH_A_REASON: "dict[str, object]" = {
    "key: note": {"_comment": _COMMENT, "a": _REASON, "b": _REASON},
    "accepted": {"_comment": _COMMENT, "accepted": {"a": _REASON, "b": _REASON}},
    "entries with a reason": {"schema": 1, "gate": "g", "entries": {"a": {"count": 1, "note": _REASON}, "b": {"count": 1, "note": _REASON}}},
}
_BLANK: "dict[str, object]" = {
    "a blank note": {"entries": {"a": {"count": 1, "note": ""}, "b": {"count": 1, "note": ""}}},
    "a note of blanks": {"entries": {"a": {"count": 1, "note": "  "}, "b": {"count": 1, "note": "  "}}},
    "null for a note": {"entries": {"a": {"count": 1, "note": None}, "b": {"count": 1, "note": None}}},
}


def _core(path: Path, found: "list[str]") -> bool:
    return Baseline(path, gate="g").enforce(found).ok


def _findings(path: Path, found: "list[str]") -> bool:
    try:
        return findings_ratchet(found, path) == ([], [])
    except BaselineError:
        return False


def _ratchet(path: Path, found: "list[str]") -> bool:
    try:
        return RatchetBaseline(path.stem, directory=str(path.parent)).check(dict.fromkeys(found, "x"), label="g", guidance="")[0] == 0
    except ValueError:  # a shape that this reader does not know
        return False


_READERS: "dict[str, Callable[[Path, list[str]], bool]]" = {"_core.Baseline": _core, "findings_ratchet": _findings, "baseline_ratchet.Baseline": _ratchet}


def _accepting(path: Path, found: "list[str]") -> "list[str]":
    return [name for name, reads in _READERS.items() if reads(path, found)]


@pytest.mark.parametrize("shape", [*_WITHOUT_A_REASON, *_WITH_A_REASON])
def test_a_refresh_after_a_repair_ends_green_for_every_reader_that_was_green(tmp_path: Path, shape: str) -> None:
    path = tmp_path / "g.json"
    path.write_text(json.dumps({**_WITHOUT_A_REASON, **_WITH_A_REASON}[shape]), encoding="utf-8")
    green = _accepting(path, ["a", "b"])
    assert {"_core.Baseline", "findings_ratchet"} <= set(green)
    assert _accepting(path, ["a"]) == [], "a fixed finding has to be reported as long as the baseline names it"

    baseline = Baseline(path, gate="g", refresh_command="g --refresh")
    assert "g --refresh" in baseline.enforce(["a"]).message
    assert baseline.enforce(["a"], refresh=True).refreshed
    assert _accepting(path, ["a"]) == green


@pytest.mark.parametrize("shape", ["key: note", "accepted"])
def test_the_ratchet_baseline_lives_the_same_life(tmp_path: Path, shape: str) -> None:
    path = tmp_path / "g.json"
    path.write_text(json.dumps(_WITH_A_REASON[shape]), encoding="utf-8")
    baseline = RatchetBaseline("g", directory=str(tmp_path))
    assert _ratchet(path, ["a", "b"]) and not _ratchet(path, ["a"])
    baseline.regenerate({"a": "x"})
    assert _accepting(path, ["a"]) == list(_READERS)
    assert baseline.load() == {"a": _REASON}


def test_what_is_saved_without_notes_holds_none(tmp_path: Path) -> None:
    path = tmp_path / "g.json"
    Baseline(path, gate="g").save({"a": 1, "b": 2}, {"b": _REASON})
    assert json.loads(path.read_text(encoding="utf-8"))["entries"] == {"a": {"count": 1}, "b": {"count": 2, "note": _REASON}}
    assert _findings(path, ["a", "b"])


@pytest.mark.parametrize("note", _BLANK)
def test_a_note_that_somebody_left_blank_stays_one(tmp_path: Path, note: str) -> None:
    """``_core.Baseline`` accepts it on purpose: a gate that wants reasons has its refresh write the marker. The other two readers want one for each entry."""
    path = tmp_path / "g.json"
    path.write_text(json.dumps(_BLANK[note]), encoding="utf-8")
    assert _accepting(path, ["a", "b"]) == ["_core.Baseline"]
    Baseline(path, gate="g").regenerate(["a"])
    assert _accepting(path, ["a"]) == ["_core.Baseline"]
