"""Cost guards of ``effect_assertion_parity.build_import_map`` and the assert pass (kept apart from test_effect_assertion_parity.py, which sits at the 1,000-line budget)."""

from __future__ import annotations


def test_the_import_map_computes_each_relative_path_once_not_once_per_edge(tmp_path, monkeypatch):
    """A test reaches hundreds of modules and each edge used to cost two ``relative_to`` calls (314,217 of them, 6 s self and 97 s under the profiler, over mlframe's 2,505 modules): a path is made relative once."""
    from pathlib import Path

    from py_ci_shared.effect_assertion_parity import build_import_map

    modules = 20
    for i in range(modules):
        (tmp_path / f"mod{i}.py").write_text("X = 1\n", encoding="utf-8")
    for j in range(modules):
        imports = "".join(f"import mod{i}\n" for i in range(modules))
        (tmp_path / f"test_t{j}.py").write_text(imports + "\n\ndef test_x():\n    assert mod0.X == 1\n", encoding="utf-8")
    calls = []
    real = Path.relative_to
    monkeypatch.setattr(Path, "relative_to", lambda self, *a, **k: calls.append(1) or real(self, *a, **k))
    found = build_import_map(tmp_path)
    assert sorted(found) == sorted(f"mod{i}.py" for i in range(modules)) and all(len(v) == modules for v in found.values())
    assert len(calls) < 2 * modules * modules // 2, f"{len(calls)} relative_to calls for {modules} tests x {modules} modules"


def test_the_bulk_parses_of_the_import_map_and_the_assert_pass_run_with_the_collector_paused(tmp_path, monkeypatch):
    """Both passes parse and keep every module (an acyclic tree), so the collector only re-walks the trees just built: it is off for them and back on after, as in ``scan_python``."""
    import gc

    from py_ci_shared import effect_assertion_parity as module

    (tmp_path / "mod.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "test_mod.py").write_text("import mod\n\n\ndef test_x():\n    assert mod.X == 1\n", encoding="utf-8")
    seen: dict[str, bool] = {}
    for name in ("_import_map", "_unasserted_effects"):
        real = getattr(module, name)
        monkeypatch.setattr(module, name, lambda *a, _real=real, _name=name, **k: seen.setdefault(_name, gc.isenabled()) is None or _real(*a, **k))
    assert gc.isenabled()
    module.build_import_map(tmp_path)
    module.find_unasserted_effects(tmp_path, {"mod.py": ["test_mod.py"]})
    assert seen == {"_import_map": False, "_unasserted_effects": False} and gc.isenabled()
