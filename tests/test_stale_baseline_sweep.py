"""The sweep names a consumer baseline that a strict ratchet turns red, and leaves the consumer untouched (audit 42-F4)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from py_ci_shared._core.git import run_git
from py_ci_shared import stale_baseline_sweep
from py_ci_shared.stale_baseline_sweep import main, render_markdown, sweep_repo

_TEST = """
from py_ci_shared.baseline_ratchet import Baseline


def test_gate():
    b = Baseline("size", directory="baselines")
    assert b.enforce({"a.py": "x"}, label="size", guidance="g") == 0
"""


def _consumer(tmp_path: Path, accepted: dict) -> Path:
    repo = tmp_path / "consumer"
    (repo / "tests").mkdir(parents=True)
    (repo / "baselines").mkdir()
    (repo / "tests" / "test_gate.py").write_text(_TEST, encoding="utf-8")
    (repo / "baselines" / "size.json").write_text(json.dumps({"accepted": accepted}), encoding="utf-8")
    run_git(repo, "init", "-q", check=True)
    run_git(repo, "add", "-A", check=True)
    run_git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "init", check=True)
    return repo


# A child pytest start-up costs seconds, so each consumer is swept once per module.


@pytest.fixture(scope="module")
def stale(tmp_path_factory):
    repo = _consumer(tmp_path_factory.mktemp("stale"), {"a.py": "n", "gone.py": "n", "gone2.py": "n"})
    return sweep_repo(repo)


def test_a_stale_entry_is_reported_with_its_count_and_key(stale):
    assert [(r.api, r.gate, r.stale) for r in stale.rows] == [("ratchet", "size", 2)]
    assert set(stale.rows[0].keys) == {"gone.py", "gone2.py"}
    assert stale.rows[0].baseline == "baselines/size.json"
    assert "| consumer |" in render_markdown([stale]) and "yes" in render_markdown([stale])


def test_a_clean_consumer_has_no_rows_and_the_checkout_is_not_written(tmp_path):
    repo = _consumer(tmp_path, {"a.py": "n"})
    before = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*") if ".git" not in p.parts)
    result = sweep_repo(repo)
    assert result.rows == [] and result.test_files == 1 and "1 passed" in result.pytest_summary
    assert sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*") if ".git" not in p.parts) == before


def test_a_repo_that_is_not_a_checkout_is_not_measured_not_clean(tmp_path):
    result = sweep_repo(tmp_path)
    assert result.problem and "not measured" in render_markdown([result])


def test_the_cli_exit_code_follows_fail_on_stale(stale, monkeypatch, tmp_path):
    monkeypatch.setattr(stale_baseline_sweep, "sweep_repo", lambda *a, **k: stale)
    assert main([str(tmp_path)]) == 0
    assert main([str(tmp_path), "--fail-on-stale"]) == 1


def test_the_nested_run_does_not_inherit_the_parent_coverage_keys_or_addopts(monkeypatch, tmp_path):
    """Inherited, they point the nested pytest at the parent's coverage data file: statement data next to branch data ends the parent INTERNALERROR."""
    monkeypatch.setenv("COV_CORE_DATAFILE", "/parent/.coverage")
    monkeypatch.setenv("COV_CORE_SOURCE", "py_ci_shared")
    monkeypatch.setenv("COVERAGE_FILE", "/parent/.coverage")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--cov-fail-under=99")
    monkeypatch.setenv("UNRELATED_KEY", "kept")

    env = stale_baseline_sweep._pytest_env(tmp_path, tmp_path / "out.json")

    assert not [k for k in env if k.startswith(("COV_CORE_", "COVERAGE_"))]
    assert "PYTEST_ADDOPTS" not in env
    assert env["UNRELATED_KEY"] == "kept"
    assert env[stale_baseline_sweep.OUT_ENV] == str(tmp_path / "out.json")


def test_the_nested_run_never_reseeds_and_drops_the_plugin_only_without_gates(tmp_path):
    """Every nested run disables pytest-randomly; the py_ci_shared plugin goes only where no ``[tool.py_ci_shared]`` table declares gates."""
    flags = stale_baseline_sweep._nested_plugin_flags(tmp_path)
    assert "no:randomly" in flags and "no:py_ci_shared" in flags

    (tmp_path / "pyproject.toml").write_text('[tool.py_ci_shared]\ncheck = "on"\n', encoding="utf-8")
    gated = stale_baseline_sweep._nested_plugin_flags(tmp_path)
    assert "no:randomly" in gated and "no:py_ci_shared" not in gated


