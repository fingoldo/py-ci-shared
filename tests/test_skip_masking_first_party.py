"""A skip around an import of the project's own package hides a renamed function; around a third-party import it is right."""

from __future__ import annotations

from pathlib import Path

from py_ci_shared.code_audit.skip_masking_except import scan_except_skip_masks_call_under_test

GUARD = """
import pytest

try:
    {statement}
except ImportError:
    pytest.skip("unavailable", allow_module_level=True)
"""


def _findings(tmp_path: Path, statement: str, layout: str = "src") -> list[str]:
    package = tmp_path / ("src/mylib" if layout == "src" else "mylib")
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir(exist_ok=True)
    (tests / "test_x.py").write_text(GUARD.format(statement=statement), encoding="utf-8")
    return [finding.file for finding in scan_except_skip_masks_call_under_test(tmp_path)]


def test_a_guard_around_a_third_party_import_is_right(tmp_path):
    assert _findings(tmp_path, "import torch") == []
    assert _findings(tmp_path, "from torch import nn") == []


def test_a_guard_around_the_project_is_reported_in_either_layout(tmp_path):
    for layout in ("src", "flat"):
        for statement in ("from mylib.core import thing", "import mylib", "import torch, mylib", "from . import helpers"):
            assert _findings(tmp_path, statement, layout) == ["tests/test_x.py"], statement
