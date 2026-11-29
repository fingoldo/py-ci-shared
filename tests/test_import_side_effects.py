"""`import_side_effects`: what runs at import time, however `environ` is spelled, and whose side effect a probe records."""

from __future__ import annotations

import ast
import json
import os
import sys

import pytest

from py_ci_shared.import_side_effects import (
    ENV_REFRESH_FLAG,
    assert_imports_have_no_side_effects,
    assert_no_new_import_time_env_mutations,
    find_import_time_env_mutations,
    import_time_env_mutations,
    probe_import_side_effects,
)


@pytest.fixture(autouse=True)
def _refresh_may_grow(monkeypatch):
    """These tests seed and rewrite baselines; the shrink-only default has its own tests (test_core_baseline.py::TestShrinkOnlyRefresh)."""
    monkeypatch.setenv("PY_CI_SHARED_REFRESH_ALLOW_GROW", "1")


def _lines(source: str) -> list[int]:
    return [line for line, _ in import_time_env_mutations(ast.parse(source))]


class TestWhatRunsAtImport:
    def test_a_class_body_decorator_and_default_run_at_import(self):
        source = (
            "import os\n"
            "class T:\n"
            "    os.environ['A'] = '1'\n"
            "    def m(self):\n"
            "        os.environ['SAFE'] = '1'\n"
            "@register(os.environ.setdefault('B', ''))\n"
            "def f(x=os.environ.pop('C', None)):\n"
            "    os.environ['ALSO_SAFE'] = '1'\n"
            "g = lambda y=os.environ.setdefault('D', ''): os.environ.setdefault('LAMBDA_BODY', '')\n"
            "class U(Base, flag=os.environ.setdefault('E', '')):\n"
            "    pass\n"
        )
        assert _lines(source) == [3, 6, 7, 9, 10]

    @pytest.mark.parametrize(
        "source,expected",
        [
            ("from os import environ as E\nE['A'] = '1'\n", [2]),
            ("import os as o\no.environ.setdefault('A', '')\n", [2]),
            ("from os import putenv as p\np('A', '1')\n", [2]),
            ("from os import environ as E\nx = E.get('A')\n", []),
        ],
    )
    def test_an_aliased_environ_is_resolved(self, source, expected):
        assert _lines(source) == expected


class TestTheScan:
    def test_a_bom_test_file_is_scanned(self, tmp_path):
        (tmp_path / "test_bom.py").write_bytes(b"\xef\xbb\xbfimport os\nos.environ['A'] = '1'\n")
        assert find_import_time_env_mutations(tmp_path) == (1, ["test_bom.py::os.environ['A'] = '1'"])

    def test_an_unparsable_test_file_fails_the_gate(self, tmp_path):
        (tmp_path / "test_ok.py").write_text("x = 1\n", encoding="utf-8")
        assert_no_new_import_time_env_mutations(tmp_path)
        (tmp_path / "test_broken.py").write_text("def f(:\n", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match=r"test_broken.py"):
            assert_no_new_import_time_env_mutations(tmp_path)

    def test_a_missing_baseline_fails(self, tmp_path):
        (tmp_path / "test_ok.py").write_text("x = 1\n", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match="does not exist"):
            assert_no_new_import_time_env_mutations(tmp_path, tmp_path / "missing.json")

    def test_the_refresh_reaches_an_xdist_worker_through_the_environment(self, tmp_path, monkeypatch):
        (tmp_path / "test_x.py").write_text('import os\nos.environ["A"] = "1"\n', encoding="utf-8")
        baseline = tmp_path / "_b.json"
        monkeypatch.setattr(sys, "argv", ["-c"])
        with pytest.raises(pytest.fail.Exception):
            assert_no_new_import_time_env_mutations(tmp_path, baseline)
        monkeypatch.setenv("PY_CI_SHARED_REFRESH", ENV_REFRESH_FLAG)
        with pytest.raises(pytest.skip.Exception):
            assert_no_new_import_time_env_mutations(tmp_path, baseline)
        monkeypatch.delenv("PY_CI_SHARED_REFRESH")
        assert json.loads(baseline.read_text(encoding="utf-8")) == ["test_x.py::os.environ['A'] = '1'"]
        assert_no_new_import_time_env_mutations(tmp_path, baseline)


