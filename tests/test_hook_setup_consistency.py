"""Tests for py_ci_shared.hook_setup_consistency."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError
from py_ci_shared.hook_setup_consistency import assert_hook_setup_consistency, find_hook_setup_consistency

_HOOK = "repos:\n  - repo: local\n    hooks:\n      - id: {id}\n        name: n\n        language: system\n        entry: {entry}\n"


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return tmp_path


def _rules(root: Path, **kwargs) -> list[str]:
    return [f.rule for f in find_hook_setup_consistency(root, **kwargs)]


def _config(entry: str, extra: str = "", hook_id: str = "h") -> str:
    return _HOOK.format(id=hook_id, entry=entry) + extra


def test_a_stage_that_plain_install_skips_is_reported_until_it_is_installed_or_documented(tmp_path):
    config = _config("echo", "        stages: [pre-push]\n")
    assert _rules(_repo(tmp_path / "a", {".pre-commit-config.yaml": config})) == ["hook-stage-not-installed"]
    listed = "default_install_hook_types: [pre-commit, pre-push]\n" + config
    assert _rules(_repo(tmp_path / "b", {".pre-commit-config.yaml": listed})) == []
    documented = {".pre-commit-config.yaml": config, "CONTRIBUTING.md": "pre-commit install --hook-type pre-push\n"}
    assert _rules(_repo(tmp_path / "c", documented)) == []


@pytest.mark.parametrize(
    "command, found",
    [
        ("uvx zizmor .", True),
        ("pipx run build", True),
        ("uvx zizmor==1.2.0 .", False),
        ("uvx ruff@0.16.0 check", False),
        ("uvx --from black==1.0 black .", False),
    ],
)
def test_a_tool_run_needs_a_version(tmp_path, command, found):
    root = _repo(tmp_path, {".github/workflows/ci.yml": f"jobs:\n  a:\n    steps:\n      - run: {command}\n"})
    assert (_rules(root) == ["unpinned-tool-run"]) is found


def test_a_hook_module_has_to_come_from_somewhere(tmp_path):
    config = _config("python -m interrogate src")
    assert _rules(_repo(tmp_path / "a", {".pre-commit-config.yaml": config})) == ["undeclared-hook-module"]
    declared = {
        ".pre-commit-config.yaml": config,
        "pyproject.toml": '[project]\nname = "p"\nversion = "1"\n[project.optional-dependencies]\ndev = ["interrogate>=1"]\n',
    }
    assert _rules(_repo(tmp_path / "b", declared)) == []
    documented = {".pre-commit-config.yaml": config, "README.md": "pip install pre-commit interrogate\n"}
    assert _rules(_repo(tmp_path / "c", documented)) == []
    assert _rules(_repo(tmp_path / "d", {".pre-commit-config.yaml": _config("python -m json.tool x")})) == []


def test_a_file_that_the_manifest_patterns_miss_is_reported(tmp_path):
    files = {"MANIFEST.in": "recursive-include tests *.py\nglobal-exclude *.pyc\n", "tests/a.py": "x", "tests/data/b.jsonl": "{}", "tests/c.pyc": ""}
    found = find_hook_setup_consistency(_repo(tmp_path, files))
    assert [(f.rule, f.path) for f in found] == [("manifest-misses-file", "tests/data/b.jsonl")]


def test_allow_removes_a_finding_and_a_stale_entry_is_reported(tmp_path):
    root = _repo(tmp_path, {".pre-commit-config.yaml": _config("uvx zizmor .")})
    assert _rules(root, allow={"newest zizmor": "tried on purpose"}) == []
    assert _rules(root, allow={"newest zizmor": "r", "gone": "r"}) == ["stale-allow"]
    with pytest.raises(AssertionError, match="newest zizmor"):
        assert_hook_setup_consistency(root)


def test_nothing_to_read_fails(tmp_path):
    with pytest.raises(EmptyScanError):
        find_hook_setup_consistency(tmp_path)
