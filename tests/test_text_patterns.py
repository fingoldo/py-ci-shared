"""text_patterns: which numbers are counts, and which words are found inside others."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from py_ci_shared.text_patterns import (
    assert_counts_read_thousands,
    assert_word_lists_have_borders,
    digits_only_counts,
    find_digits_only_counts,
    find_words_without_borders,
    words_without_borders,
)


@pytest.fixture(name="words")
def _words(tmp_path: Path) -> tuple[str, ...]:
    """A file of real words."""
    path = tmp_path / "words.md"
    path.write_text("Ache, trachea, pains, painful, pain, paint. Kid, kidney, fifteen. \u0411\u043e\u043b\u0438, \u044d\u043c\u0431\u043e\u043b\u0438\u044f", encoding="utf-8")
    return (str(path),)


@pytest.mark.parametrize(
    "pattern",
    [r"(\d+)\s+patients", r"(?P<n>\d+) (?:of|out of) (?:the )?(\d+)", r"\bn\s*=\s*(\d+)", r"(\d+)\s*/\s*(\d+)", r"(\d+)\s*\((\d+(?:\.\d+)?)\s*%\)", r"([0-9]+) (?:adult )?women"],
)
def test_a_count_of_bare_digits_is_reported(pattern: str) -> None:
    assert digits_only_counts(pattern)


@pytest.mark.parametrize("pattern", [r"(\d[\d,]*)\s+patients", r"(\d{1,3})\s+years", r"PMC(\d+)", r"(\d+(?:\.\d+)?)\s*%", r"\d+ patients", r"version (\d+)"])
def test_other_numbers_are_not(pattern: str) -> None:
    assert digits_only_counts(pattern) == []


def test_a_word_is_reported_with_the_word_it_is_found_in(words: tuple[str, ...]) -> None:
    assert words_without_borders("pain|ache|tender", words) == {"pain": "paint", "ache": "trachea"}
    assert words_without_borders(r"\b(?:pains?|aches?|tender)\b", words) == {}
    assert words_without_borders("baby|kid|teen", words) == {"kid": "kidney", "teen": "fifteen"}


def test_only_the_front_of_a_word_with_endings_is_judged(words: tuple[str, ...]) -> None:
    pain, chill, cough = "\u0431\u043e\u043b\u0438", "\u043e\u0437\u043d\u043e\u0431", "\u043a\u0430\u0448"
    assert list(words_without_borders(f"{pain}|{chill}|{cough}", words)) == [pain]
    assert words_without_borders(rf"\b{pain}|{chill}|{cough}", words) == {}


def test_the_way_a_pattern_is_used_counts(words: tuple[str, ...]) -> None:
    assert words_without_borders("pain|ache|kid", words, used=("match",)) == {"pain": "paint", "kid": "kidney"}
    assert words_without_borders("pain|ache|kid", words, used=("fullmatch",)) == {}
    assert words_without_borders("ache|PAIN|KID", words) == {"ache": "trachea"}
    assert words_without_borders("ache|PAIN|KID", words, re.IGNORECASE).keys() == {"ache", "PAIN", "KID"}
    assert words_without_borders("pain|ache", words) == {}


def test_the_gates_read_files_names_and_reasons(tmp_path: Path, words: tuple[str, ...]) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "a.py").write_text(
        "import re\nNUM = r'(\\d+)'\nA = re.compile(NUM + ' patients')\nB = own(rf'n = {NUM}')\n"
        "C = re.compile(NUM + ' women')  # digits-only-ok: our own message\nD = re.compile('pain|ache|kid')\n"
        "E = re.compile('pain|ache|kid')  # word-part-ok: the piece is meant\nF = re.compile('pain|ache|kid')\nF.fullmatch('x')\n",
        encoding="utf-8",
    )
    assert [one.line for one in find_digits_only_counts(source, readers=("own",), use_git=False)] == [3, 4]
    assert [one.line for one in find_digits_only_counts(source, use_git=False)] == [3]
    assert [one.line for one in find_words_without_borders(source, word_files=words, use_git=False)] == [6]
    with pytest.raises(AssertionError, match="1,386"):
        assert_counts_read_thousands(source, use_git=False)
    with pytest.raises(AssertionError, match="trachea"):
        assert_word_lists_have_borders(source, word_files=words, use_git=False)


def test_a_file_of_words_that_is_gone_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        words_without_borders("pain|ache|kid", (str(tmp_path / "gone.md"),))