class TestFirstPartyAttribution:
    @pytest.fixture
    def pkg_dir(self, tmp_path):
        mods = {
            "fakereq": "def get():\n    import socket\n    socket.socket()\n",
            "fp_calls": "import fakereq\ntry:\n    fakereq.get()\nexcept Exception:\n    pass\n",
            "dep_with_effect": "import socket\ntry:\n    socket.socket()\nexcept Exception:\n    pass\n",
            "fp_imports": "import dep_with_effect\nX = 1\n",
        }
        for name, body in mods.items():
            (tmp_path / f"{name}.py").write_text(body, encoding="utf-8")
        return tmp_path

    def _env(self, pkg_dir):
        return {**os.environ, "PYTHONPATH": str(pkg_dir)}

    def test_a_first_party_call_through_a_dependency_counts(self, pkg_dir):
        result = probe_import_side_effects(["fp_calls"], env=self._env(pkg_dir))
        assert [origin for _what, origin in result.violations] == ["fakereq"]
        assert result.chains == [["fakereq", "fp_calls"]]
        with pytest.raises(pytest.fail.Exception, match=r"\(from fp_calls\)"):
            assert_imports_have_no_side_effects(["fp_calls"], first_party=("fp_calls",), env=self._env(pkg_dir))

    def test_a_dependency_s_own_import_time_effect_does_not(self, pkg_dir):
        result = probe_import_side_effects(["fp_imports"], env=self._env(pkg_dir))
        assert result.chains == [["dep_with_effect"]]
        assert_imports_have_no_side_effects(["fp_imports"], first_party=("fp_imports",), env=self._env(pkg_dir))


def test_an_environment_write_is_reported_by_key_never_by_value(tmp_path):
    """A module that loads credentials at import must fail the gate without the gate printing them."""
    (tmp_path / "loads_secret.py").write_text("import os\nos.environ['PCS_PROBE_TOKEN'] = 's3cret-value-xyz'\n", encoding="utf-8")
    result = probe_import_side_effects(["loads_secret"], block_environ=True, env={**os.environ, "PYTHONPATH": str(tmp_path)})
    reported = " ".join(what for what, _origin in result.violations)
    assert "PCS_PROBE_TOKEN" in reported, "the write was not reported at all"
    assert "s3cret-value-xyz" not in reported, "the report carries the value"


def test_a_repo_with_no_test_files_or_targets_skips_with_a_reason(tmp_path):
    # audit 37-F6: no test_*.py and no import targets leave the gates nothing to judge, so they skip
    with pytest.raises(pytest.skip.Exception, match="test_"):
        assert_no_new_import_time_env_mutations(tmp_path)
    with pytest.raises(pytest.skip.Exception, match="import target"):
        assert_imports_have_no_side_effects([])


def test_batched_isolation_reports_what_one_interpreter_per_module_reports_with_fewer_interpreters(tmp_path, monkeypatch):
    """`isolate_batch=N` probes N targets in one interpreter and drops the first-party modules between them, so a module's side effect is not hidden by a sibling's earlier import."""
    from py_ci_shared import import_side_effects as module

    pkg = tmp_path / "bp"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "shared.py").write_text("import socket\nsocket.socket()\n", encoding="utf-8")  # imported by both: only a fresh import sees it twice
    (pkg / "a.py").write_text("from bp import shared\n", encoding="utf-8")
    (pkg / "b.py").write_text("from bp import shared\n", encoding="utf-8")
    (pkg / "clean.py").write_text("X = 1\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    targets = ["bp.a", "bp.b", "bp.clean"]
    runs: list[list[str]] = []
    real = module._run_probe
    monkeypatch.setattr(module, "_run_probe", lambda targets, *a, **k: runs.append(list(targets)) or real(targets, *a, **k))
    one_each = probe_import_side_effects(targets, isolate=True, env=env)
    assert len(runs) == 3
    runs.clear()
    batched = probe_import_side_effects(targets, isolate=True, isolate_batch=3, env=env)
    assert runs == [targets]
    assert sorted(batched.violations) == sorted(one_each.violations) and len(batched.violations) == 2
    assert batched.failed == one_each.failed and batched.unimportable == one_each.unimportable


def test_a_file_that_spells_no_environment_word_is_not_walked_for_env_writes(tmp_path, monkeypatch):
    """An import-time env write names environ, putenv or unsetenv under any alias; other files are skipped before their import-time nodes are collected."""
    from py_ci_shared import import_side_effects as module

    (tmp_path / "test_plain.py").write_text("def test_a():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    (tmp_path / "test_aliased.py").write_text("from os import environ as E\n\nE['K'] = 'v'\n", encoding="utf-8")
    (tmp_path / "test_put.py").write_text("import os\n\nos.putenv('K', 'v')\n", encoding="utf-8")
    seen: list[int] = []
    real = module.import_time_env_mutations
    monkeypatch.setattr(module, "import_time_env_mutations", lambda tree: seen.append(1) or real(tree))
    parsed, keys = module.find_import_time_env_mutations(tmp_path)
    assert parsed == 3 and sorted(k.split("::")[0] for k in keys) == ["test_aliased.py", "test_put.py"]
    assert len(seen) == 2
