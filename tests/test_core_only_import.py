"""Tests for py_ci_shared.core_only_import."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.core_only_import import assert_core_only_import, find_core_only_import_failures


def _package(root: Path, **modules: str) -> Path:
    package = root / "demo_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    for name, source in modules.items():
        (package / f"{name}.py").write_text(source, encoding="utf-8")
    return root


GUARDED = 'try:\n    import colorsys\nexcept ImportError as exc:\n    raise ImportError(f"needs demo_pkg[color]: {exc}") from exc\n'
TO_NONE = "try:\n    import colorsys\nexcept ImportError:\n    colorsys = None\nhsv = colorsys.rgb_to_hsv\n"


def test_each_way_of_failing_is_named(tmp_path: Path) -> None:
    source = _package(tmp_path, fine="x = 1\n", guarded=GUARDED, to_none=TO_NONE, bare="import colorsys\n")

    found = find_core_only_import_failures(source, "demo_pkg", hidden=["colorsys"])

    assert sorted(found) == ["demo_pkg.bare", "demo_pkg.to_none"]
    assert found["demo_pkg.to_none"].startswith("AttributeError") and "names no extra" in found["demo_pkg.bare"]
    with pytest.raises(AssertionError, match=r"demo_pkg\.bare"):
        assert_core_only_import(source, "demo_pkg", hidden=["colorsys"])


def test_nothing_hidden_is_clean_and_a_floor_guards_an_empty_run(tmp_path: Path) -> None:
    source = _package(tmp_path, bare="import colorsys\n")

    assert find_core_only_import_failures(source, "demo_pkg", hidden=[]) == {}
    with pytest.raises(RuntimeError, match="floor"):
        find_core_only_import_failures(source, "demo_pkg", hidden=[], min_modules=5)
