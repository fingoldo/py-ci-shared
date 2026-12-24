"""This repository's own audit rounds: one tracker for all of them, and a finished round lives under ``audits/implemented/``."""

from __future__ import annotations

from pathlib import Path

from py_ci_shared.audit_round_format import assert_rounds_filed, round_filing_problems
from py_ci_shared.tracker_summary_parity import report_findings

AUDITS = Path(__file__).resolve().parents[1] / "audits"


def test_every_round_sits_where_its_findings_say():
    assert_rounds_filed(AUDITS, tracker=AUDITS / "TRACKER.md")


def _audits(tmp_path: Path, rows: str, **reports: str) -> Path:
    for name, text in reports.items():
        folder, report = name.split("__")
        parent, day = (tmp_path / "implemented", folder[3:]) if folder.startswith("in_") else (tmp_path, folder)
        path = parent / day.replace("_", "-")
        path.mkdir(parents=True, exist_ok=True)
        (path / f"{report}.md").write_text(text, encoding="utf-8")
    (tmp_path / "TRACKER.md").write_text("| # | Disposition |\n|---|---|\n" + rows, encoding="utf-8")
    return tmp_path


def _problems(audits: Path) -> "list[str]":
    return round_filing_problems(audits, tracker=audits / "TRACKER.md")


def test_one_tracker_sorts_rounds_by_the_findings_of_their_reports(tmp_path):
    audits = _audits(
        tmp_path,
        "| 10-F1 | RESOLVED |\n| 11-F1 | FIXED in abc |\n| 11-F2 | OPEN |\n| 23-P0-1 | BUILT |\n| 30-F1 | PARTIAL |\n",
        **{
            "2026_01_01__10_done": "## 10-F1 (P1) x\n",
            "2026_01_02__11_half": "## 11-F1 (P1) x\n## 11-F2 (P2) y\n",
            "2026_01_03__23_prefixed": "## P0-1 -- z\n",
            "in_2026_01_04__30_filed": "## 30-F1 (P1) x\n",
            "2026_01_05__notes": "# narrative, no numbered finding\n",
        },
    )
    assert _problems(audits) == [
        "2026-01-01: every finding is closed - move the round to implemented/",
        "2026-01-03: every finding is closed - move the round to implemented/",
        "implemented/2026-01-04: 30-F1 is not closed, yet the round is filed under implemented/",
    ]


def test_a_finding_left_out_of_a_listed_round_is_reported(tmp_path):
    audits = _audits(tmp_path, "| 10-F1 | RESOLVED |\n", **{"2026_01_01__10_a": "## 10-F1 (P1) x\n## 10-F2 (P1) y\n- **Disposition:** RESOLVED.\n"})
    assert _problems(audits) == ["2026-01-01: 10-F2 has no row in TRACKER.md"]


def test_a_round_the_tracker_does_not_list_is_judged_by_its_reports(tmp_path):
    audits = _audits(tmp_path, "| 99-F1 | OPEN |\n", **{"2026_01_01__10_a": "## 10-F1 (P1) x\n- **Disposition:** RESOLVED.\n", "2026_01_02__11_b": "## 11-F1 (P1) x\n"})
    assert _problems(audits) == ["2026-01-01: every finding is closed - move the round to implemented/"]


def test_no_report_lies_outside_a_round_folder():
    loose = [path.name for parent in (AUDITS, AUDITS / "implemented") for path in parent.glob("*.md")]
    assert sorted(loose) == ["README.md", "TRACKER.md"]


def test_every_finding_of_a_numbered_round_states_its_disposition_in_its_report():
    rows = (AUDITS / "TRACKER.md").read_text(encoding="utf-8")
    silent = []
    for report in sorted(AUDITS.rglob("*.md")):
        ids, stated = report_findings(report.read_text(encoding="utf-8").splitlines())
        silent += [f"{report.relative_to(AUDITS).as_posix()}: {fid}" for fid in ids if fid not in stated and f"| {fid} |" in rows]
    assert silent == []
