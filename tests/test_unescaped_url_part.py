"""Tests for py_ci_shared.unescaped_url_part. Each one fails until it is written: an unfinished gate must not pass CI."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.unescaped_url_part import assert_unescaped_url_part, find_unescaped_url_part

BOM = b"\xef\xbb\xbf"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


VIOLATION = "def engine(password):\n    return f'postgresql://app:{password}@db/main'\n"


def _lines(tmp_path, source, data=None):
    return [f.line for f in find_unescaped_url_part(_corpus(tmp_path, {"m.py": data or source.encode()}), use_git=False)]


def test_reports_the_seeded_violation(tmp_path):
    found = find_unescaped_url_part(_corpus(tmp_path, {"m.py": VIOLATION.encode()}), use_git=False)
    assert [(f.path, f.line, f.rule) for f in found] == [("m.py", 2, "unescaped-url-part")]


@pytest.mark.parametrize(
    "source",
    [
        "def engine(user):\n    return 'redis://' + user + '@cache'\n",
        "def engine(user, pwd):\n    return 'mysql://%s:pw@db' % user\n",
        "def uri(path):\n    return f'file:{path}?mode=ro'\n",
        "import glob\n\ndef entries(folder):\n    return glob.glob(folder + '/*.json')\n",
    ],
)
def test_the_other_shapes_are_reported(tmp_path, source):
    assert len(_lines(tmp_path, source)) == 1


@pytest.mark.parametrize(
    "source",
    [
        "from urllib.parse import quote\n\ndef engine(password, host):\n    return f'postgresql://app:{quote(password, safe=\"\")}@{host}/main'\n",
        "import glob\n\ndef entries(folder):\n    return glob.glob(glob.escape(folder) + '/*.json')\n",
        "def engine(password):\n    return f'postgresql://app:{password}@db'  # url-part-ok: generated, letters only\n",
        "def page(n):\n    return f'https://example.com/items?page={n}'\n",
        "import glob\n\ndef entries():\n    return glob.glob('data/*.json')\n",
    ],
)
def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path, source):
    assert _lines(tmp_path, source) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    assert _lines(tmp_path, "", BOM + VIOLATION.encode()) == [2]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"m.py": b"x = 1\n", "broken.py": b"def (:\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        assert_unescaped_url_part(root, use_git=False)
    assert_unescaped_url_part(root, use_git=False, allow_unparsed=True)


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_unescaped_url_part(tmp_path, use_git=False)
