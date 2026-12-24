"""``ci_workflow_gate.assert_ci_jobs_agree``: the release job is prepared like the test job, nothing is masked, the required check sees every job."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.ci_workflow_gate import assert_ci_jobs_agree, find_ci_job_disagreements

GOOD = """on: push
jobs:
  test:
    steps:
      - run: |
          echo "SHARED=x" >> "$GITHUB_ENV"
          python -m spacy download en_core_web_sm
          pytest -q
  lint:
    steps:
      - run: ruff check
  required:
    needs: [test, lint]
    if: always()
    steps:
      - run: test "${{ needs.test.result }}" = success
"""


def _found(tmp_path: Path, text: str, **kwargs) -> list[str]:
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ci.yml").write_text(text, encoding="utf-8")
    return find_ci_job_disagreements(tmp_path, **kwargs)


def test_jobs_that_agree_are_clean(tmp_path: Path) -> None:
    assert _found(tmp_path, GOOD) == []


def test_a_release_job_without_the_preparation_is_named(tmp_path: Path) -> None:
    found = _found(tmp_path, GOOD.replace("  lint:", "  build:\n    steps:\n      - run: pytest -q\n  lint:").replace("[test, lint]", "[test, lint, build]"))
    assert len(found) == 2 and all("ci.yml::build" in f for f in found)


@pytest.mark.parametrize(
    ("old", "new", "word"),
    [
        ("en_core_web_sm\n", "en_core_web_sm || true\n", "masked"),
        ("needs: [test, lint]", "needs: [test]", "`lint`"),
        ("= success", "!= failure", "skipped"),
        (
            "    steps:\n      - run: ruff check",
            "    steps:\n      - uses: actions/checkout@v4\n        with: {fetch-depth: 0}\n      - run: git fetch origin master --depth=1",
            "shallow",
        ),
    ],
)
def test_each_rule(tmp_path: Path, old: str, new: str, word: str) -> None:
    assert GOOD.count(old) == 1
    found = _found(tmp_path, GOOD.replace(old, new))
    assert len(found) == 1 and word in found[0], found


def test_an_advisory_job_need_not_be_needed_and_the_assert_raises(tmp_path: Path) -> None:
    text = GOOD.replace("needs: [test, lint]", "needs: [test]")
    assert _found(tmp_path, text, advisory_jobs=("lint",)) == []
    with pytest.raises(AssertionError, match="lint"):
        assert_ci_jobs_agree(tmp_path)
