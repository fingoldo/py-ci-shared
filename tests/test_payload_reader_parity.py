"""Tests for py_ci_shared.payload_reader_parity."""

from __future__ import annotations

import pytest

from py_ci_shared.payload_reader_parity import assert_payload_is_read, payload_parity

PAYLOAD = {
    "title": "Case",
    "urgent": True,
    "allergies": ["nuts"],
    "rows": [{"name": "Flu", "p": 1, "note": "n1"}, {"name": "Cold", "p": 2, "note": "n2"}],
    "plan": {"tests": ["x-ray"], "cost": 5},
}


def _render(payload) -> str:
    rows = "".join(f"{row['name']} {row['p']}\n" for row in payload["rows"])
    return payload["title"] + ("!" if payload["urgent"] else "") + rows + payload.get("author", "")


def test_what_the_document_leaves_out_and_what_nobody_fills():
    found = payload_parity(_render, [PAYLOAD])
    assert found.unread == ["allergies", "plan", "rows[].note"]
    assert found.missing == ["author"]
    with pytest.raises(AssertionError, match="allergies is not in the document"):
        assert_payload_is_read(_render, [PAYLOAD])
    declined = {"allergies": "on the first page", "plan": "a sheet of its own", "rows[0].note": "for the screen"}
    assert_payload_is_read(_render, [PAYLOAD], not_shown=declined, optional={"author": "only when signed"})


def test_a_reason_that_is_no_longer_needed():
    declined = {"allergies": "x", "plan": "x", "rows[].note": "x", "title": "x"}
    with pytest.raises(AssertionError, match="title is declined and need not be"):
        assert_payload_is_read(_render, [PAYLOAD], not_shown=declined, optional={"author": "x"})


def test_one_payload_that_shows_it_is_enough():
    hidden = {**PAYLOAD, "urgent": False}

    def render(payload) -> str:
        return _render(payload) + ("".join(payload["allergies"]) if payload["urgent"] else "") + payload.get("author", "")

    assert "allergies" not in payload_parity(render, [hidden, PAYLOAD]).unread
    assert payload_parity(render, [PAYLOAD, {**PAYLOAD, "author": "A"}]).missing == []


def test_the_payload_is_not_changed_and_has_to_be_there():
    before = repr(PAYLOAD)
    payload_parity(_render, [PAYLOAD])
    assert repr(PAYLOAD) == before
    with pytest.raises(AssertionError, match="nothing was compared"):
        assert_payload_is_read(_render, [{}])
