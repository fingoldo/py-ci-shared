"""A corpus too small to pay for a process pool is scanned in this process, with the findings the pool would return."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.code_audit import registry

_SOURCE = "def f(items=[]):\n    items.append(1)\n    return items\n"


def _tree(root: Path, name: str) -> Path:
    tree = root / name
    tree.mkdir()
    (tree / "bad.py").write_text(_SOURCE, encoding="utf-8")
    return tree


@pytest.fixture
def pool_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Records each pool start; the stand-in sends every task back to this process, so the run still completes."""
    calls: list[int] = []

    def fake(tasks, max_workers, out, failed, local_only, meanwhile=None):
        calls.append(len(tasks))
        local_only.extend(name for name, *_ in tasks)

    monkeypatch.setattr(registry, "_collect_pool_results", fake)
    monkeypatch.setattr(registry, "_workers_for_memory", lambda max_workers, root, exclude_dirs: 2)
    monkeypatch.setattr(registry, "physical_cpu_count", lambda: 8)
    monkeypatch.delenv("PY_CI_SHARED_AUDIT_POOL_MIN_BYTES", raising=False)
    return calls


def test_a_two_line_tree_starts_no_pool(tmp_path: Path, pool_calls: list[int]) -> None:
    findings, failed = registry.run_all_checked(_tree(tmp_path, "small"))
    assert pool_calls == [] and failed == {}
    assert any(f.check == "mutable_default" for f in findings)


def test_a_corpus_at_the_threshold_starts_a_pool(tmp_path: Path, pool_calls: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _tree(tmp_path, "big")
    monkeypatch.setattr(registry, "_POOL_MIN_SOURCE_BYTES", len(_SOURCE.encode()))
    registry.run_all_checked(tree)
    assert len(pool_calls) == 1 and pool_calls[0] >= registry.MIN_SCANNERS_PER_WORKER


def test_the_environment_overrides_the_threshold(tmp_path: Path, pool_calls: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PY_CI_SHARED_AUDIT_POOL_MIN_BYTES", "0")
    registry.run_all_checked(_tree(tmp_path, "forced"))
    assert len(pool_calls) == 1


def test_the_findings_do_not_depend_on_the_path_taken(tmp_path: Path, pool_calls: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    in_process = registry.run_all_checked(_tree(tmp_path, "one"))
    monkeypatch.setenv("PY_CI_SHARED_AUDIT_POOL_MIN_BYTES", "0")
    pooled = registry.run_all_checked(_tree(tmp_path, "two"))
    assert len(pool_calls) == 1 and in_process == pooled
