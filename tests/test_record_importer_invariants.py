"""Tests for py_ci_shared.record_importer_invariants."""

from __future__ import annotations

import pytest

from py_ci_shared.record_importer_invariants import assert_importer_accounts_for_everything, importer_problems

SAMPLE = [
    {"kind": "drug", "name": "aspirin", "subject": "p1", "code": {"text": "ASA"}},
    {"kind": "problem", "name": "asthma", "subject": "p1", "code": {"text": "A"}},
]
FOREIGN = [{"kind": "drug", "name": "iron", "subject": "p2", "code": {"text": "Fe"}}]
ABSENT = [{"kind": "problem", "name": "none", "subject": "p1", "code": {"text": "-"}}]


def _careful(entries):
    facts, notes = [], []
    for entry in entries:
        code = entry.get("code") if isinstance(entry, dict) else None
        values = [entry.get("kind"), entry.get("name"), entry.get("subject"), code.get("text") if isinstance(code, dict) else None]
        if not all(isinstance(value, str) and value for value in values) or values[0] not in ("drug", "problem"):
            notes.append(f"left out: {entry!r}")
        elif values[2] != "p1":
            notes.append("another person")
        elif values[1] in ("none", "no such value"):
            notes.append("nothing stated")
        elif values not in facts:
            facts.append(values)
    return facts, notes


def test_a_careful_importer():
    assert_importer_accounts_for_everything(_careful, SAMPLE, foreign=FOREIGN, absent=ABSENT)


def test_a_careless_one():
    def careless(entries):
        facts = [entry["name"].upper() for entry in entries if entry["kind"] == "drug"]
        return {"drugs": facts, "first": facts[0] if facts else entries[0]["code"]["text"]}, []

    problems = importer_problems(careless, SAMPLE, foreign=FOREIGN, absent=[{**SAMPLE[0], "name": "none"}])
    kinds = {problem.split(":")[0] for problem in problems}
    assert kinds == {"TRACE", "REPEAT", "TYPE", "LOSS", "KEYS", "SUBJECT", "ABSENCE"}
    assert "TRACE: entry 1 leaves neither a fact nor a note" in problems
    assert "KEYS: subject is read by nothing" in problems
    assert "KEYS: subject is read by nothing" not in importer_problems(careless, SAMPLE, not_read={"subject": "one person in a file"})
    with pytest.raises(AssertionError, match="does not account for everything"):
        assert_importer_accounts_for_everything(careless, SAMPLE)


def test_the_order_of_the_entries():
    def first_wins(entries):
        return [entries[0]["name"]], []

    assert "ORDER: the entries the other way round give other facts" in importer_problems(first_wins, SAMPLE)


def test_nothing_to_compare():
    with pytest.raises(AssertionError, match="empty"):
        importer_problems(_careful, [])
    with pytest.raises(AssertionError, match="takes nothing over"):
        importer_problems(lambda entries: ([], ["all left out"]), SAMPLE)
