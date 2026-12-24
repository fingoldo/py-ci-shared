"""scan_without_floor: a test that would pass on an empty folder is reported; a floor or a marker answers it."""

from __future__ import annotations

import pytest

from py_ci_shared.scan_without_floor import assert_scanned_enough, find_scans_without_floor

HEAD = "from pathlib import Path\n\nSRC = Path(__file__).resolve().parents[1] / 'src'\n\n\n"


def _rules(tmp_path, body: str) -> "list[str]":
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests/test_a.py").write_text(HEAD + body, encoding="utf-8")
    return [finding.rule for finding in find_scans_without_floor(tmp_path, use_git=False)]


@pytest.mark.parametrize(
    "body, expected",
    [
        ("def test_a():\n    bad = [p for p in SRC.rglob('*.py')]\n    assert not bad\n", ["scan-without-floor"]),
        ("def test_a():\n    assert list((SRC / 'gone').glob('*.py')) == []\n", ["scan-folder-missing"]),
        ("def test_a():\n    files = list(SRC.rglob('*.py'))\n    assert files\n    assert not [p for p in files if p.name == 'x']\n", []),
        ("def test_a():\n    assert SRC.is_dir()\n    assert not list(SRC.rglob('*.pyc'))\n", []),
        ("def test_a():\n    assert not list(SRC.rglob('*.pyc'))  # scan-floor-ok: a clean tree has none\n", []),
        ("def test_a(tmp_path):\n    assert not list(tmp_path.rglob('*'))\n", []),
    ],
    ids=["no-floor", "missing", "counted", "is-dir", "marked", "unknown-folder"],
)
def test_each_shape(tmp_path, body, expected):
    assert _rules(tmp_path, body) == expected


def test_the_helper_names_what_was_not_found():
    assert_scanned_enough([1], "modules")
    with pytest.raises(AssertionError, match="scanned 0 modules"):
        assert_scanned_enough(0, "modules")
