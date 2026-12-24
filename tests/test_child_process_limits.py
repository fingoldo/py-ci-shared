"""Tests for py_ci_shared.child_process_limits. Each one fails until it is written: an unfinished gate must not pass CI."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.child_process_limits import assert_child_process_limits, find_child_process_limits

BOM = b"\xef\xbb\xbf"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


BAD = b"""import subprocess
import subprocess as sp
from subprocess import check_output


def a():
    subprocess.run(["x"])
    sp.Popen(["x"], text=True)
    check_output(["x"], timeout=5).decode()
    subprocess.call(["x"], universal_newlines=True, timeout=1)
"""

GOOD = b"""import subprocess


def a(other, **kwargs):
    subprocess.run(["x"], timeout=5, text=True, encoding="utf-8")
    subprocess.check_output(["x"], timeout=5).decode("utf-8", errors="replace")
    subprocess.run(["x"], **kwargs)
    subprocess.Popen(["x"])
    subprocess.run(["x"])  # child-ok: an install that may take long
    other.run(["x"])
"""


def test_reports_the_seeded_violation(tmp_path):
    found = find_child_process_limits(_corpus(tmp_path, {"m.py": BAD}), use_git=False)
    assert [f.line for f in found] == [7, 8, 9, 10]
    with pytest.raises(AssertionError, match="timeout"):
        assert_child_process_limits(tmp_path, use_git=False)


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    assert find_child_process_limits(_corpus(tmp_path, {"m.py": GOOD}), use_git=False) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    found = find_child_process_limits(_corpus(tmp_path, {"m.py": BOM + BAD}), use_git=False)
    assert [f.line for f in found] == [7, 8, 9, 10]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    _corpus(tmp_path, {"m.py": b"x = 1\n", "broken.py": b"def broken(:\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        find_child_process_limits(tmp_path, use_git=False)
    assert find_child_process_limits(tmp_path, use_git=False, allow_unparsed=True) == []


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_child_process_limits(tmp_path, use_git=False)