def test_a_consumer_tree_that_names_benchmark_keeps_that_plugin_in_the_nested_run(tmp_path, monkeypatch):
    """The sweep shares the harness's isolation: an installed plugin the consumer's tests name stays on, the others installed go."""
    from py_ci_shared import _mutation_runner as runner

    monkeypatch.setattr(runner, "_installed_plugin_names", lambda: frozenset({"benchmark", "hypothesispytest"}))
    runner._tree_mentions_dash.cache_clear()
    runner._plugins_named_in.cache_clear()
    (tmp_path / "test_bench.py").write_text("def test_it(benchmark):\n    benchmark(len, [1])\n", encoding="utf-8")
    flags = stale_baseline_sweep._nested_plugin_flags(tmp_path)
    assert "no:benchmark" not in flags
    assert "no:hypothesispytest" in flags


def test_one_consumer_that_goes_wrong_does_not_cost_the_results_of_the_others(tmp_path, monkeypatch, capsys):
    """One process left running by a consumer's test ended the sweep with a traceback, and hours of finished results were never printed."""
    real = stale_baseline_sweep._sweep_in

    def sweep(dest, repo, result, **options):
        if repo.name == "held":
            raise RecursionError("maximum recursion depth exceeded")
        if repo.name == "last":
            assert "| plain |" in report.read_text(encoding="utf-8"), "the report holds what is finished so far"
        real(dest, repo, result, **options)

    report = tmp_path / "sweep.md"
    monkeypatch.setattr(stale_baseline_sweep, "_sweep_in", sweep)
    monkeypatch.setattr(stale_baseline_sweep, "_snapshot", lambda repo, dest: "abc1234")
    monkeypatch.setattr(stale_baseline_sweep, "_gate_test_files", lambda tree: ["tests/test_x.py"])
    monkeypatch.setattr(stale_baseline_sweep, "_run_pytest", lambda *a, **k: ("1 passed", ""))
    for name in ("plain", "held", "last"):
        (tmp_path / name).mkdir()
    assert main([*(str(tmp_path / name) for name in ("plain", "held", "last")), "--output", str(report)]) == 0
    printed = capsys.readouterr()
    assert report.read_text(encoding="utf-8") in printed.out.replace("\r\n", "\n")
    assert "the sweep failed: RecursionError" in printed.out and printed.out.count("1 passed") == 2
    assert [line.split(": ")[1] for line in printed.err.splitlines() if line.startswith("stale_baseline_sweep: ")] == ["plain", "held", "last"]


def test_a_run_over_its_time_is_stopped_with_its_children_and_reported(tmp_path, monkeypatch):
    """Only pytest itself was stopped; a child that it had started went on and held the snapshot."""
    from py_ci_shared import _mutation_runner

    asked = {}

    def over_time(cmd, *, cwd, env, timeout):
        asked.update(cwd=cwd, timeout=timeout)
        (tmp_path / "rows.jsonl").write_text('{"api": "core", "gate": "g", "baseline": "b.json", "stale": 1, "keys": ["k"]}\n{"api": "co', encoding="utf-8")

    monkeypatch.setattr(_mutation_runner, "run_with_deadline", over_time)
    summary, problem = stale_baseline_sweep._run_pytest(tmp_path, ["test_x.py"], tmp_path / "rows.jsonl", python="python", timeout=5)
    assert (summary, problem) == ("", "pytest timed out after 5s; the rows are partial") and asked == {"cwd": tmp_path, "timeout": 5}
    assert [row.gate for row in stale_baseline_sweep._read_rows(tmp_path / "rows.jsonl")] == ["g"], "half a row is left out"


def test_the_nested_run_does_not_get_the_repository_of_a_git_hook(monkeypatch, tmp_path):
    """With it, ``git init`` and ``git commit`` of a consumer's test went to the repository the sweep was started from."""
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "victim" / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", "index")
    assert not {"GIT_DIR", "GIT_INDEX_FILE"} & set(stale_baseline_sweep._pytest_env(tmp_path, tmp_path / "out.jsonl"))


def test_the_folder_of_the_report_is_made_before_the_first_consumer(tmp_path, monkeypatch, capsys):
    """One consumer may take half an hour, and its result was lost with ``FileNotFoundError``."""
    swept = []
    monkeypatch.setattr(stale_baseline_sweep, "sweep_repo", lambda repo, **_: swept.append(repo.name) or stale_baseline_sweep.RepoResult(repo=repo.name))
    report = tmp_path / "new" / "folder" / "report.md"
    assert stale_baseline_sweep.main([str(tmp_path / "a"), str(tmp_path / "b"), "--output", str(report)]) == 0
    assert swept == ["a", "b"] and "| b |" in report.read_text(encoding="utf-8")

    in_the_way = tmp_path / "file"
    in_the_way.write_text("", encoding="utf-8")
    assert stale_baseline_sweep.main([str(tmp_path / "a"), "--output", str(in_the_way / "report.md")]) == 2 and swept == ["a", "b"]

    report.unlink()
    report.mkdir()  # so that no report can be written there
    capsys.readouterr()
    assert stale_baseline_sweep.main([str(tmp_path / "a"), str(tmp_path / "b"), "--output", str(report)]) == 0
    assert swept == ["a", "b", "a", "b"] and "| b |" in capsys.readouterr().out
