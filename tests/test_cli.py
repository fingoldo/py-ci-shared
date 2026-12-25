"""``py-ci-shared``: the umbrella CLI over [tool.py_ci_shared], and the config loader and runner behind it."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Optional, Union

import pytest

from py_ci_shared import __version__, cli, registry
from py_ci_shared._core.config import ConfigError, load_config, resolve_kwargs
from py_ci_shared._core.refresh import ENV_VAR
from py_ci_shared._core.runner import ERROR, FAILED, PASSED, GateResult, budget_verdict, run_gate

CLEAN = "SQL = 'SELECT 1'\n\n\ndef f(x):\n    return x == SQL\n"
DIRTY = "SQL = 'SELECT 1'\n\n\ndef f(x):\n    return x is SQL\n"


def _repo(tmp_path: Path, table: str, files: "dict[str, str] | None" = None) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "pyproject.toml").write_bytes(("[project]\nname = 'demo'\nversion = '0.1.0'\n\n" + table).encode())
    for rel, text in (files or {}).items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode())
    return tmp_path


IDENTITY = '[tool.py_ci_shared.gates.identity_comparisons]\nfiles = ["pkg/**/*.py"]\n'


class TestLoadConfig:
    def test_no_table_is_none_so_the_plugin_stays_silent(self, tmp_path):
        assert load_config(_repo(tmp_path, "")) is None

    def test_enable_and_tables_become_runs_with_reserved_keys_split_off(self, tmp_path):
        repo = _repo(
            tmp_path,
            '[tool.py_ci_shared]\nenable = ["naive_utcnow"]\nbudget = "fail"\n'
            '[tool.py_ci_shared.gates.rounds]\nmodule = "audit_round_format"\nentry = "assert_rounds_countable"\n'
            'budget_s = 5\naudits_dir = "audits"\n'
            '[tool.py_ci_shared.gates.off]\nmodule = "naive_utcnow"\nenabled = false\n',
        )
        config = load_config(repo)
        assert config is not None and config.budget == "fail"
        assert [(r.name, r.module, r.entry) for r in config.gates] == [
            ("naive_utcnow", "naive_utcnow", None),
            ("rounds", "audit_round_format", "assert_rounds_countable"),
        ]
        rounds = config.gate("rounds")
        assert rounds.kwargs == {"audits_dir": "audits"} and rounds.budget_s == 5.0

    @pytest.mark.parametrize(
        "table, needle",
        [
            ('[tool.py_ci_shared]\nbudget = "loud"\n', "budget"),
            ("[tool.py_ci_shared]\nenabel = []\n", "unknown key"),
            ('[tool.py_ci_shared]\nenable = ["x"]\n[tool.py_ci_shared.gates.x]\nroot = "."\n', "both"),
            ("[tool.py_ci_shared\n", "not valid TOML"),
        ],
    )
    def test_malformed_tables_fail_loudly(self, tmp_path, table, needle):
        with pytest.raises(ConfigError, match=needle):
            load_config(_repo(tmp_path, table))

    def test_the_secret_shapes_data_table_is_not_an_unknown_key(self, tmp_path):
        table = '[tool.py_ci_shared]\n[tool.py_ci_shared.secret_shapes]\nupwork_token = "oauth2v2_[0-9a-f]{32}"\n'
        config = load_config(_repo(tmp_path, table))
        assert config is not None and config.gates == ()


class TestResolveKwargs:
    def test_paths_follow_the_annotation_and_globs_expand(self, tmp_path):
        (tmp_path / "a").mkdir()
        (tmp_path / "a" / "x.py").write_text("", encoding="utf-8")
        (tmp_path / "a" / "y.py").write_text("", encoding="utf-8")

        def gate(files: "list[Path]", out_path: "Path", label: str, repo_root: "Path") -> None: ...

        kwargs = resolve_kwargs(gate, {"files": ["a/*.py"], "out_path": "b.json", "label": "a/*.py"}, tmp_path)
        assert kwargs["files"] == [tmp_path / "a" / "x.py", tmp_path / "a" / "y.py"]
        assert kwargs["out_path"] == tmp_path / "b.json"
        assert kwargs["label"] == "a/*.py", "a str-annotated value must not become a path"
        assert kwargs["repo_root"] == tmp_path, "an omitted repo_root is filled in"

    def test_a_one_or_many_parameter_keeps_a_plain_string_as_one_directory(self, tmp_path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_a.py").write_text("", encoding="utf-8")

        def gate(tests_root: "Union[str, Path, Iterable[Union[str, Path]]]", files: "list[Path]") -> None: ...

        kwargs = resolve_kwargs(gate, {"tests_root": "tests", "files": "tests"}, tmp_path)
        assert kwargs["tests_root"] == tmp_path / "tests", "a directory given as a string is one path, not a one-file list"
        assert kwargs["files"] == [tmp_path / "tests"], "a list-only parameter still gets a list"
        kwargs = resolve_kwargs(gate, {"tests_root": "tests/*.py"}, tmp_path)
        assert kwargs["tests_root"] == [tmp_path / "tests" / "test_a.py"], "a glob still expands"

    def test_the_real_gate_reads_a_tests_root_string_as_a_directory(self, tmp_path):
        from py_ci_shared.no_xfail_to_defer import assert_no_xfail_to_defer

        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_a.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
        assert_no_xfail_to_defer(**resolve_kwargs(assert_no_xfail_to_defer, {"tests_root": "tests"}, tmp_path))

    def test_names_decide_when_there_is_no_annotation(self, tmp_path):
        def gate(md_files, tests_dir, pattern):  # type: ignore[no-untyped-def]
            ...

        kwargs = resolve_kwargs(gate, {"md_files": ["README.md"], "tests_dir": "tests", "pattern": "x"}, tmp_path)
        assert kwargs == {"md_files": [tmp_path / "README.md"], "tests_dir": tmp_path / "tests", "pattern": "x"}

    @pytest.mark.parametrize(
        ("annotation", "given", "expected"),
        [
            ("frozenset[str]", ["a", "b"], frozenset({"a", "b"})),
            ("'frozenset[str] | None'", ["a"], frozenset({"a"})),
            ("Optional[FrozenSet[str]]", ["a"], frozenset({"a"})),
            (Optional[frozenset[str]], ["a"], frozenset({"a"})),  # the objects themselves, in a module without `from __future__ import annotations`
            (frozenset, ["a"], frozenset({"a"})),
            ("AbstractSet[str]", ["a"], frozenset({"a"})),
            ("set[str]", ["a"], {"a"}),
            ("typing.Set[str]", ["a"], {"a"}),
            ("frozenset[tuple[str | None, str]]", [["messages", "create"]], frozenset({("messages", "create")})),
            ("Sequence[str] | frozenset[str]", ["a"], ["a"]),
            ("Collection[str]", ["a"], ["a"]),
            ("list[set[str]]", ["a"], ["a"]),
            ("frozenset[str]", "a", "a"),
        ],
    )
    def test_a_list_for_a_parameter_that_takes_a_set_becomes_one(self, tmp_path, annotation, given, expected):
        def gate(names) -> None:  # type: ignore[no-untyped-def]
            ...

        gate.__annotations__["names"] = annotation
        names = resolve_kwargs(gate, {"names": given}, tmp_path)["names"]
        assert names == expected
        assert type(names) is type(expected)

    def test_an_unknown_key_names_the_signature(self, tmp_path):
        def gate(root: "Path") -> None: ...

        with pytest.raises(ConfigError, match=r"takes no argument\(s\) \['rot'\]"):
            resolve_kwargs(gate, {"rot": "."}, tmp_path)


class TestRunGate:
    def test_pass_fail_and_error_are_told_apart(self, tmp_path):
        repo = _repo(tmp_path, IDENTITY + '[tool.py_ci_shared.gates.bad]\nmodule = "identity_comparisons"\nnope = 1\n', {"pkg/m.py": DIRTY})
        config = load_config(repo)
        assert config is not None
        failed = run_gate(config, config.gate("identity_comparisons"))
        assert failed.status == FAILED and "m.py:5" in failed.message
        error = run_gate(config, config.gate("bad"))
        assert error.status == ERROR and "nope" in error.message
        (repo / "pkg" / "m.py").write_text(CLEAN, encoding="utf-8")
        assert run_gate(config, config.gate("identity_comparisons")).status == PASSED

    def test_an_unregistered_module_and_a_wrong_entry_are_config_errors(self, tmp_path):
        repo = _repo(
            tmp_path,
            '[tool.py_ci_shared.gates.ghost]\nroot = "."\n[tool.py_ci_shared.gates.wrong]\nmodule = "naive_utcnow"\nentry = "assert_nothing"\n'
            '[tool.py_ci_shared.gates.lib]\nmodule = "dart_scanners"\n',
        )
        config = load_config(repo)
        assert config is not None
        results = {r.name: run_gate(config, r) for r in config.gates}
        assert all(r.status == ERROR for r in results.values())
        assert "unknown py-ci-shared module" in results["ghost"].message
        assert "assert_nothing" in results["wrong"].message
        assert "library" in results["lib"].message

    def test_refresh_sets_the_env_only_for_the_call_and_the_cwd_is_restored(self, tmp_path, monkeypatch):
        monkeypatch.delenv(ENV_VAR, raising=False)
        repo = _repo(tmp_path, '[tool.py_ci_shared.gates.loc_budget]\nfiles = ["pkg/*.py"]\nroot = "."\nbaseline_path = "b.json"\n', {"pkg/m.py": CLEAN})
        config = load_config(repo)
        assert config is not None
        cwd = os.getcwd()
        missing = run_gate(config, config.gate("loc_budget"))
        assert missing.status == FAILED and not (repo / "b.json").exists(), "a missing baseline fails and is not written"
        run_gate(config, config.gate("loc_budget"), refresh=True)
        assert json.loads((repo / "b.json").read_text(encoding="utf-8")) == {}
        refresh_left_set = ENV_VAR in os.environ  # a bool: pytest would print the whole environment for os.environ.get
        assert not refresh_left_set and os.getcwd() == cwd
        assert run_gate(config, config.gate("loc_budget")).status == PASSED

    def test_the_budget_verdict(self):
        slow = GateResult("g", PASSED, "", seconds=3.0, budget_s=1.0)
        assert budget_verdict(slow, "off") is None
        assert "over its 1s budget" in (budget_verdict(slow, "warn") or "")
        assert budget_verdict(GateResult("g", PASSED, "", 0.5, 1.0), "fail") is None


class TestCommandLine:
    def test_run_all_exit_codes(self, tmp_path, capsys):
        repo = _repo(tmp_path, IDENTITY, {"pkg/m.py": DIRTY})
        assert cli.main(["run-all", "--repo", str(repo)]) == 1
        assert "FAIL  identity_comparisons" in capsys.readouterr().out
        (repo / "pkg" / "m.py").write_text(CLEAN, encoding="utf-8")
        assert cli.main(["run-all", "--repo", str(repo)]) == 0
        assert cli.main(["run", "nothing_enabled", "--repo", str(repo)]) == 2
        assert cli.main(["run-all", "--repo", str(_repo(tmp_path / "bare", ""))]) == 2

    def test_budget_fail_mode_fails_a_passing_gate_that_ran_too_long(self, tmp_path, capsys):
        repo = _repo(tmp_path, '[tool.py_ci_shared]\nbudget = "fail"\n' + IDENTITY + "budget_s = 0.000001\n", {"pkg/m.py": CLEAN})
        assert cli.main(["run-all", "--repo", str(repo)]) == 1
        assert "BUDGET" in capsys.readouterr().out

    def test_list_and_the_markdown_catalogue(self, capsys):
        assert cli.main(["list"]) == 0
        out = capsys.readouterr().out
        assert all(spec.name in out for spec in registry.GATES)
        assert cli.main(["list", "--markdown"]) == 0
        assert capsys.readouterr().out.strip() == registry.render_catalogue()

    def test_config_path_points_at_the_shipped_file(self, capsys):
        assert cli.main(["config-path", "ruff-base"]) == 0
        path = Path(capsys.readouterr().out.strip())
        assert path.name == "ruff-base.toml" and path.is_file()

    def test_tool_forwards_to_a_module_main(self, capsys):
        with pytest.raises(SystemExit) as info:
            cli.main(["tool", "worktree_hygiene", "--help"])
        assert info.value.code == 0
        assert "usage" in capsys.readouterr().out.lower()
        assert cli.main(["tool", "naive_utcnow"]) == 2, "a module without a main is a usage error"

    def test_version(self, capsys):
        assert cli.main(["version"]) == 0
        assert capsys.readouterr().out.strip() == __version__


class TestAudit20261003:
    """Regressions for audit 2026-10-03 (20_core_infra.md) K-1, K-3, K-7, K-11, K-12."""

    def _cli(self, repo: Path, *args: str):  # type: ignore[no-untyped-def]
        import subprocess
        import sys

        src = str(Path(__file__).resolve().parents[1] / "src")
        env = {**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1251", "PYTHONPATH": src}
        return subprocess.run([sys.executable, "-m", "py_ci_shared.cli", *args, "--repo", str(repo)], capture_output=True, env=env, timeout=240)

    def test_k1_a_finding_the_console_cannot_encode_is_escaped_not_a_crash(self, tmp_path):
        repo = _repo(tmp_path, '[tool.py_ci_shared]\nenable = ["naive_utcnow"]\n', {"src/\u6570\u636e.py": "import datetime\ndatetime.datetime.utcnow()\n"})
        proc = self._cli(repo, "run", "naive_utcnow")
        out = proc.stdout.decode("cp1251")
        assert proc.returncode == 1, out + proc.stderr.decode("cp1251", "replace")
        assert "Traceback" not in proc.stderr.decode("cp1251", "replace")
        assert "\\u6570\\u636e.py:2" in out and "0 passed, 1 failed" in out, out

    def test_k1_an_error_gate_keeps_exit_2_on_a_console_that_cannot_print_it(self, tmp_path):
        repo = _repo(tmp_path, '[tool.py_ci_shared]\nenable = ["\u6570\u636e"]\n')
        proc = self._cli(repo, "run-all")
        out = proc.stdout.decode("cp1251")
        assert proc.returncode == 2, out + proc.stderr.decode("cp1251", "replace")
        assert "ERROR" in out and "1 error" in out, out

    def test_k3_globs_work_under_a_root_with_glob_characters(self, tmp_path):
        repo = _repo(tmp_path / "proj[1]", "", {"src/a.py": "x = 1\n"})
        out = resolve_kwargs(_takes_files, {"files": ["src/*.py"]}, repo)
        assert out["files"] == [repo / "src" / "a.py"]

    def test_k3_a_glob_that_matches_nothing_is_a_config_error(self, tmp_path):
        repo = _repo(tmp_path, "", {"src/a.py": "x = 1\n"})
        with pytest.raises(ConfigError, match="matches no file"):
            resolve_kwargs(_takes_files, {"files": ["lib/*.py"]}, repo)

    @pytest.mark.parametrize(
        "table, needle",
        [
            ('[tool.py_ci_shared]\nenable = "naive_utcnow"\n', "enable"),
            ('[tool.py_ci_shared]\nenable = ["naive_utcnow", "naive_utcnow"]\n', "twice"),
            ('[tool.py_ci_shared]\nenable = ["naive_utcnow", "naive-utcnow"]\n', "twice"),
            ('[tool.py_ci_shared.gates.g]\nmodule = "naive_utcnow"\nbudget_s = "fast"\n', "budget_s"),
            ('[tool.py_ci_shared.gates.g]\nmodule = "naive_utcnow"\nbudget_s = -1\n', "budget_s"),
            ('[tool.py_ci_shared.gates.g]\nmodule = "naive_utcnow"\nentry = 5\n', "entry"),
            ('[tool.py_ci_shared.gates.g]\nmodule = ["x"]\n', "module"),
            ('[tool.py_ci_shared.gates.g]\nmodule = "naive_utcnow"\nenabled = "no"\n', "enabled"),
        ],
    )
    def test_k7_malformed_shapes_are_config_errors_naming_the_key(self, tmp_path, table, needle):
        with pytest.raises(ConfigError, match=needle):
            load_config(_repo(tmp_path, table))

    def test_k7_a_bad_budget_is_exit_2_not_a_traceback(self, tmp_path, capsys):
        repo = _repo(tmp_path, '[tool.py_ci_shared.gates.g]\nmodule = "naive_utcnow"\nbudget_s = "fast"\n')
        assert cli.main(["run-all", "--repo", str(repo)]) == 2
        assert "budget_s" in capsys.readouterr().err

    def test_k11_a_configuration_error_has_no_budget_line(self, tmp_path, capsys):
        repo = _repo(tmp_path, '[tool.py_ci_shared]\nenable = ["ab"]\n')
        assert cli.main(["run-all", "--repo", str(repo)]) == 2
        captured = capsys.readouterr()
        assert "ERROR ab" in captured.out and "BUDGET" not in captured.err, captured.err
        assert budget_verdict(GateResult("ab", ERROR, "configuration: x", seconds=0.01, budget_s=0.0), "warn") is None
        assert budget_verdict(GateResult("ab", FAILED, "x", seconds=0.01, budget_s=0.0), "warn") is not None  # control

    def test_k12_run_accepts_the_dashed_name_and_lists_what_is_enabled(self, tmp_path, capsys):
        repo = _repo(tmp_path, '[tool.py_ci_shared]\nenable = ["naive_utcnow"]\n', {"src/m.py": "x = 1\n"})
        assert cli.main(["run", "naive-utcnow", "--repo", str(repo)]) == 0
        assert "PASS  naive_utcnow" in capsys.readouterr().out
        assert cli.main(["run", "nope", "--repo", str(repo)]) == 2
        assert "enabled: naive_utcnow" in capsys.readouterr().err


def test_run_all_with_nothing_enabled_says_how_to_enable_a_gate(tmp_path, capsys):
    assert cli.main(["run-all", "--repo", str(_repo(tmp_path, "[tool.py_ci_shared]\nenable = []\n"))]) == 2
    told = capsys.readouterr().err
    assert 'enable = ["name"]' in told and "[tool.py_ci_shared.gates.<name>]" in told and "`py-ci-shared list`" in told


def _takes_files(files: "list[Path]") -> None:
    """A stand-in entry whose ``files`` takes a list of paths."""


def test_over_budget_is_announced_under_warn_without_changing_the_exit_code(monkeypatch, tmp_path, capsys):
    """35-F4: a gate 10x over budget used to leave one stderr line in a log; now the totals carry a BUDGET line, Actions gets an annotation, the job summary a block, and exit stays 0."""
    from py_ci_shared import cli

    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    slow = GateResult("slow_gate", PASSED, "", seconds=30.0, budget_s=3.0)
    fast = GateResult("fast_gate", PASSED, "", seconds=0.1, budget_s=3.0)
    assert cli._report([slow, fast], "warn") == 0
    out = capsys.readouterr().out
    assert "BUDGET 1 gate(s) over budget" in out and "exit code unchanged" in out
    assert "::warning title=py-ci-shared gate over budget::slow_gate" in out and "fast_gate took" not in out
    assert "slow_gate" in summary.read_text(encoding="utf-8") and "fast_gate" not in summary.read_text(encoding="utf-8")
    assert cli._report([slow], "fail") == 1  # control: fail mode still fails
    assert cli._report([fast], "warn") == 0


def test_a_failed_or_errored_gate_gets_an_error_annotation_under_actions(monkeypatch, capsys):
    """49-F3: a FAIL or ERROR row used to print no annotation under Actions, so the run page showed only the exit code."""
    from py_ci_shared import cli
    from py_ci_shared._core.runner import ERROR, FAILED

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    cli._report([GateResult("naive_utcnow", FAILED, "1 use of utcnow\nsecond line", seconds=0.3, budget_s=3.0)], "warn")
    cli._report([GateResult("boom", ERROR, "KeyError: x", seconds=0.1, budget_s=3.0)], "warn")
    out = capsys.readouterr().out
    assert "::error title=py-ci-shared naive_utcnow FAIL::1 use of utcnow" in out
    assert "second line" not in out.split("::error")[1].splitlines()[0]
    assert "::error title=py-ci-shared boom ERROR::KeyError: x" in out
