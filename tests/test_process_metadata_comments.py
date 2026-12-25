"""Tests for py_ci_shared.process_metadata_comments."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.process_metadata_comments import assert_process_metadata_comments, find_process_metadata_comments

BOM = b"\xef\xbb\xbf"
WIDGET = b"// The reason stays (2026-08-23 state audit, finding 1).\nvoid build() {}\n"
REPORT = b"# Security\n\n## SEC-17 - P2 - The key is stored\n\ntext\n\n| ID | Title |\n|---|---|\n| UX-05 | nobody is told |\n\n## UTF-8 names\n"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


def _found(root: Path, **kwargs) -> list[tuple[str, int, str]]:
    return [(f.path, f.line, f.message) for f in find_process_metadata_comments(root, use_git=False, **kwargs)]


def test_reports_the_seeded_violation(tmp_path):
    root = _corpus(tmp_path, {"lib/a.dart": WIDGET})
    assert _found(root) == [("lib/a.dart", 1, "the comment holds the date 2026-08-23 (a date that is data stands in backticks)")]
    with pytest.raises(BaseException, match=r"lib/a.dart:1"):
        assert_process_metadata_comments(root, use_git=False)


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    root = _corpus(tmp_path, {"lib/a.dart": b"// The reason stays.\nfinal day = DateTime.parse('2026-08-23');\n"})
    assert _found(root) == []
    assert_process_metadata_comments(root, use_git=False)


@pytest.mark.parametrize(
    ("rel", "text", "line"),
    [
        ("lib/a.dart", b"/// Added 2026-08-21.\nclass A {}\n", 1),
        ("lib/a.dart", b"final a = 1; // since 2026-08-21\n", 1),
        ("lib/a.dart", b"final a = 'it is // no comment'; // since 2026-08-21\n", 1),
        ("e2e/a.ts", b"let a = 1\n// retracted on 2026-08-24:\n", 2),
        ("tool/a.sh", b"#!/bin/sh\n# Pre-push (2026-10-04 hooks standard).\n", 2),
        (".githooks/pre-push", b"#!/bin/sh\n# 2026-10-04 hooks standard\n", 2),
        ("Dockerfile", b"FROM x\n# From the toolkit, 2026-08-07.\n", 2),
        ("pubspec.yaml", b"name: a\n  # pinned (2026-08-22 dependency audit)\n", 2),
        ("mod.py", b'"""Verified 2026-08-23."""\nx = 1\n', 1),
        ("mod.py", b'"""The table.\n\nVerified 2026-08-23."""\nx = 1\n', 3),
        ("mod.py", b"x = 1  # measured 2026-08-23\n", 1),
        ("lib/l10n/app_en.arb", b'{\n  "a": "A",\n  "@a": {"description": "Added 2026-08-24: \\"a\\" was missing"}\n}\n', 3),
    ],
)
def test_every_kind_of_comment_is_read(tmp_path, rel, text, line):
    found = _found(_corpus(tmp_path, {rel: text}))
    assert [(r, n) for r, n, _ in found] == [(rel, line)]


@pytest.mark.parametrize(
    "comment",
    [
        "The server sends `2026-08-23`, or '2026-08-23' in quotes, or \"2026-08-23\".",
        "The report is audits/2026-08-23/state.md, recorded as answer_2026-08-23.json.",
        "See https://example.com/2026-08-23 and 2026-08-23T10:00:00Z.",
        "The interface version is 2026.08.23.1.",
        "The owner of the row reports its size; user reports are pages; a follow-up owner/date.",
        "UTF-8 and SHA-256 are no findings, and ABC-12 is one of another product.",
        "Every audit round has a folder; a finding of the list is a row.",
    ],
)
def test_data_and_plain_words_are_not_reported(tmp_path, comment):
    root = _corpus(tmp_path, {"lib/a.dart": f"// {comment}\n".encode(), "audits/2026-08-23/state.md": REPORT})
    assert _found(root) == []


@pytest.mark.parametrize("folder", ["audits/2026-08-23", "audits/implemented/2026-08-23", "docs/audits"])
def test_the_number_of_a_finding_counts_when_an_audit_of_the_repository_declares_it(tmp_path, folder):
    files = {"lib/a.dart": b"// The guard fires first (SEC-17).\n// UX-05: a line of its own.\n// ABC-12 is unknown here.\n"}
    assert _found(_corpus(tmp_path / "without", files)) == []
    found = _found(_corpus(tmp_path / "with", {**files, f"{folder}/security.md": REPORT}))
    assert [(n, m) for _, n, m in found] == [
        (1, "the comment holds SEC-17, a finding of this repository's audits"),
        (2, "the comment holds UX-05, a finding of this repository's audits"),
    ]


@pytest.mark.parametrize("words", ["owner report", "Owner's screenshot", "user feedback", "audit finding 4", "review round 3", "audit row A11Y-02"])
def test_who_reported_it_is_reported(tmp_path, words):
    found = _found(_corpus(tmp_path, {"lib/a.dart": f"// The badge is dim ({words}).\n".encode()}))
    assert [(n, m) for _, n, m in found] == [(1, f"the comment holds {words!r}")]


def test_generated_files_reports_and_skipped_paths_are_not_read(tmp_path):
    root = _corpus(
        tmp_path,
        {
            "lib/l10n/app_localizations_en.dart": WIDGET,
            "lib/a.g.dart": WIDGET,
            "audits/2026-08-23/try.py": b"# 2026-08-23\n",
            "test/fixtures/answer.py": b"# recorded 2026-08-23\n",
            "keep.sh": b"# fine\n",
        },
    )
    assert [r for r, _, _ in _found(root)] == ["test/fixtures/answer.py"]
    assert _found(root, skip=("test/fixtures/",)) == []


def test_the_baseline_accepts_what_is_there_and_not_one_note_more(tmp_path, monkeypatch):
    root = _corpus(tmp_path / "repo", {"lib/a.dart": WIDGET})
    baseline = tmp_path / "accepted.txt"
    monkeypatch.setenv("PY_CI_SHARED_REFRESH_ALLOW_GROW", "1")
    assert_process_metadata_comments(root, baseline_path=baseline, refresh=True, use_git=False)
    # The same comment wrapped in another way is the same note.
    _corpus(root, {"lib/a.dart": b"\n// The reason\n// stays (2026-08-23 state audit, finding 1).\nvoid build() {}\n"})
    assert_process_metadata_comments(root, baseline_path=baseline, use_git=False)
    _corpus(root, {"lib/a.dart": WIDGET + b"// again on 2026-08-24\n"})
    with pytest.raises(BaseException, match="2026-08-24"):
        assert_process_metadata_comments(root, baseline_path=baseline, use_git=False)


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    plain = _found(_corpus(tmp_path / "plain", {"lib/a.dart": WIDGET}))
    bom = _found(_corpus(tmp_path / "bom", {"lib/a.dart": BOM + WIDGET}))
    assert bom == plain and len(plain) == 1


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"broken.py": b"def broken(:\n", "ok.sh": b"# fine\n"})
    assert [(f.path, f.rule) for f in find_process_metadata_comments(root, use_git=False)] == [("broken.py", "unparsed-file")]
    with pytest.raises(BaseException, match=r"broken.py"):
        assert_process_metadata_comments(root, use_git=False)
    assert_process_metadata_comments(root, use_git=False, allow_unparsed=True)


def test_an_empty_corpus_fails_the_floor(tmp_path):
    root = _corpus(tmp_path, {"README.md": b"2026-08-23\n"})
    with pytest.raises(BaseException, match="expected at least 1"):
        assert_process_metadata_comments(root, use_git=False)
