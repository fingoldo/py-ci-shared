"""Tests for py_ci_shared.predicate_reads_every_collection."""

from __future__ import annotations

import pytest

from py_ci_shared.predicate_reads_every_collection import assert_predicates_read_every_collection, find_predicates_missing_a_collection

CLASSES = """
from typing import Optional

class Base:
    a: list[str]

class Out(Base):
    b: "list[str]"
    c: Optional[dict[str, int]]
    d: set[str]
    e: tuple[str, ...]
    name: str

    def empty(self):
        return not (self.a or self.b or self.c or self.d or self.e)
"""


def _found(tmp_path, body):
    (tmp_path / "m.py").write_text(CLASSES + "\n" + body + "\n", encoding="utf-8")
    return [f.message for f in find_predicates_missing_a_collection(tmp_path, use_git=False)]


@pytest.mark.parametrize(
    "body",
    [
        "def f(out: Out): return not (out.a or out.b or out.c or out.d)",
        "def f(out: 'Out'): return not out.a and not out.b and not out.c and not out.d",
        "def f(out: Optional[Out]): return bool(out.a or out.b or out.c or out.d)",
        "def f(out: Out | None): return any([out.a, out.b, out.c, out.d])",
        "def f(out): return not (out.a or out.b or out.c or out.d or out.name)",
        "def f():\n    out: Out = make()\n    return not (out.a or out.b or out.c or out.d)",
    ],
)
def test_a_field_is_left_out(tmp_path, body):
    if "out.name" in body:
        assert _found(tmp_path, body) == []  # not annotated, and no class has all of these as collections
        body = body.replace(" or out.name", "")
    assert _found(tmp_path, body) == ["f asks whether a Out is empty and leaves out e"]


@pytest.mark.parametrize(
    "body",
    [
        "def f(out: Out): return not (out.a or out.b or out.c or out.d or out.e)",
        "def f(out: Out): return not (out.a or out.b or out.c)",
        "def f(out: Out): return out.name and not (out.a or out.b or out.c or out.d)",
        "def f(out: Other): return not (out.a or out.b or out.c or out.d)",
        "def f(out: Out, x): return not (out.a or out.b or out.c or x.d)",
        "def f(out: Out):\n    # subset is meant: the text alone\n    return not (out.a or out.b or out.c or out.d)",
    ],
)
def test_left_alone(tmp_path, body):
    assert _found(tmp_path, body) == []


def test_the_gate_fails(tmp_path):
    _found(tmp_path, "def f(out: Out): return not (out.a or out.b or out.c or out.d)")
    with pytest.raises(pytest.fail.Exception, match="leaves out e"):
        assert_predicates_read_every_collection(tmp_path, use_git=False)
    assert_predicates_read_every_collection(tmp_path, min_fields=5, use_git=False)
