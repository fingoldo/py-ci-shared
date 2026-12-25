"""Unit tests for the shared audit-round format checks, on real scratch audit trees."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from py_ci_shared.audit_round_format import (
    absence_comparisons,
    assert_no_whole_file_absence_claims,
    assert_rounds_countable,
    assert_rounds_filed,
    assert_tracker_statuses_countable,
    closing_word,
    finding_problems,
    is_whole_file_read,
    round_filing_problems,
    status_problems,
    tracker_status_cells,
)


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    return path


class TestTrackerStatuses:
    def test_a_plain_and_a_qualified_status_both_count_only_in_the_bold_form(self, tmp_path):
        tracker = _write(
            tmp_path / "TRACKER.md",
            """
            | Status | Sev | Finding |
            | **RESOLVED** | P1 | `A-1` x |
            | **RESOLVED** (5/6) | P2 | `A-2` y |
            | RESOLVED | P2 | `A-3` plain spelling |
            | **RESOLVED (mechanism) / DEFERRED (policy)** | P3 | `A-4` z |
            """,
        )

        problems, parsed = status_problems(tracker)

        assert parsed.count("RESOLVED") == 2
        assert len(problems) == 2, problems  # the plain spelling, and the fused word nothing counts

    def test_a_fifth_word_fails_and_a_parse_of_nothing_fails(self, tmp_path):
        tracker = _write(tmp_path / "TRACKER.md", "| **DONE** (RESOLVED) | P1 | `A-1` x |\n")
        with pytest.raises(pytest.fail.Exception, match="outside"):
            assert_tracker_statuses_countable(tracker)
        with pytest.raises(pytest.fail.Exception, match="parsed"):
            assert_tracker_statuses_countable(_write(tmp_path / "EMPTY.md", "| a | b |\n"))


class TestRoundFiles:
    def test_an_addendum_at_the_finding_level_and_a_missing_disposition_are_reported(self, tmp_path):
        rnd = tmp_path / "audits" / "2026-09-05"
        _write(
            rnd / "01_sql.md",
            """
            ### SQL-1 (P2) -- ok
            **Disposition:** RESOLVED.

            ### SQL-2 (P3) -- no disposition here

            ### SQL-1 addendum, 2026-09-07: more
            text
            """,
        )

        problems = finding_problems(rnd / "01_sql.md")

        assert any("SQL-2 has no disposition" in p for p in problems)
        assert any("addendum" in p for p in problems)

    def test_a_quoted_heading_inside_a_fence_is_not_a_finding(self, tmp_path):
        rnd = tmp_path / "audits" / "2026-09-05"
        _write(rnd / "01.md", "### A-1 (P1) -- quotes a heading\n```\n### not a finding\n```\n**Disposition:** RESOLVED.\n")

        assert finding_problems(rnd / "01.md") == []

    def test_a_round_that_keeps_dispositions_elsewhere_is_skipped(self, tmp_path):
        rnd = tmp_path / "audits" / "2026-07-21"
        _write(rnd / "01.md", "### Dead code\nthematic section\n")

        assert finding_problems(rnd / "01.md") is None

    def test_the_whole_round_check_finds_duplicates_and_tracker_drift(self, tmp_path):
        audits = tmp_path / "audits"
        _write(audits / "2026-09-05" / "01.md", "### CORR-1 (P1) -- a\n**Disposition:** RESOLVED.\n")
        _write(
            audits / "implemented" / "2026-09-07" / "02.md",
            "### CORR-1 (P2) -- b\n**Disposition:** DEFERRED.\n### CORR-2 (P2) -- c\n**Disposition:** RESOLVED.\n",
        )
        tracker = _write(audits / "TRACKER.md", "| **RESOLVED** | P1 | `CORR-1` a |\n| **RESOLVED** | P2 | `CORR-9` orphan |\n")

        with pytest.raises(pytest.fail.Exception) as info:
            assert_rounds_countable(audits, tracker=tracker)

        message = str(info.value)
        assert "CORR-1 is defined by more than one heading" in message
        assert "CORR-2 has a finding section but no tracker row" in message
        assert "tracker row CORR-9 names no finding section" in message

    def test_a_clean_tree_passes_and_an_empty_one_does_not(self, tmp_path):
        audits = tmp_path / "audits"
        _write(audits / "2026-09-05" / "01.md", "### A-1 (P1) -- a\n**Disposition:** RESOLVED.\n")
        tracker = _write(audits / "TRACKER.md", "| **RESOLVED** | P1 | `A-1` a |\n")
        assert_rounds_countable(audits, tracker=tracker)

        with pytest.raises(pytest.fail.Exception):
            assert_rounds_countable(tmp_path / "nowhere")


class TestRoundFiling:
    _CLOSED = "| # | Lane | Severity | Disposition | Title |\n|---|---|---|---|---|\n| 1 | a | P1 | RESOLVED - `x.py` | t |\n| 2 | a | P2 | **FUTURE** (owner) | u |\n"

    def test_the_status_column_is_found_by_name_wherever_it_sits(self, tmp_path):
        tracker = _write(tmp_path / "TRACKER.md", "intro\n\n| id | severity | finding | status |\n|---|---|---|---|\n| A-1 | P1 | x | rejected - no |\n")

        assert tracker_status_cells(tracker) == [("A-1", "rejected - no")]
        assert closing_word("rejected - no") == "REJECTED"
        assert closing_word("**Won’t fix**") == "WON'T FIX"
        assert closing_word("OPEN - waiting") is None

    def test_an_escaped_pipe_does_not_shift_the_column_and_a_totals_row_is_not_a_row(self, tmp_path):
        tracker = _write(
            tmp_path / "TRACKER.md",
            "| # | Lane | Finding | Disposition |\n|---|---|---|---|\n"
            "| 18 | sec | `/x` runs `2 + \\|delta\\|` ablations | RESOLVED - capped |\n"
            "| **Total** | | | |\n",
        )

        assert tracker_status_cells(tracker) == [("18", "RESOLVED - capped")]

    def test_an_open_row_in_a_later_table_keeps_the_round_open(self, tmp_path):
        audits = tmp_path / "audits"
        _write(
            audits / "2026-08-20" / "TRACKER.md",
            "| Report | Findings |\n|---|---|\n| a.md | 3 |\n\n## lane 1\n\n| Finding | Ref | Disposition |\n|---|---|---|\n"
            "| x | a #1 | **RESOLVED** |\n\n## lane 2\n\n| Finding | Ref | Disposition |\n|---|---|---|\n| y | api #5 | **OPEN** |\n",
        )

        assert [label for label, _ in tracker_status_cells(audits / "2026-08-20" / "TRACKER.md")] == ["x", "y"]
        assert round_filing_problems(audits) == []

    def test_a_closed_round_in_the_open_tree_and_an_open_row_in_implemented_are_reported(self, tmp_path):
        audits = tmp_path / "audits"
        _write(audits / "2026-09-11" / "TRACKER.md", self._CLOSED)
        _write(audits / "implemented" / "2026-09-06" / "TRACKER.md", self._CLOSED.replace("**FUTURE** (owner)", "OPEN"))

        problems = round_filing_problems(audits)

        assert "2026-09-11: every row of TRACKER.md is closed - move the round to implemented/" in problems
        assert "implemented/2026-09-06/TRACKER.md: row '2' is not closed, yet the round is filed under implemented/" in problems
        assert len(problems) == 2, problems

    def test_an_uncountable_tracker_and_an_open_round_without_one_are_reported(self, tmp_path):
        audits = tmp_path / "audits"
        _write(audits / "2026-09-01" / "TRACKER.md", "| Report | Findings | Done |\n|---|---|---|\n| a.md | 3 | 3 |\n")
        _write(audits / "2026-09-02" / "report.md", "# prose only\n")
        _write(audits / "implemented" / "2026-07-01" / "report.md", "# filed before trackers existed\n")

        problems = round_filing_problems(audits)

        assert any(p.startswith("2026-09-01/TRACKER.md: no table") for p in problems), problems
        assert "2026-09-02: open round with no TRACKER*.md - its closure cannot be counted" in problems
        assert not any("2026-07-01" in p for p in problems), problems

    def test_a_report_filed_twice_and_a_dated_report_outside_a_round_are_reported(self, tmp_path):
        audits = tmp_path / "audits"
        _write(audits / "2026-10-13" / "TRACKER.md", self._CLOSED.replace("**FUTURE** (owner)", "OPEN"))
        _write(audits / "2026-10-13" / "tokens.md", "# one copy\n")
        _write(audits / "implemented" / "2026-10-13" / "tokens.md", "# the other\n")
        _write(audits / "implemented" / "2026-10-14" / "TRACKER.md", self._CLOSED)
        _write(audits / "2026-08-07-usability.md", "# loose\n")
        _write(audits / "README.md", "# how the rounds are kept\n")
        _write(audits / "implemented" / "2026-07-01-older.md", "# accepted there\n")

        assert round_filing_problems(audits) == [
            "2026-08-07-usability.md: a dated report outside of a round - move it into its folder",
            "2026-10-13/tokens.md: stands in implemented/2026-10-13/ too - keep one of them",
        ]

    def test_the_ratchet_fails_on_a_new_and_on_a_stale_entry_and_passes_when_they_agree(self, tmp_path):
        audits = tmp_path / "audits"
        _write(audits / "2026-09-11" / "TRACKER.md", self._CLOSED)
        known = round_filing_problems(audits)

        assert_rounds_filed(audits, known=known)
        with pytest.raises(pytest.fail.Exception, match="move the round"):
            assert_rounds_filed(audits, known=())
        with pytest.raises(pytest.fail.Exception, match="no longer reproduce"):
            assert_rounds_filed(audits, known=[*known, "2026-01-01: gone"])
        with pytest.raises(pytest.fail.Exception, match="expected at least"):
            assert_rounds_filed(tmp_path / "nowhere")


class TestAbsenceClaims:
    def test_a_whole_file_absence_is_found_and_a_slice_is_allowed(self):
        assert is_whole_file_read('src("x.py")') and is_whole_file_read('sibling_src("x.py")')
        assert not is_whole_file_read('src("x.py").split("M")[1][:200]')
        found = absence_comparisons('ok = "needle" not in src("f.py")\nfine = "needle" in src("f.py")\n')
        assert [(left, right) for _, left, right in found] == [("'needle'", "src('f.py')")]

    def test_the_assertion_fails_on_one(self, tmp_path):
        verifier = _write(tmp_path / "verify.py", 'CHECKS = [("X-1", "gone", lambda: "proxy_url(0)" not in src("a.py"))]\n')
        with pytest.raises(pytest.fail.Exception, match="WHOLE file"):
            assert_no_whole_file_absence_claims(verifier)


def test_a_row_shorter_than_the_status_column_is_an_open_row(tmp_path):
    tracker = _write(tmp_path / "TRACKER.md", "| ID | Status |\n|---|---|\n| A-1 | **RESOLVED** |\n| A-2 |\n")
    assert tracker_status_cells(tracker) == [("A-1", "**RESOLVED**"), ("A-2", "")]
    audits = tmp_path / "audits"
    _write(audits / "2026-09-11" / "TRACKER.md", "| ID | Status |\n|---|---|\n| A-1 | **RESOLVED** |\n| A-2 |\n")
    assert round_filing_problems(audits) == []
    _write(audits / "2026-09-11" / "TRACKER.md", "| ID | Status |\n|---|---|\n| A-1 | **RESOLVED** |\n| A-2 | **RESOLVED** |\n")
    assert round_filing_problems(audits) == ["2026-09-11: every row of TRACKER.md is closed - move the round to implemented/"]


def test_a_status_mention_in_any_case_must_be_the_bold_upper_form(tmp_path):
    tracker = _write(tmp_path / "TRACKER.md", "| Resolved | P1 | `A-1` x |\n| **Deferred** | P2 | `A-2` y |\n| **RESOLVED** | P2 | `A-3` z |\n")
    problems, parsed = status_problems(tracker)
    assert parsed == ["Deferred", "RESOLVED"]
    assert len(problems) == 2 and "not in the `**WORD**` form" in problems[0] and "'Deferred'" in problems[1]


def test_sibling_files_are_read_once_per_round_not_once_per_file(tmp_path, monkeypatch):
    import py_ci_shared.audit_round_format as arf

    audits = tmp_path / "audits"
    for i in range(12):
        _write(audits / "2026-09-01" / f"{i:02d}_x.md", f"### A-{i} (P1) -- t\n\n**Disposition:** RESOLVED\n")
    calls: list[Path] = []
    real = arf._text

    def counting(p: Path) -> str:
        calls.append(p)
        return real(p)

    monkeypatch.setattr(arf, "_text", counting)
    assert_rounds_countable(audits)
    # 12 for the round's disposition probe, 12 for finding_problems, 12 for defined_ids; the old code read 12*12 more.
    assert len(calls) <= 3 * 12, len(calls)
    assert finding_problems(audits / "2026-09-01" / "00_x.md") == []


def test_a_subscript_inside_the_reader_call_is_still_a_whole_file_read():
    assert is_whole_file_read("src(FILES[0])")
    assert is_whole_file_read('src(PATHS["a"]).lower()')
    assert not is_whole_file_read("src(FILES[0])[:200]")
    assert not is_whole_file_read('src("x.py").split("M")[1]')
    assert not is_whole_file_read('other("x.py")')


def test_a_tilde_fence_hides_a_quoted_heading(tmp_path):
    from py_ci_shared.audit_round_format import without_fenced_blocks

    text = "~~~\n### X-1 (P2) -- quoted\n```\n### X-2 (P2)\n~~~\n### X-3 (P1) -- real\n"
    assert without_fenced_blocks(text).split("\n") == ["", "", "", "", "", "### X-3 (P1) -- real", ""]
    f = _write(tmp_path / "2026-09-01" / "a.md", "~~~\n### X-1 (P2) -- quoted\n~~~\n### X-3 (P1) -- real\n\n**Disposition:** RESOLVED\n")
    assert finding_problems(f) == []


def test_a_bom_does_not_hide_the_tracker_header_row(tmp_path):
    tracker = tmp_path / "TRACKER.md"
    tracker.write_bytes(b"\xef\xbb\xbf| ID | Status |\n|---|---|\n| A-1 | OPEN |\n")
    assert tracker_status_cells(tracker) == [("A-1", "OPEN")]
    status = tmp_path / "STATUS.md"
    status.write_bytes(b"\xef\xbb\xbf| RESOLVED | P1 | `A-1` x |\n")
    assert len(status_problems(status)[0]) == 1


def test_min_trackers_counts_only_dated_rounds(tmp_path):
    audits = tmp_path / "audits"
    _write(audits / "misc" / "TRACKER.md", "| ID | Status |\n|---|---|\n| A-1 | OPEN |\n")
    with pytest.raises(pytest.fail.Exception, match="only 0 TRACKER"):
        assert_rounds_filed(audits)
    _write(audits / "2026-09-01" / "TRACKER.md", "| ID | Status |\n|---|---|\n| A-1 | OPEN |\n")
    assert_rounds_filed(audits)


def test_a_status_word_inside_another_word_or_prose_is_not_a_status_mention(tmp_path):
    words = ("RESOLVED", "DOC", "CLOSED", "PARTIAL", "FIXED")
    tracker = _write(
        tmp_path / "TRACKER.md",
        "| docs updated for the new API | Med | `A-1` x |\n| gap-closed by the refactor | Med | `A-2` y |\n"
        "| partial_fit kept | Med | `A-3` z |\n| A fixed PIT seed | Med | `A-4` w |\n| **RESOLVED** | Med | `A-5` v |\n",
    )
    assert status_problems(tracker, words) == ([], ["RESOLVED"])


def test_a_standalone_status_word_outside_the_bold_form_is_still_reported(tmp_path):
    tracker = _write(tmp_path / "TRACKER.md", "| DOC only | Med | `A-1` x |\n| Closed | Med | `A-2` y |\n| **Partial** | Med | `A-3` z |\n")
    problems, parsed = status_problems(tracker, ("DOC", "CLOSED", "PARTIAL"))
    assert parsed == ["Partial"]
    assert len(problems) == 3 and all("`**WORD**`" in p for p in problems[:2]) and "'Partial'" in problems[2]


def test_a_finding_closed_by_a_fix_says_where_else_the_defect_was_looked_for(tmp_path):
    from py_ci_shared.audit_round_format import assert_closed_findings_name_siblings, sibling_problems

    body = "### AB-1 (P2) -- x\n- **Disposition**: RESOLVED - fixed\n%s\n### AB-2 (P2) -- y\n- **Disposition**: OPEN\n"
    for name, line in (("2030-01-01", ""), ("2030-01-02", "Siblings: several"), ("2030-01-03", "- **Siblings**: grep for open( in src -> 0")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "01-a.md").write_text(body % line, encoding="utf-8")
    problems, looked = sibling_problems(tmp_path, since="2030-01-01")
    assert looked == 3
    assert [p.split("/")[0] for p in problems] == ["2030-01-01", "2030-01-02"]
    assert sibling_problems(tmp_path, since="2030-01-03") == ([], 1)
    with pytest.raises(pytest.fail.Exception, match="AB-1"):
        assert_closed_findings_name_siblings(tmp_path, since="2030-01-01")
