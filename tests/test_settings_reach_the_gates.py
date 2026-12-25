"""What a table in ``pyproject.toml`` says reaches a gate the way the gate reads it: text stays text, and a path becomes one.

The name of an argument used to decide over its annotation. ``closed_dir: str`` arrived as a ``Path`` and the gate ended in an AttributeError, and the
pathspecs ``paths: Sequence[str]`` arrived as the files that exist today, so a deleted log was no finding.
"""

from __future__ import annotations

import importlib
import inspect
import re
from pathlib import Path

import pytest

from _git_repo_helper import make_repo

from py_ci_shared import ci_pin_version_skew, registry
from py_ci_shared._core.config import load_config, resolve_kwargs
from py_ci_shared._core.git import run_git
from py_ci_shared._core.runner import FAILED, PASSED, run_gate


def _write(root: Path, files: "dict[str, str]") -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _verdict(root: Path, gate: str, table: str) -> "tuple[str, str]":
    """The status and the message of *gate* in the repository *root*, with *table* as its settings."""
    _write(root, {"pyproject.toml": f'[project]\nname = "demo"\nversion = "1.0"\n\n[tool.py_ci_shared.gates.{gate}]\n{table}\n'})
    config = load_config(root)
    assert config is not None
    result = run_gate(config, config.gate(gate))
    assert str(root) not in result.message and root.as_posix() not in result.message, "a message must not show the path of this machine"
    return result.status, result.message


@pytest.fixture
def logs(tmp_path: Path) -> Path:
    """A repository whose second commit deletes one of two logs."""
    root = make_repo(tmp_path / "repo", {"logs/a.jsonl": "1\n2\n", "logs/b.jsonl": "1\n2\n"})
    run_git(root, "rm", "-q", "logs/b.jsonl", check=True)
    run_git(root, "commit", "-q", "-m", "lose a log", check=True)
    return root


@pytest.mark.parametrize("paths", ['["logs/*.jsonl"]', '["*.jsonl"]', '["logs"]', '["logs/b.jsonl"]'])
def test_a_pathspec_reaches_git_as_it_is_written(logs, paths):
    status, message = _verdict(logs, "append_only_log_shrink", f"paths = {paths}")
    assert status == FAILED and "logs/b.jsonl" in message, message


def test_a_path_that_no_commit_touched_is_named(logs):
    status, message = _verdict(logs, "append_only_log_shrink", 'paths = ["old_logs"]')
    assert status != PASSED and "ever touched old_logs" in message, message


def test_closed_rounds_can_lie_in_a_folder_of_their_own(tmp_path):
    root = make_repo(tmp_path / "repo", {"audits/closed/01.md": "first\nsecond\n"}, tags=["base"])
    table = 'base = "base"\nclosed_dir = "audits/closed"'
    assert _verdict(root, "closed_audit_rounds", table)[0] == PASSED
    _write(root, {"audits/closed/01.md": "first\n"})
    run_git(root, "commit", "-q", "-a", "-m", "shorten a closed round", check=True)
    status, message = _verdict(root, "closed_audit_rounds", table)
    assert status == FAILED and "audits/closed/01.md" in message, message


def test_dispositions_are_looked_up_in_the_folder_that_the_table_names(tmp_path):
    _write(tmp_path, {"checks/test_a.py": "def test_there():\n    pass\n", "audits/01.md": "**Disposition:** RESOLVED, held by `test_there`.\n"})
    table = 'audit_files = ["audits/*.md"]\ntests_dir = "checks"'
    status, message = _verdict(tmp_path, "disposition_test_references", table)
    assert status == PASSED, message
    _write(tmp_path, {"audits/02.md": "**Disposition:** RESOLVED, held by `test_gone` and by `checks/test_b.py`.\n"})
    status, message = _verdict(tmp_path, "disposition_test_references", table)
    assert status == FAILED, message
    assert "02.md: `test_gone`: no test of that name in checks/" in message and "02.md: `checks/test_b.py`: no such test file" in message


