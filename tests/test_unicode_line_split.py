"""Tests for py_ci_shared.unicode_line_split. Each one fails until it is written: an unfinished gate must not pass CI."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.unicode_line_split import assert_unicode_line_split, find_unicode_line_split

BOM = b"\xef\xbb\xbf"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


BAD = b"""import ast
import json


def records(text):
    return [json.loads(line) for line in text.splitlines()]


async def stream(response):
    async for line in response.aiter_lines():
        json.loads(line)


async def forwarded(response, handle):
    async for line in response.aiter_lines():
        handle(line)


def moved(source):
    lines = source.splitlines()
    return [lines[node.lineno - 1] for node in ast.parse(source).body]
"""

GOOD = b"""import json


def records(text):
    return [json.loads(line) for line in text.split("\\n") if line]


def count(text):
    return len(text.splitlines())


def outer(text):
    def parse(line):
        return json.loads(line)

    return text.splitlines(), parse


def tried(text):
    return [json.loads(line) for line in text.splitlines()]  # split-ok: a line that is no JSON is skipped
"""


def test_reports_the_seeded_violation(tmp_path):
    found = find_unicode_line_split(_corpus(tmp_path, {"m.py": BAD}), use_git=False)
    assert [(f.path, f.line, f.rule) for f in found] == [("m.py", line, "unicode-line-split") for line in (6, 10, 15, 20)]
    with pytest.raises(AssertionError, match="split"):
        assert_unicode_line_split(tmp_path, use_git=False)


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    assert find_unicode_line_split(_corpus(tmp_path, {"m.py": GOOD}), use_git=False) == []


def test_a_marker_without_a_reason_does_not_suppress(tmp_path):
    source = GOOD.replace(b" a line that is no JSON is skipped", b"")
    assert len(find_unicode_line_split(_corpus(tmp_path, {"m.py": source}), use_git=False)) == 1


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    found = find_unicode_line_split(_corpus(tmp_path, {"m.py": BOM + BAD}), use_git=False)
    assert [f.line for f in found] == [6, 10, 15, 20]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    _corpus(tmp_path, {"m.py": b"x = 1\n", "broken.py": b"def broken(:\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        find_unicode_line_split(tmp_path, use_git=False)
    assert find_unicode_line_split(tmp_path, use_git=False, allow_unparsed=True) == []


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_unicode_line_split(tmp_path, use_git=False)
