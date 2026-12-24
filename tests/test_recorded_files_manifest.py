"""Tests for py_ci_shared.recorded_files_manifest."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from py_ci_shared._core.git import git_text, run_git
from py_ci_shared.recorded_files_manifest import SiblingMissingError, assert_recorded_files_are_current, find_recorded_file_problems


def _commit(root: Path, files: dict[str, str]) -> str:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(text.encode())
    for args in (("init", "-q"), ("add", "-A"), ("-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-q", "-m", "a")):
        run_git(root, *args, check=True)
    return git_text(run_git(root, "rev-parse", "HEAD").stdout).strip()


def _app(tmp_path: Path, rows: dict[str, dict]) -> Path:
    files = {"api.json": "{}\r\n", "answer.json": "1", "case.json": "2", "README.md": "", "fixtures.lock.json": json.dumps(rows)}
    for rel, text in {**{f"fx/{k}": v for k, v in files.items()}, "tool/record.py": "write('answer.json')\n"}.items():
        (tmp_path / "app" / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "app" / rel).write_bytes(text.encode())
    return tmp_path / "app"


def test_the_rows_of_the_manifest(tmp_path):
    sibling = tmp_path / "server"
    first = _commit(sibling, {"api.json": "{}\n", "src/answer.py": "1\n", "src/other.py": "1\n"})
    rows = {
        "api.json": {"kind": "mirror", "source": "api.json"},
        "answer.json": {"kind": "recorded", "recorder": "tool/record.py", "paths": ["src/answer.py"], "commit": first},
        "case.json": {"kind": "case", "date": "2026-10-24", "reason": "it failed once"},
    }
    app = _app(tmp_path, rows)
    _commit(sibling, {"src/other.py": "2\n"})
    assert_recorded_files_are_current(app, "fx", sibling, ref="HEAD")
    _commit(sibling, {"src/answer.py": "2\n", "api.json": "{1}\n"})
    problems = find_recorded_file_problems(app, "fx", sibling, ref="HEAD")
    assert problems == [f"answer.json: src/answer.py changed since {first[:9]}: record it again", "api.json: differs from api.json at HEAD: copy it again"]
    with pytest.raises(AssertionError, match="2 recorded"):
        assert_recorded_files_are_current(app, "fx", sibling, ref="HEAD")


def test_a_row_that_says_too_little(tmp_path):
    sibling = tmp_path / "server"
    _commit(sibling, {"a": "1\n"})
    rows = {
        "api.json": {"kind": "mirror", "source": "gone.json"},
        "case.json": {"kind": "case", "date": "2026-10-24"},
        "lost.json": {"kind": "case"},
        "answer.json": {"kind": "recorded", "recorder": "tool/gone.py", "paths": ["a"], "commit": "0" * 40},
    }
    words = [p.split(": ", 1)[1] for p in find_recorded_file_problems(_app(tmp_path, rows), "fx", sibling, ref="HEAD")]
    assert words == [
        "has a row in fixtures.lock.json and is not there",
        "its recorder tool/gone.py does not exist",
        f"the commit {'0' * 40} is not in the sibling repository",
        "gone.json does not exist at HEAD",
        "a case file needs reason",
    ]


def test_without_the_sibling_nothing_passes(tmp_path):
    app = _app(tmp_path, {"api.json": {"kind": "case", "date": "d", "reason": "r"}})
    with pytest.raises(SiblingMissingError, match="could not run"):
        assert_recorded_files_are_current(app, "fx", tmp_path / "nowhere")
