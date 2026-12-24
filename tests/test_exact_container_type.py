"""Tests for py_ci_shared.exact_container_type. Each one fails until it is written: an unfinished gate must not pass CI."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.exact_container_type import assert_exact_container_type, find_exact_container_type

BOM = b"\xef\xbb\xbf"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


BAD = b"""def walk(obj, seq):
    if type(obj) in (dict,):
        pass
    if type(obj) is list or type(obj) == tuple:
        pass
    if type(obj).__name__ in ("list", "tuple"):
        pass
    return type(seq)(item for item in seq)
"""

GOOD = b"""class Thing:
    pass


def walk(obj, seq):
    if isinstance(obj, dict) or type(obj) is type(None):
        pass
    if type(obj) is Thing or type(obj).__name__ == "DataFrame":
        pass
    if type(obj) is dict:  # exact-type-ok: a subclass keeps its own order
        pass
    return type(seq)([item for item in seq])
"""


def test_reports_the_seeded_violation(tmp_path):
    found = find_exact_container_type(_corpus(tmp_path, {"m.py": BAD}), use_git=False)
    assert [f.line for f in found] == [2, 4, 4, 6, 8]
    with pytest.raises(AssertionError, match="isinstance"):
        assert_exact_container_type(tmp_path, use_git=False)


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    assert find_exact_container_type(_corpus(tmp_path, {"m.py": GOOD}), use_git=False) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    found = find_exact_container_type(_corpus(tmp_path, {"m.py": BOM + BAD}), use_git=False)
    assert [f.line for f in found] == [2, 4, 4, 6, 8]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    _corpus(tmp_path, {"m.py": b"x = 1\n", "broken.py": b"def broken(:\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        find_exact_container_type(tmp_path, use_git=False)
    assert find_exact_container_type(tmp_path, use_git=False, allow_unparsed=True) == []


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_exact_container_type(tmp_path, use_git=False)
