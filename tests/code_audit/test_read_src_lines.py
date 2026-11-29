"""The source-line cache of the code audit reads each file once per process, through the bytes cache the parse shares, and splits it as the tokenizer counts lines."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from py_ci_shared._core import source
from py_ci_shared.code_audit import _base

_CASES = {
    "lf": b"a = 1\nb = 2\n",
    "crlf": b"a = 1\r\nb = 2\r\n",
    "bare_cr": b"a = 1\rb = 2\r",
    "form_feed_is_not_a_line_end": b"a = 1\n\x0c\nb = 2\n",
    "bom_kept_on_the_first_line": b"\xef\xbb\xbfa = 1\nb = 2\n",
    "invalid_utf8_is_replaced": b"s = '\xff\xfe'\nb = 2\n",
    "no_final_newline": b"a = 1\nb = 2",
    "empty": b"",
}


@pytest.fixture(autouse=True)
def _empty_line_cache():
    _base._SRC_LINES_CACHE.clear()
    yield
    _base._SRC_LINES_CACHE.clear()


@pytest.mark.parametrize("name", sorted(_CASES))
def test_the_lines_are_those_read_text_gave(tmp_path: Path, name: str) -> None:
    path = tmp_path / "m.py"
    path.write_bytes(_CASES[name])
    expected = _base.split_src_lines(path.read_text(encoding="utf-8", errors="replace"))
    assert _base._read_src_lines(path) == expected


def test_the_file_is_read_through_the_shared_bytes_cache(tmp_path: Path) -> None:
    """Every worker of the pool opened each file twice, once for the parse and once for its lines (25 s of one mlframe run, py-spy)."""
    path = tmp_path / "m.py"
    path.write_bytes(_CASES["lf"])
    old = time.time() - 3600
    os.utime(path, (old, old))
    _base._read_src_lines(path)
    assert str(path) in source._BYTES


def test_a_missing_file_has_no_lines(tmp_path: Path) -> None:
    assert _base._read_src_lines(tmp_path / "gone.py") == []
