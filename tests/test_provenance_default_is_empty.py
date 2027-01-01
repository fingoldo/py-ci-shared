"""Tests for py_ci_shared.provenance_default_is_empty."""

from __future__ import annotations

import pytest

from py_ci_shared.provenance_default_is_empty import assert_provenance_defaults_are_empty, find_facts_from_defaults

FIELDS = {"kind", "unit"}


def _found(tmp_path, source):
    (tmp_path / "a.py").write_text(source + "\n", encoding="utf-8")
    return [finding.rule for finding in find_facts_from_defaults(tmp_path, fields=FIELDS, use_git=False)]


@pytest.mark.parametrize(
    ("source", "rules"),
    [
        ('x = row.get("kind", "cohort")', ["read-default"]),
        ('row.setdefault("unit", "patient")', ["read-default"]),
        ('x = getattr(row, "kind", "cohort")', ["read-default"]),
        ('USUAL = "cohort"\nx = row.get("kind", USUAL)', ["read-default"]),
        ('x = row.get("kind", Kind.COHORT)', ["read-default"]),
        ('x = row.get("kind") or "cohort"', ["or-default"]),
        ('x = str(row.get("kind", "")).strip() or "cohort"', ["or-default"]),
        ('x = row.unit or "patient"', ["or-default"]),
        ('x = row["unit"] if "unit" in row else "patient"', ["or-default"]),
        ('x = {"unit": "patient", **row}', ["spread-default"]),
        ('def f(a, *, kind="cohort"): ...', ["declared-default"]),
        ('class Row:\n    unit: str = field(default="patient")', ["declared-default"]),
    ],
)
def test_found(tmp_path, source, rules):
    assert _found(tmp_path, source) == rules


@pytest.mark.parametrize(
    "source",
    [
        'x = row.get("kind", "")',
        'x = row.get("kind") or "Unstated"',
        'x = row.get("kind") or row.get("unit")',
        'x = row.get("colour", "red")',
        'x = {"unit": "patient", "name": row["name"], **more}',
        'x = {"unit": "patient", **licence(row)}',
        'x = {**row, "unit": "patient"}',
        "class Row:\n    unit: str",
        'x = row.get("unit", "visit")  # default-ok: this file counts visits only',
        '# default-ok: this file counts visits only\nx = row.get("unit", "visit")',
    ],
)
def test_near_misses(tmp_path, source):
    assert _found(tmp_path, source) == []


def test_the_message_and_the_arguments(tmp_path):
    (tmp_path / "a.py").write_text('x = row.get("kind", "cohort")\n', encoding="utf-8")
    with pytest.raises(AssertionError, match="kind becomes 'cohort' where nobody stated it"):
        assert_provenance_defaults_are_empty(tmp_path, fields=FIELDS, use_git=False)
    with pytest.raises(ValueError, match="fields"):
        find_facts_from_defaults(tmp_path, fields="kind", use_git=False)
