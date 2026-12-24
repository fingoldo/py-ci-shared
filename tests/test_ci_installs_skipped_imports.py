"""Tests for py_ci_shared.ci_installs_skipped_imports."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.ci_installs_skipped_imports import assert_ci_installs_skipped_imports, find_ci_installs_skipped_imports

BOM = b"\xef\xbb\xbf"
_TEST = b'import pytest\n\nzstd = pytest.importorskip("zstandard")\n'
_WORKFLOW = b"on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: pip install pytest %s\n      - run: pytest tests\n"


def _repo(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


def _find(root: Path, **kwargs) -> list:
    return find_ci_installs_skipped_imports(root, use_git=False, **kwargs)


def test_reports_a_skipped_package_that_no_job_installs(tmp_path):
    root = _repo(tmp_path, {"tests/test_a.py": _TEST, ".github/workflows/ci.yml": _WORKFLOW % b"requests"})
    assert [(f.path, f.line) for f in _find(root)] == [("tests/test_a.py", 3)]
    with pytest.raises(AssertionError, match="'zstandard'"):
        assert_ci_installs_skipped_imports(root, use_git=False)


def test_a_package_that_a_second_job_installs_is_not_reported(tmp_path):
    second = b"  extra:\n    runs-on: ubuntu-latest\n    steps:\n      - run: pip install pytest zstandard\n      - run: pytest tests\n"
    root = _repo(tmp_path, {"tests/test_a.py": _TEST, ".github/workflows/ci.yml": (_WORKFLOW % b"requests") + second})
    assert _find(root) == []


def test_find_spec_and_a_guarded_import_count_and_stdlib_does_not(tmp_path):
    body = (
        b"import importlib.util\n\ntry:\n    import selenium\nexcept ImportError:\n    selenium = None\n\n"
        b'HAS = importlib.util.find_spec("dash")\nJ = importlib.util.find_spec("json")\n'
    )
    root = _repo(tmp_path, {"tests/test_a.py": body})
    assert sorted(f.message.split("'")[1] for f in _find(root)) == ["dash", "selenium"]


def test_an_allowed_package_passes_and_a_stale_entry_is_reported(tmp_path):
    root = _repo(tmp_path, {"tests/test_a.py": _TEST})
    assert _find(root, allow={"zstandard": "no wheel for the CI python"}) == []
    assert ["'wmi'" in f.message for f in _find(root, allow={"zstandard": "reason", "wmi": "gone"})] == [True]


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    assert len(_find(_repo(tmp_path, {"tests/test_a.py": BOM + _TEST}))) == 1


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _repo(tmp_path, {"tests/test_a.py": b"def broken(:\n", "tests/test_b.py": b"x = 1\n"})
    with pytest.raises(UnparsedFilesError, match=r"test_a\.py"):
        _find(root)
    assert _find(root, allow_unparsed=True) == []


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        _find(tmp_path)
