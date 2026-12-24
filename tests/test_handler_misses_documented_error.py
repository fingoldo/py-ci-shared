"""Tests for py_ci_shared.handler_misses_documented_error. Each one fails until it is written: an unfinished gate must not pass CI."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.handler_misses_documented_error import assert_handler_misses_documented_error, find_handler_misses_documented_error

BOM = b"\xef\xbb\xbf"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


VIOLATION = (
    "import json\n\ndef load(path):\n    try:\n        with open(path) as fh:\n            return json.load(fh)\n    except OSError:\n        return None\n"
)


def _lines(tmp_path, source, data=None):
    return [f.line for f in find_handler_misses_documented_error(_corpus(tmp_path, {"m.py": data or source.encode()}), use_git=False)]


def test_reports_the_seeded_violation(tmp_path):
    found = find_handler_misses_documented_error(_corpus(tmp_path, {"m.py": VIOLATION.encode()}), use_git=False)
    assert [(f.path, f.line, f.rule) for f in found] == [("m.py", 6, "handler-misses-documented-error")]


@pytest.mark.parametrize(
    "source",
    [
        "def load(path):\n    try:\n        return path.read_text()\n    except OSError:\n        return None\n",
        "def fetch(url):\n    try:\n        with urlopen_checked(url) as r:\n            return r.read()\n    except OSError:\n        return None\n",
        "import json\n\ndef load(text):\n    try:\n        pass\n    except ValueError:\n        return None\n    else:\n        try:\n            return json.loads(text)\n        except KeyError:\n            return None\n",
    ],
)
def test_the_other_shapes_are_reported(tmp_path, source):
    assert len(_lines(tmp_path, source)) == 1


@pytest.mark.parametrize(
    "source",
    [
        "import json\n\ndef load(text):\n    try:\n        return json.loads(text)\n    except ValueError:\n        return None\n",
        "import json\n\ndef load(text):\n    return json.loads(text)\n",
        "def load(path):\n    try:\n        return path.read_text(errors='replace')\n    except OSError:\n        return None\n",
        "def load(path):\n    try:\n        return path.read_text()  # handler-ok: written by us\n    except OSError:\n        return None\n",
    ],
)
def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path, source):
    assert _lines(tmp_path, source) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    assert _lines(tmp_path, "", BOM + VIOLATION.encode()) == [6]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"m.py": b"x = 1\n", "broken.py": b"def (:\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        assert_handler_misses_documented_error(root, use_git=False)
    assert_handler_misses_documented_error(root, use_git=False, allow_unparsed=True)


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_handler_misses_documented_error(tmp_path, use_git=False)
