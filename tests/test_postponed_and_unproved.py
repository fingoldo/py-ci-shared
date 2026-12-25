"""What a tracker, a comment, a guard and a browser suite promise without a proof."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core.git import run_git
from py_ci_shared.disposition_test_references import find_closed_rows_without_a_test
from py_ci_shared.guard_without_fixture import find_guards_never_seen_failing
from py_ci_shared.stale_comment_age import assert_no_stale_todos
from py_ci_shared.test_partition_reachability import find_unstarted_browser_suites


def _corpus(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def test_a_closed_row_names_a_test_a_reason_or_another_closed_row(tmp_path):
    rows = [
        "| `UX-01` | **RESOLVED** | shown now; `test/a_test.dart` |",
        "| `UX-02` | **RESOLVED** | shown now |",
        "| `UX-03` | **RESOLVED** | shown now; `test/gone_test.dart` |",
        "| `UX-04` | **FIXED** | no test: a sentence was removed |",
        "| `UX-05` | **FIXED** | no test: trivial |",
        "| `UX-06` | **RESOLVED** | the same defect as UX-01 |",
        "| `UX-07` | **RESOLVED** | the same defect as UX-08 |",
        "| `UX-08` | **OPEN** | |",
        "| `UX-09` | **REJECTED** | as it should be |",
    ]
    table = "| ID | Status | Note |\n|---|---|---|\n" + "\n".join(rows) + "\n"
    root = _corpus(tmp_path, {"audits/2026-12-01/TRACKER.md": table, "audits/implemented/2026-01-01/TRACKER.md": table, "test/a_test.dart": ""})
    found = find_closed_rows_without_a_test(root / "audits", [root / "test"], since="2026-06-01")
    assert [p.split(": ")[1].split()[0] for p in found] == ["UX-02", "UX-03", "UX-05", "UX-07"]
    assert len(find_closed_rows_without_a_test(root / "audits", [root / "test"], since="2025-01-01")) == 8


def test_a_guard_is_proved_by_a_good_and_a_bad_sample(tmp_path):
    good = "r = subprocess.run(['sh', 'tool/%s'])\nassert r.returncode == 0\n"
    bad = "assert r.returncode == 1\n"
    files = {
        "tool/check-a.sh": "exit 0\n",
        "tool/check-b.sh": "exit 0\n",
        "tool/check-c.sh": "exit 0\n",
        "tool/check-d.sh": "exit 0\n",
        "tool/check_shared.py": "from py_ci_shared.x import assert_x\nassert_x('.')\n",
        "tests/test_a.py": good % "check-a.sh" + bad,
        "tests/test_b.py": good % "check-b.sh",
        "tests/test_c.py": good % "other.sh" + bad + "# check-c.sh\n",
        "test/d_test.dart": "final r = Process.runSync('bash', ['tool/check-d.sh']);\nexpect(r.exitCode, 0);\nexpect(q.exitCode, isNot(0));\n",
    }
    assert sorted(find_guards_never_seen_failing(_corpus(tmp_path, files))) == ["tool/check-b.sh", "tool/check-c.sh"]


def test_a_browser_suite_is_started_by_something(tmp_path):
    package = '{"scripts": {"test:e2e": "playwright test", "serve": "node serve.js"}}'
    root = _corpus(tmp_path, {"e2e/playwright.config.ts": "", "e2e/package.json": package, "hook.sh": "# npm run test:e2e\nnpm run serve\n"})
    assert find_unstarted_browser_suites(root, [root / "hook.sh"]) == ["e2e: no hook, script or workflow starts its browser suite"]
    assert find_unstarted_browser_suites(root, [root / "hook.sh"], declared={"e2e": "run by hand before a release"}) == []
    for start in ("npm run test:e2e\n", "npx playwright test\n", "npm --prefix e2e run test:e2e\n"):
        (root / "hook.sh").write_text(start, encoding="utf-8")
        assert find_unstarted_browser_suites(root, [root / "hook.sh"]) == [], start


def test_a_sentence_that_postpones_has_an_age_like_a_todo(tmp_path):
    text = "// The grade is not shown yet.\n// Not shown to a guest.\n// The filter is a later change.\nfinal a = 1;\n"
    root = _corpus(tmp_path, {"lib/a.dart": text})
    for args in (("init", "-q"), ("add", "-A"), ("-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-q", "-m", "a")):
        run_git(root, *args, check=True)
    later = 4102444800.0
    assert_no_stale_todos(root, ["lib"], now=later)
    with pytest.raises(BaseException, match="2 stale comment"):
        assert_no_stale_todos(root, ["lib"], now=later, postponed=True)
