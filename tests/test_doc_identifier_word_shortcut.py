"""doc_identifier_parity searches the distinct words of the corpus, one file at a time, instead of the text (audit 2026-11-16 48-T4)."""

from __future__ import annotations

from pathlib import Path

from py_ci_shared import doc_identifier_parity as dip


def test_what_is_present_is_what_a_substring_search_finds(tmp_path: Path) -> None:
    """Whole words, parts of words, flags, absent tokens and neighbours of non-ASCII letters get the answer the text itself gives."""
    corpus = "\n".join(f"line {i} uses name_{i} and --alpha-{i}, caf\u00e9-{i}" for i in range(400)) + "\ndef alpha_beta():\n    return --dry-run\n"
    tokens = [f"name_{i}" for i in range(0, 600, 7)] + ["alpha_beta", "lpha_bet", "--dry", "--alpha-3", "--alpha-900", "gamma_delta", "ame_1", "caf\u00e9-9"]
    path = tmp_path / "a.py"
    path.write_text(corpus, encoding="utf-8")
    assert dip._present(tokens, [path]) == {token: token in corpus for token in tokens}


def test_the_words_of_a_file_are_the_ascii_runs_of_its_text() -> None:
    assert dip._pieces("foo_bar-baz qux.rty(x)\n--dry-run=1") == {b"foo_bar-baz", b"qux", b"rty", b"x", b"--dry-run", b"1"}
    assert dip._pieces("") == set()


def test_only_a_token_that_is_no_word_anywhere_is_searched_in_the_texts(tmp_path: Path, monkeypatch) -> None:
    """The second look at every file is for the few tokens that the words did not answer."""
    (tmp_path / "a.py").write_text("first_known_name = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("second_known_name = 1\n", encoding="utf-8")
    doc = tmp_path / "README.md"
    doc.write_text("`first_known_name` `second_known_name` `third_absent_name`\n", encoding="utf-8")
    searched = []
    real = dip._inside
    monkeypatch.setattr(dip, "_inside", lambda text, tokens: searched.append(tokens) or real(text, tokens))
    found = dip.find_absent_doc_identifiers(tmp_path, doc_files=[doc], corpus_files=[tmp_path / "a.py", tmp_path / "b.py"])
    assert searched == [("third_absent_name",)] * 2
    assert len(found) == 1 and "third_absent_name" in found[0]
