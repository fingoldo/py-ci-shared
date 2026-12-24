"""Tests for py_ci_shared.non_finite_float_parse. Each one fails until it is written: an unfinished gate must not pass CI."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.non_finite_float_parse import assert_non_finite_float_parse, find_non_finite_float_parse

BOM = b"\xef\xbb\xbf"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


PARSE = "def limit(text):\n    try:\n        return float(text)\n    except (TypeError, ValueError):\n        return None\n"
CHECKED = "import math\n\ndef limit(text):\n    try:\n        value = float(text)\n    except ValueError:\n        return None\n    return value if math.isfinite(value) else None\n"


def test_reports_the_seeded_violation(tmp_path):
    found = find_non_finite_float_parse(_corpus(tmp_path, {"m.py": PARSE.encode()}), use_git=False)
    assert [(f.path, f.line, f.rule) for f in found] == [("m.py", 3, "non-finite-float-parse")]
    assert "float(text)" in found[0].message


@pytest.mark.parametrize(
    "source",
    [
        CHECKED,
        PARSE.replace("float(text)", "float('1.5') if text else float(2)").replace("'1.5'", "1.5"),
        PARSE.replace("(TypeError, ValueError)", "TypeError"),
        PARSE.replace("float(text)", "float(text)  # non-finite-ok: our own file"),
        "def limit(text):\n    return float(text)\n",
    ],
    ids=["checked", "literal", "other handler", "marked", "no handler"],
)
def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path, source):
    assert find_non_finite_float_parse(_corpus(tmp_path, {"m.py": source.encode()}), use_git=False) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    found = find_non_finite_float_parse(_corpus(tmp_path, {"m.py": BOM + PARSE.encode()}), use_git=False)
    assert [f.line for f in found] == [3]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"m.py": CHECKED.encode(), "broken.py": b"def (:\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        assert_non_finite_float_parse(root, use_git=False)
    assert_non_finite_float_parse(root, use_git=False, allow_unparsed=True)


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_non_finite_float_parse(tmp_path, use_git=False)
