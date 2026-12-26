"""The per-file form of the import graph gives the graph of a whole scan."""

from __future__ import annotations

from pathlib import Path

from py_ci_shared._core.perfile import run_check
from py_ci_shared._core.scan import DEFAULT_EXCLUDE, scan_python
from py_ci_shared.import_cycles import build_import_graph, import_graph_check


def _edges(graph: dict) -> dict:
    """``{module: imported modules}``."""
    return {name: sorted(event.target for event in mod.events) for name, mod in graph.items()}


def test_the_per_file_graph_equals_the_scanned_graph(tmp_path: Path) -> None:
    """A module-level import is an edge and a deferred one is not, in both forms."""
    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "parent.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "child.py").write_text("from .parent import x\n\ndef f():\n    from . import other\n", encoding="utf-8")
    (tmp_path / "other.py").write_text("y = 2\n", encoding="utf-8")

    per_file = run_check(import_graph_check(tmp_path, "pkg", lambda graph: graph))
    scanned = build_import_graph(scan_python(tmp_path, exclude=DEFAULT_EXCLUDE), tmp_path, "pkg")

    assert _edges(per_file) == _edges(scanned)
    assert "pkg.parent" in _edges(per_file)["pkg.child"]
    assert "pkg.other" not in _edges(per_file)["pkg.child"]
