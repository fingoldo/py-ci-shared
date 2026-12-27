"""doc_identifier_parity searches the distinct words of the corpus, one file at a time, instead of the text (audit 2026-11-16 48-T4)."""

from __future__ import annotations

from pathlib import Path

from py_ci_shared import doc_identifier_parity as dip


def test_membership_equals_a_substring_search_of_the_text() -> None:
    """Whole words, parts of words, flags, absent tokens and neighbours of non-ASCII letters get the answer the text itself gives."""
    corpus = "\n".join(f"line {i} uses name_{i} and --alpha-{i}, caf\u00e9-{i}" for i in range(400)) + "\ndef alpha_beta():\n    return --dry-run\n"
    tokens = [f"name_{i}" for i in range(0, 600, 7)] + ["alpha_beta", "lpha_bet", "--dry", "--alpha-3", "--alpha-900", "gamma_delta", "ame_1", "caf\u00e9-9"]
    assert dip._membership(tokens, dip._words(corpus)) == {token: token in corpus for token in tokens}


def test_the_corpus_is_read_one_file_at_a_time(tmp_path: Path, monkeypatch) -> None:
    """No call sees the text of two files, and a name in any one of them counts."""
    (tmp_path / "a.py").write_text("first_known_name = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("second_known_name = 1\n", encoding="utf-8")
    doc = tmp_path / "README.md"
    doc.write_text("`first_known_name` `second_known_name` `third_absent_name`\n", encoding="utf-8")
    texts = []
    real = dip._words
    monkeypatch.setattr(dip, "_words", lambda text: texts.append(text) or real(text))
    found = dip.find_absent_doc_identifiers(tmp_path, doc_files=[doc], corpus_files=[tmp_path / "a.py", tmp_path / "b.py"])
    assert len(texts) == 2
    assert len(found) == 1 and "third_absent_name" in found[0]
