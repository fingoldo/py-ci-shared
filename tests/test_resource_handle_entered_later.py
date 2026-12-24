"""``resource_handle_safety``: a handle that a later ``with`` enters is closed by it."""

from __future__ import annotations

from pathlib import Path

from py_ci_shared.code_audit.resource_handle_safety import scan_resource_handle_safety


def test_a_handle_entered_by_a_later_with_is_managed(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "def a(p):\n    try:\n        fh = p.open('rb')\n    except OSError:\n        return\n    with fh:\n        fh.read()\n"
        "def b(p):\n    fh = p.open('rb')\n    fh.read()\n"
        "def c(p):\n    other = p.open('rb')\n    with fh:\n        pass\n",
        encoding="utf-8",
    )

    assert [f.line for f in scan_resource_handle_safety(tmp_path)] == [9, 12]
