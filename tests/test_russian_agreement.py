"""Tests for py_ci_shared.russian_agreement."""

from __future__ import annotations

import sys

import pytest

from py_ci_shared.russian_agreement import RussianMorphologyMissingError, arb_texts, assert_russian_agrees, find_doubled_words, find_gender_faults


def test_doubled_words_are_found_in_every_branch():
    texts = {
        "a": "каждый из которых каждый из которых важен",
        "b": "{n, plural, one{он лидирует в в списке} other{нет нет, так}}",
        "c": "{n:он/они они} лидируют",
        "d": "он ведёт {n:лидирует/лидируют} в альтернативном альтернативном ряду",
        "e": "чуть чуть",
        "f": "сердце, сердце и сосуды",
        "g": "{n, plural, one{день} other{дня}} дня",
    }
    assert [p.split(":")[0] for p in find_doubled_words(texts)] == ["a", "d"]


def test_the_gender_of_the_noun_decides():
    pytest.importorskip("pymorphy3")
    texts = {
        "a": "Ни одна из указанных симптомов не найдена",
        "b": "Ни один из указанных симптомов не найден",
        "c": "одна из причин",
        "d": "{n, plural, one{каждое из этих правил} other{каждый из этих правил}}",
        "e": "один из пяти",
        "f": "один из врачей",
    }
    assert [p.split(":")[0] for p in find_gender_faults(texts)] == ["a", "d"]
    with pytest.raises(AssertionError, match="2 Russian text"):
        assert_russian_agrees(texts)
    assert_russian_agrees(texts, accepted={"a": "a quotation", "d": "a quotation"})


def test_without_the_dictionary_nothing_passes(monkeypatch):
    monkeypatch.setitem(sys.modules, "pymorphy3", None)
    with pytest.raises(RussianMorphologyMissingError, match="could not run"):
        assert_russian_agrees({"a": "один из домов"})


def test_no_text_proves_nothing(tmp_path):
    with pytest.raises(AssertionError, match="at least 1"):
        assert_russian_agrees({})
    (tmp_path / "a.arb").write_text('{"@@locale": "ru", "a": "да", "@a": {}}', encoding="utf-8")
    assert arb_texts(tmp_path / "a.arb") == {"a": "да"}
