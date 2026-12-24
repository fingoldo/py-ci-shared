"""Tests for py_ci_shared.cwd_program_lookup. Each one fails until it is written: an unfinished gate must not pass CI."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.cwd_program_lookup import assert_cwd_program_lookup, find_cwd_program_lookup

BOM = b"\xef\xbb\xbf"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


VIOLATION = "import shutil\n\ndef find():\n    return shutil.which('claude')\n"


def _lines(tmp_path, source, data=None):
    return [f.line for f in find_cwd_program_lookup(_corpus(tmp_path, {"m.py": data or source.encode()}), use_git=False)]


def test_reports_the_seeded_violation(tmp_path):
    found = find_cwd_program_lookup(_corpus(tmp_path, {"m.py": VIOLATION.encode()}), use_git=False)
    assert [(f.path, f.line, f.rule) for f in found] == [("m.py", 4, "cwd-program-lookup")]


@pytest.mark.parametrize("source", ["from shutil import which\n\ndef find():\n    return which('git')\n"])
def test_the_other_shapes_are_reported(tmp_path, source):
    assert len(_lines(tmp_path, source)) == 1


@pytest.mark.parametrize(
    "source",
    [
        "import os, shutil\n\ndef find():\n    hit = shutil.which('git')\n    return None if hit and os.path.dirname(hit) == os.getcwd() else hit\n",
        "import shutil\n\ndef find():\n    return shutil.which('git')  # cwd-ok: run from a folder we made\n",
        "def find(tools):\n    return tools.which('git')\n",
    ],
)
def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path, source):
    assert _lines(tmp_path, source) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    assert _lines(tmp_path, "", BOM + VIOLATION.encode()) == [4]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"m.py": b"x = 1\n", "broken.py": b"def (:\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        assert_cwd_program_lookup(root, use_git=False)
    assert_cwd_program_lookup(root, use_git=False, allow_unparsed=True)


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_cwd_program_lookup(tmp_path, use_git=False)
