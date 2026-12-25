"""A file no scanner can parse is a finding of the run, not a file every check skipped silently (audit 40-F5)."""

from __future__ import annotations

import ast
from pathlib import Path

from py_ci_shared.code_audit.registry import run_all_checked


def test_an_unparsable_file_is_reported_by_run_all_checked(tmp_path: Path) -> None:
    (tmp_path / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    findings, failed = run_all_checked(tmp_path, checks=["mutable_default"], parallel=False)
    assert failed == {}
    unparsable = [f for f in findings if f.check == "unparsable"]
    assert [(f.file, f.severity) for f in unparsable] == [("broken.py", "P2")]


def test_a_file_that_the_parser_gives_up_on_is_one_too(tmp_path: Path, monkeypatch) -> None:
    """A generated sum of 3,000 terms ended the whole run with a RecursionError that named no file."""
    real_parse = ast.parse

    def parse(text, *args, **kwargs):
        if "DEEP" in text:
            raise RecursionError("maximum recursion depth exceeded during ast construction")
        return real_parse(text, *args, **kwargs)

    (tmp_path / "deep.py").write_text("DEEP = 1\n", encoding="utf-8")
    (tmp_path / "ok.py").write_text("def f(x=[]):\n    x.append(1)\n    return x\n", encoding="utf-8")
    monkeypatch.setattr(ast, "parse", parse)
    findings, failed = run_all_checked(tmp_path, checks=["mutable_default"], parallel=False)
    assert failed == {}
    assert sorted((f.check, f.file) for f in findings) == [("mutable_default", "ok.py"), ("unparsable", "deep.py")]
    assert "nested too deeply for the parser" in next(f.detail for f in findings if f.check == "unparsable")


def test_a_clean_tree_has_no_unparsable_finding(tmp_path: Path) -> None:
    (tmp_path / "ok.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
    findings, _failed = run_all_checked(tmp_path, checks=["mutable_default"], parallel=False)
    assert not [f for f in findings if f.check == "unparsable"]


def test_an_excluded_directory_is_not_reported(tmp_path: Path) -> None:
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "bad.py").write_text("def bad(:\n", encoding="utf-8")
    findings, _failed = run_all_checked(tmp_path, checks=["mutable_default"], parallel=False)
    assert not [f for f in findings if f.check == "unparsable"]


def test_the_unparsable_check_does_not_fill_the_parse_cache(tmp_path: Path) -> None:
    """The parent re-read every file of the run only to learn that it parses; keeping the trees cost memory and a size estimate per file."""
    from py_ci_shared._core import clear_parse_cache
    from py_ci_shared._core.source import parse_cache_size
    from py_ci_shared.code_audit.registry import _unparsable_findings

    (tmp_path / "ok.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
    (tmp_path / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    clear_parse_cache()
    found = _unparsable_findings(tmp_path, frozenset())
    assert [f.file for f in found] == ["broken.py"]
    assert parse_cache_size() == 0


def test_the_parent_checks_for_unparsable_files_while_the_pool_runs(monkeypatch) -> None:
    """The parent used to wait for every worker and only then parse the whole corpus once more (23 s serial on mlframe, py-spy)."""
    import concurrent.futures

    from py_ci_shared.code_audit import registry

    events: list[str] = []

    class Future:
        def result(self):
            events.append("result")
            return [], None

    class Pool:
        def __init__(self, max_workers):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def submit(self, fn, task):
            events.append("submit")
            return Future()

    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", Pool)
    registry._collect_pool_results([("a", None, Path("."), frozenset(), {})], 2, [], {}, [], meanwhile=lambda: events.append("meanwhile"))
    assert events == ["submit", "meanwhile", "result"]
