"""Audit 2026-11-16 round 42 (core baseline semantics): one test per finding 42-T1..T5."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from py_ci_shared.baseline_ratchet import Baseline as RatchetBaseline
from py_ci_shared.meta_test_utils import findings_ratchet
from py_ci_shared._core.baseline import UNJUSTIFIED_MARKER, Baseline, is_unjustified
from py_ci_shared._core.errors import BaselineError


def _write(path: Path, data: object) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


# 42-T1: a growing refresh with no explicit new_note must not write a blank note that enforce accepts.
def test_grow_refresh_default_note_is_unjustified(tmp_path: Path) -> None:
    path = tmp_path / "c2.json"
    Baseline(path, gate="c2").regenerate(["k", "k"], grow=True)
    note = json.loads(path.read_text(encoding="utf-8"))["entries"]["k"]["note"]
    assert is_unjustified(note), note
    outcome = Baseline(path, gate="c2").enforce(["k", "k"])
    assert outcome.unjustified == ["k"]
    assert not outcome.ok


# 42-T2: a real key starting with "_" is kept by every reader, as _core does.
def test_underscore_key_kept_by_baseline_ratchet_bare_form(tmp_path: Path) -> None:
    _write(tmp_path / "x.json", {"_core/x.py: bad": "reason", "_comment": "meta"})
    assert RatchetBaseline("x", directory=str(tmp_path)).load() == {"_core/x.py: bad": "reason"}


@pytest.mark.parametrize("shape", ["bare", "accepted"])
def test_underscore_key_kept_by_findings_ratchet(tmp_path: Path, shape: str) -> None:
    entries = {"_core/x.py: bad": "reason", "_comment": "meta"}
    path = _write(tmp_path / "b.json", entries if shape == "bare" else {"accepted": entries})
    assert findings_ratchet(["_core/x.py: bad"], path) == ([], [])


# 42-T3: findings_ratchet reads a baseline the way the other readers do.
def test_findings_ratchet_accepts_bom(tmp_path: Path) -> None:
    path = tmp_path / "b.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"a": "reason"}).encode("utf-8"))
    assert findings_ratchet(["a"], path) == ([], [])


def test_findings_ratchet_rejects_duplicate_keys(tmp_path: Path) -> None:
    path = tmp_path / "b.json"
    path.write_text('{"a": "x", "a": "y"}', encoding="utf-8")
    with pytest.raises(BaselineError):
        findings_ratchet(["a"], path)


def test_findings_ratchet_rejects_marked_note(tmp_path: Path) -> None:
    path = _write(tmp_path / "b.json", {"accepted": {"a": UNJUSTIFIED_MARKER + ": explain"}})
    with pytest.raises(BaselineError, match=UNJUSTIFIED_MARKER):
        findings_ratchet(["a"], path)


# 42-T4: baseline_ratchet sees the marker and blank notes in the {"count","note"} shape too.
def test_ratchet_marker_in_dict_entry_fails(tmp_path: Path) -> None:
    _write(tmp_path / "x.json", {"accepted": {"k": {"count": 1, "note": UNJUSTIFIED_MARKER}}})
    code = RatchetBaseline("x", directory=str(tmp_path)).enforce({"k": "d"}, label="L", guidance="g")
    assert code == 1


@pytest.mark.parametrize("note", ["", None])
def test_ratchet_blank_note_fails(tmp_path: Path, note: object) -> None:
    _write(tmp_path / "x.json", {"accepted": {"k": note}})
    code = RatchetBaseline("x", directory=str(tmp_path)).enforce({"k": "d"}, label="L", guidance="g")
    assert code == 1


def test_ratchet_non_string_note_rejected(tmp_path: Path) -> None:
    _write(tmp_path / "x.json", {"accepted": {"k": 5}})
    with pytest.raises(ValueError):
        RatchetBaseline("x", directory=str(tmp_path)).load()


# 42-T5: a _core baseline whose gate or schema header does not match is refused on load.
def test_core_load_rejects_other_gate_header(tmp_path: Path) -> None:
    path = _write(tmp_path / "b.json", {"schema": 1, "gate": "A", "entries": {"k": {"count": 1, "note": "r"}}})
    with pytest.raises(BaselineError):
        Baseline(path, gate="B").load()


def test_core_load_rejects_newer_schema(tmp_path: Path) -> None:
    path = _write(tmp_path / "b.json", {"schema": 2, "gate": "B", "entries": {"k": {"count": 1, "note": "r"}}})
    with pytest.raises(BaselineError):
        Baseline(path, gate="B").load()


def test_core_load_accepts_matching_or_absent_gate(tmp_path: Path) -> None:
    path = _write(tmp_path / "b.json", {"schema": 1, "gate": "B", "entries": {"k": {"count": 1, "note": "r"}}})
    assert Baseline(path, gate="B").load()[0] == {"k": 1}
    path2 = _write(tmp_path / "c.json", {"entries": {"k": {"count": 1, "note": "r"}}})
    assert Baseline(path2, gate="B").load()[0] == {"k": 1}


# 42-U6: the documented refusal of a blank note works; a shape that holds no notes stays valid.
def test_findings_ratchet_rejects_a_blank_note(tmp_path: Path) -> None:
    path = _write(tmp_path / "b.json", {"accepted": {"a": "reason", "b": "  "}})
    with pytest.raises(BaselineError, match="1 entry with an empty note: 'b'"):
        findings_ratchet(["a", "b"], path)


@pytest.mark.parametrize("data", [["a", "b"], {"a": 1, "b": 1}])
def test_findings_ratchet_accepts_a_baseline_without_notes(tmp_path: Path, data: object) -> None:
    assert findings_ratchet(["a", "b"], _write(tmp_path / "b.json", data)) == ([], [])


# 42-U16: pruning one fixed entry must not demand a reason for every entry that was accepted without one.
@pytest.mark.parametrize(
    ("data", "kept"),
    [
        (["a", "b"], {"count": 1}),
        ({"a": 1, "b": 1}, {"count": 1}),
        ({"entries": {"a": {"count": 1}, "b": {"count": 1}}}, {"count": 1}),
        ({"entries": {"a": {"count": 1, "note": ""}, "b": {"count": 1, "note": ""}}}, {"count": 1, "note": ""}),
    ],
)
def test_a_shrinking_refresh_keeps_what_an_entry_had(tmp_path: Path, data: object, kept: object) -> None:
    path = _write(tmp_path / "b.json", data)
    baseline = Baseline(path, gate="g")
    assert baseline.enforce(["a", "b"]).ok
    assert baseline.enforce(["a"], refresh=True).refreshed
    outcome = baseline.enforce(["a"])
    assert outcome.ok, outcome.unjustified
    assert json.loads(path.read_text(encoding="utf-8"))["entries"] == {"a": kept}


def test_a_growing_refresh_marks_only_the_new_entry(tmp_path: Path) -> None:
    path = _write(tmp_path / "b.json", {"entries": {"a": {"count": 1, "note": ""}, "b": {"count": 1, "note": "kept"}}})
    Baseline(path, gate="g").regenerate(["a", "b", "c"], grow=True)
    notes = {key: entry["note"] for key, entry in json.loads(path.read_text(encoding="utf-8"))["entries"].items()}
    assert notes["a"] == "" and notes["b"] == "kept" and is_unjustified(notes["c"])
