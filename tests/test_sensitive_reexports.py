"""Tests for py_ci_shared.sensitive_reexports: a sensitive library that reaches a module through a sibling is reported."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core.errors import EmptyScanError, UnparsedFilesError
from py_ci_shared.sensitive_reexports import assert_sensitive_reexports, find_sensitive_reexports

BOM = b"\xef\xbb\xbf"

_COMMON = b"""try:
    import subprocess as sp
except ImportError:
    sp = None
from datetime import datetime
import numpy as np


def helper():
    return 1
"""


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


def _found(root: Path) -> list[tuple[str, int, str]]:
    return [(f.path, f.line, f.message) for f in find_sensitive_reexports(root, use_git=False)]


def test_reports_the_seeded_violation(tmp_path):
    root = _corpus(tmp_path, {"pkg/_common.py": _COMMON, "pkg/mod.py": b"from ._common import sp, datetime, helper\n"})
    assert _found(root) == [
        ("pkg/mod.py", 1, "sp is subprocess imported through ._common"),
        ("pkg/mod.py", 1, "datetime is datetime.datetime imported through ._common"),
    ]


def test_follows_further_reexports_and_import_cycles(tmp_path):
    root = _corpus(
        tmp_path,
        {
            "pkg/_base.py": b"import os\nfrom .sub.mod import thing\n",
            "pkg/sub/__init__.py": b"",
            "pkg/sub/mod.py": b"from .._base import os\nthing = 1\n",
            "pkg/_common.py": b"from ._base import os\n",
            "pkg/use.py": b"def f():\n    from ._common import os as system\n",
        },
    )
    assert ("pkg/use.py", 2, "os is os imported through ._common") in _found(root)
    assert ("pkg/sub/mod.py", 1, "os is os imported through .._base") in _found(root)


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    root = _corpus(
        tmp_path,
        {
            "pkg/_common.py": _COMMON,
            "pkg/__init__.py": b"from ._common import sp\n",  # a package re-exports by design
            "pkg/mod.py": b"import subprocess\nfrom ._common import helper, np\nfrom ._missing import os\n",
        },
    )
    assert _found(root) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    root = _corpus(tmp_path, {"pkg/_common.py": BOM + _COMMON, "pkg/mod.py": BOM + b"from ._common import sp\n"})
    assert _found(root) == [("pkg/mod.py", 1, "sp is subprocess imported through ._common")]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"broken.py": b"def broken(:\n", "ok.py": b"x = 1\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        find_sensitive_reexports(root, use_git=False)
    assert find_sensitive_reexports(root, use_git=False, allow_unparsed=True) == []


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        assert_sensitive_reexports(tmp_path, use_git=False)
