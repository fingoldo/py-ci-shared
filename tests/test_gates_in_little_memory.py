"""A gate says the same whether its corpus fits the budget of the parse cache or not.

Over the budget the trees of a corpus are not all held: a gate that comes back to a file gets a new tree of it (``_core/scan.py``), and what it kept about the
nodes of the first one (``id(node)``, a weak reference to the tree) means nothing there. With ``PY_CI_SHARED_PARSE_CACHE_MB`` below the size of the corpus some
gates crashed and others lost findings, and nothing in the suite ran a gate that way.

Every canary is judged with room for all trees and with room for one. Each of its Python files stands there twice, so that a gate that looks through all files
before it judges the first has files to confuse.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from test_gate_teeth import CANARIES, CANARY_DIR, _materialize, _normalized, _outcome

from py_ci_shared._core import clear_parse_cache, memory, scan, source
from py_ci_shared.code_audit import _batched, _scan_cache, registry

_WITH_PYTHON = sorted(gate for gate in CANARIES if any((CANARY_DIR / gate / "violation").rglob("*.py.canary")))


@pytest.fixture(autouse=True)
def _trees_of_this_test_only() -> Iterator[None]:
    clear_parse_cache()
    yield
    clear_parse_cache()


def _doubled(gate: str, folder: Path) -> Path:
    """The seeded files of *gate*, each Python file with a twin beside it."""
    corpus = _materialize(gate, "violation", folder)
    for path in sorted(corpus.rglob("*.py")):
        path.with_name(f"{path.stem}_twin.py").write_bytes(path.read_bytes())
    return corpus


def _room_for_one_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_parse_cache()
    for module in (memory, scan, _batched):
        monkeypatch.setattr(module, "parse_cache_budget_bytes", lambda: 1)
    monkeypatch.setattr(source, "_ALWAYS_KEPT", 1)


@pytest.mark.parametrize("gate", _WITH_PYTHON)
def test_a_gate_says_the_same_in_little_memory(gate: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plenty, little = _doubled(gate, tmp_path / "plenty"), _doubled(gate, tmp_path / "little")
    expected = _outcome(lambda: CANARIES[gate].run(plenty))
    _room_for_one_tree(monkeypatch)
    told = _outcome(lambda: CANARIES[gate].run(little))
    assert _normalized(told or "passed", little) == _normalized(expected or "passed", plenty)


@pytest.mark.timeout(900)  # every scanner parses the whole tree again here: about six minutes, over the general limit
def test_the_code_audit_says_the_same_in_little_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The seeded files of all canaries in one tree, judged by every scanner: a slice of one file at a time where the audit works in slices."""
    monkeypatch.setattr(_scan_cache, "load", lambda *key: None)
    monkeypatch.setattr(_scan_cache, "store", lambda *entry: None)
    for gate in _WITH_PYTHON:
        _doubled(gate, tmp_path / gate)
    findings, failed = registry.run_all_checked(tmp_path, parallel=False)
    assert findings and not failed
    _room_for_one_tree(monkeypatch)
    assert registry.run_all_checked(tmp_path, parallel=False) == (findings, {})
