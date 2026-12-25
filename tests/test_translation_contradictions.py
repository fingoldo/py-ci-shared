"""Tests for py_ci_shared.translation_contradictions."""

from __future__ import annotations

import json

import pytest

from py_ci_shared.translation_contradictions import assert_translations_agree, find_contradicting_translations


@pytest.mark.parametrize(
    ("en", "ru", "found"),
    [
        ("The evidence is stronger", "Доказательства слабее", 1),
        ("The evidence is stronger", "Доказательства сильнее", 0),
        ("Less reliable than a trial", "Менее надёжно, чем испытание", 0),
        ("More reliable than a trial", "Менее надёжно, чем испытание", 1),
        ("A higher or lower dose", "Доза ниже", 0),
        ("More weak evidence", "Более слабые доказательства", 0),
        ("Red flags", "Тревожные признаки", 0),
        ("Red flags", "Важные признаки", 1),
    ],
)
def test_direction_and_terms(en, ru, found):
    assert len(find_contradicting_translations(("en", {"a": en}), ("ru", {"a": ru}), terms={"red flag": ["тревожн", "красн"]})) == found


def test_catalogues(tmp_path):
    for name, text in {"en": "higher", "ru": "ниже"}.items():
        (tmp_path / name).write_text(json.dumps({"a": text, "@a": {}}), encoding="utf-8")
    paths = {"en": tmp_path / "en", "ru": tmp_path / "ru"}
    with pytest.raises(AssertionError, match="points one way"):
        assert_translations_agree(paths)
    assert_translations_agree(paths, accepted={"a": "the scale runs the other way"})
    with pytest.raises(AssertionError, match="no fault any more"):
        assert_translations_agree(paths, accepted={"a": "the scale runs the other way", "b": "old"})
    with pytest.raises(AssertionError, match="at least 2"):
        assert_translations_agree(paths, min_pairs=2)
