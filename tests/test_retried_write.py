"""Tests for py_ci_shared.retried_write. Each one fails until it is written: an unfinished gate must not pass CI."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.retried_write import assert_retried_write, find_retried_write

BOM = b"\xef\xbb\xbf"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


LOOP = "def save(cur, sql):\n    while True:\n        try:\n            cur.execute(sql)\n            return\n        except OSError:\n            pass\n"


def _lines(tmp_path, source):
    return [f.line for f in find_retried_write(_corpus(tmp_path, {"m.py": source.encode()}), use_git=False)]


def test_reports_the_seeded_violation(tmp_path):
    found = find_retried_write(_corpus(tmp_path, {"m.py": LOOP.encode()}), use_git=False)
    assert [(f.path, f.line, f.rule) for f in found] == [("m.py", 4, "retried-write")]
    assert "cur.execute" in found[0].message


@pytest.mark.parametrize(
    "source",
    [
        "@retry(3)\ndef save(client, data):\n    client.post(data)\n",
        "def call(func, args, kwargs):\n    for _ in range(3):\n        try:\n            return func(*args, **kwargs)\n        except OSError:\n            pass\n",
        "def save(api, data):\n    for _ in range(3):\n        try:\n            return api(data, verb='POST')\n        except OSError:\n            pass\n",
    ],
    ids=["decorator", "caller's function", "verb"],
)
def test_other_shapes_of_a_repeated_write(tmp_path, source):
    assert len(_lines(tmp_path, source)) == 1


@pytest.mark.parametrize(
    "source",
    [
        LOOP.replace("while True:", "while True:  # retry-safe: an upsert"),
        LOOP.replace("def save(cur, sql):", "def save(cur, sql, idempotent=True):"),
        LOOP.replace("cur.execute(sql)", "cur.fetchone()"),
        "def save(cur, sql):\n    cur.execute(sql)\n",
        "def save(cur, rows):\n    for row in rows:\n        cur.execute(row)\n",
    ],
    ids=["marked", "idempotence parameter", "read", "no retry", "loop without a handler"],
)
def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path, source):
    assert _lines(tmp_path, source) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    assert [f.line for f in find_retried_write(_corpus(tmp_path, {"m.py": BOM + LOOP.encode()}), use_git=False)] == [4]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"m.py": b"x = 1\n", "broken.py": b"def (:\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        assert_retried_write(root, use_git=False)
    assert_retried_write(root, use_git=False, allow_unparsed=True)


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_retried_write(tmp_path, use_git=False)