def test_the_folder_of_the_workflows_is_named_in_a_finding(tmp_path, monkeypatch):
    """The finding about the installed metadata names the folder, and sorting it among the others compared a Path with a text."""
    monkeypatch.setattr(ci_pin_version_skew, "metadata_mismatch", lambda *versions: "the metadata says something else")
    pins = "      - run: pip install 'py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared@v0.0.1'\n"
    _write(tmp_path, {"ci/flows/a.yml": f"jobs:\n  a:\n    steps:\n{pins}", "ci/flows/b.yml": f"jobs:\n  b:\n    steps:\n{pins}"})
    status, message = _verdict(tmp_path, "ci_pin_version_skew", 'workflows_dir = "ci/flows"')
    assert status == FAILED and "ci/flows:0" in message and "ci/flows/a.yml:4" in message, message


def test_the_baseline_folder_is_shown_as_it_is_written(tmp_path):
    _write(tmp_path, {"tool/run.sh": "if ! command -v docker; then\n  echo SKIPPED\n  exit 0\nfi\n"})
    status, message = _verdict(tmp_path, "skip_as_pass", 'baseline_dir = "ci/accepted"')
    assert status == FAILED and "ci/accepted/skip_as_pass.json" in message, message
    _write(tmp_path, {"ci/accepted/skip_as_pass.json": '{"accepted": {"tool/run.sh: echo SKIPPED": "docker is optional on a laptop"}}'})
    status, message = _verdict(tmp_path, "skip_as_pass", 'baseline_dir = "ci/accepted"')
    assert status == PASSED, message


def test_the_versions_of_a_pattern_are_named_by_their_files(tmp_path):
    _write(tmp_path, {"src/one/__init__.py": '__version__ = "1.0"\n', "src/two/__init__.py": '__version__ = "2.0"\n'})
    status, message = _verdict(tmp_path, "version_consistency", 'files = ["src/*/__init__.py"]')
    assert status == FAILED and "src/one/__init__.py __version__ = '1.0'" in message and "src/two/__init__.py __version__ = '2.0'" in message, message
    status, message = _verdict(tmp_path, "version_consistency", 'files = ["src/three/__init__.py"]')
    assert status == FAILED and "src/three/__init__.py: file does not exist" in message, message


def test_the_folders_of_a_pattern_are_named_as_folders(tmp_path):
    _write(tmp_path, {"apps/one/a.py": 'SQL = "SELECT :a::int"\n', "apps/two/b.py": "X = 1\n"})
    status, message = _verdict(tmp_path, "sqlalchemy_text_binds", 'roots = ["apps/*"]')
    assert status == FAILED and "apps/one/a.py:1: :a::int" in message, message
    status, message = _verdict(tmp_path, "sqlalchemy_text_binds", 'roots = ["apps/two"]\nmin_files = 5')
    assert status == FAILED and "1 file(s) scanned under ['apps/two']" in message, message


def _only_text(parameter: inspect.Parameter) -> bool:
    annotation = str(parameter.annotation)
    return re.search(r"\bstr\b", annotation) is not None and "Path" not in annotation


def test_every_argument_that_takes_only_text_gets_the_text_of_the_table(tmp_path):
    arguments, changed = 0, []
    for spec in registry.GATES:
        if spec.kind != "gate":
            continue
        for entry in (getattr(importlib.import_module(spec.module), name) for name in spec.entries):
            for name in (p.name for p in inspect.signature(entry).parameters.values() if _only_text(p)):
                arguments += 1
                one, many = (resolve_kwargs(entry, {name: value}, tmp_path)[name] for value in ("a/b", ["a/b"]))
                if one != "a/b" or set(many) != {"a/b"}:
                    changed.append(f"{spec.name}.{entry.__name__}({name})")
    assert arguments > 300, "the search for such arguments lost its subject"
    assert changed == []
