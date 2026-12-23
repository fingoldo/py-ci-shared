"""``release_guard.py prepare``: one command brings every place that names the release to one version, before the tag is pushed.

v1.22.0 and v1.22.2 were both tagged with the README still naming the previous release, and the Release run's ``verify`` job failed on
``test_the_readme_install_tag_is_the_newest_release_or_this_one``: the tag cannot be moved, so each cost a version number. These tests run the edit
over a COPY of this repository's own files, so they notice when a file changes shape and the edit no longer knows it."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from _git_repo_helper import make_repo

REPO = Path(__file__).resolve().parents[1]
GUARD_PATH = REPO / ".github" / "scripts" / "release_guard.py"


def _load_guard() -> Any:
    spec = importlib.util.spec_from_file_location("release_guard_prep", GUARD_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("release_guard_prep", module)
    spec.loader.exec_module(module)
    return module


guard = _load_guard()


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, timeout=60)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A git repository holding a copy of the files the edit touches, laid out like the repository, pushed to a bare ``origin``
    (``prepare`` reads origin's tags, so a plain directory would be refused)."""
    files = {name: (REPO / name).read_bytes().decode("utf-8") for name in guard.PREP_FILES}
    work = tmp_path / "work"
    make_repo(work, files)
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "-q", "origin", "HEAD:refs/heads/master")
    return work


def _text(root: Path, name: str) -> str:
    return (root / name).read_text(encoding="utf-8")


def test_a_release_ahead_of_the_published_one_changes_every_file_that_names_it(tree: Path):
    changed = guard.run_prep(tree, "99.0.0", "v1.0.0", write=False)
    assert set(changed) == set(guard.PREP_FILES)


def test_the_written_tree_names_the_new_version_in_every_place_the_release_test_looks(tree: Path):
    guard.run_prep(tree, "99.0.0", "v1.0.0", write=True)
    assert re.search(r'^version = "99\.0\.0"', _text(tree, "pyproject.toml"), re.M)
    assert re.search(r'^__version__ = "99\.0\.0"', _text(tree, "src/py_ci_shared/__init__.py"), re.M)
    assert set(re.findall(r"py-ci-shared\.git@(v[\d.]+)", _text(tree, "README.md"))) == {"v99.0.0"}
    assert guard.WORKFLOW_FILES, "no workflow among the prepared files"
    for name in guard.WORKFLOW_FILES:
        assert 'default: "v99.0.0"' in _text(tree, name), name


def test_a_second_run_finds_nothing_left_to_change(tree: Path):
    guard.run_prep(tree, "99.0.0", "v1.0.0", write=True)
    assert guard.run_prep(tree, "99.0.0", "v1.0.0", write=False) == []


def test_only_modules_newer_than_the_published_release_get_the_new_since(tree: Path):
    before = re.findall(r'^since = "([\d.]+)"', _text(tree, "src/py_ci_shared/registry.toml"), re.M)
    guard.run_prep(tree, "99.0.0", "v1.21.1", write=True)
    after = re.findall(r'^since = "([\d.]+)"', _text(tree, "src/py_ci_shared/registry.toml"), re.M)
    assert len(before) == len(after) > 50
    for was, now in zip(before, after):
        shipped = tuple(int(p) for p in was.split(".")) <= (1, 21, 1)
        assert now == (was if shipped else "99.0.0"), (was, now)
    assert "99.0.0" in after and "1.21.1" in after


def test_the_readme_catalogue_moves_with_the_registry(tree: Path):
    """The catalogue is the rendered registry (`test_the_readme_catalogue_is_the_rendered_registry`), so its version column follows `since`."""
    guard.run_prep(tree, "99.0.0", "v1.21.1", write=True)
    moved = _text(tree, "src/py_ci_shared/registry.toml").count('since = "99.0.0"')
    rows = len(re.findall(r"^\| \[`[^`]+`\]\([^)]*\) \| [a-z]+ \| 99\.0\.0 \|", _text(tree, "README.md"), re.M))
    assert moved > 0 and rows == moved


def test_since_is_compared_numerically_not_as_text(tree: Path):
    """1.9.0 is older than 1.10.0; a text comparison would call it newer and rewrite a module that shipped long ago."""
    registry = tree / "src" / "py_ci_shared" / "registry.toml"
    registry.write_text(
        registry.read_text(encoding="utf-8") + '\n[[gate]]\nname = "x"\nkind = "gate"\nentries = ["x"]\nsince = "1.9.0"\nsummary = "x"\n', encoding="utf-8"
    )
    guard.run_prep(tree, "99.0.0", "v1.10.0", write=True)
    assert _text(tree, "src/py_ci_shared/registry.toml").rstrip().endswith('since = "1.9.0"\nsummary = "x"')


def test_crlf_files_stay_crlf(tree: Path):
    target = tree / "README.md"
    target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    guard.run_prep(tree, "99.0.0", "v1.0.0", write=True)
    data = target.read_bytes()
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


@pytest.mark.parametrize("version, published", [("1.22.1", "v1.22.1"), ("1.22.0", "v1.22.1"), ("1.9.0", "v1.10.0")])
def test_a_version_not_ahead_of_the_published_release_is_refused(tree: Path, version: str, published: str):
    with pytest.raises(ValueError, match="not ahead"):
        guard.run_prep(tree, version, published, write=False)


@pytest.mark.parametrize("version, published", [("1.2", "v1.0.0"), ("1.2.3", "v1.0"), ("x", "v1.0.0")])
def test_a_malformed_version_or_tag_is_refused(tree: Path, version: str, published: str):
    with pytest.raises(ValueError, match=r"X.Y.Z"):
        guard.run_prep(tree, version, published, write=False)


def test_a_file_that_changed_shape_is_named_instead_of_skipped(tree: Path):
    workflow = tree / ".github" / "workflows" / "ruff-blocking.yml"
    workflow.write_text(workflow.read_text(encoding="utf-8").replace("py-ci-shared-ref", "ref"), encoding="utf-8")
    with pytest.raises(ValueError, match=r"ruff-blocking.yml"):
        guard.run_prep(tree, "99.0.0", "v1.0.0", write=False)
    (tree / "README.md").write_text("no install line here\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"README.md"):
        guard.run_prep(tree, "99.0.0", "v1.0.0", write=False)


def test_check_exits_nonzero_while_files_differ_and_zero_when_ready(tree: Path, capsys: pytest.CaptureFixture[str]):
    args = ["prepare", "99.0.0", "--repo-dir", str(tree), "--published", "v1.0.0"]
    assert guard.main([*args, "--check"]) == 1
    assert "would change" in capsys.readouterr().out
    assert guard.main([*args, "--write"]) == 0
    assert guard.main([*args, "--check"]) == 0
    assert "ready to tag" in capsys.readouterr().out


def test_a_version_the_edit_refuses_is_a_usage_error_not_a_traceback(tree: Path, capsys: pytest.CaptureFixture[str]):
    assert guard.main(["prepare", "1.0.0", "--repo-dir", str(tree), "--published", "v1.5.0"]) == 2
    assert "::error::" in capsys.readouterr().out


def test_the_real_tree_is_reported_not_ready_for_a_future_release_and_no_file_is_touched(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """A dry run on the repository itself: it lists files, writes none."""
    monkeypatch.setenv("CI", "true")  # the hooks of the real clone have a test of their own
    before = {name: (REPO / name).read_bytes() for name in guard.PREP_FILES}
    assert guard.main(["prepare", "99.0.0", "--repo-dir", str(REPO), "--published", "v1.0.0", "--check"]) == 1
    capsys.readouterr()
    assert {name: (REPO / name).read_bytes() for name in guard.PREP_FILES} == before


def test_prepare_refuses_a_version_whose_tag_already_exists_on_origin(tree: Path, capsys: pytest.CaptureFixture[str]):
    """Two sessions preparing the same next version: the second must not write files for a tag the first one pushed (46-T3)."""
    _git(tree, "tag", "v99.0.0")
    _git(tree, "push", "-q", "origin", "v99.0.0")
    before = {name: _text(tree, name) for name in guard.PREP_FILES}
    assert guard.main(["prepare", "99.0.0", "--repo-dir", str(tree), "--published", "v1.0.0", "--write"]) == 2
    assert "already exists on origin" in capsys.readouterr().out
    assert {name: _text(tree, name) for name in guard.PREP_FILES} == before


def test_tag_waits_until_ci_has_passed_on_the_prepared_commit(tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """v1.23.27 was tagged four seconds after its commit was pushed, and self-ci turned red ten minutes later: a spent version (46-U2)."""
    asked = []
    verdicts = [("red", "self-ci failed"), ("green", "self-ci passed")]

    def ci(api: Any, repo: str, sha: str, **kwargs: Any) -> "tuple[str, str]":
        asked.append((sha, kwargs["workflow"], kwargs["wait"]))
        return verdicts[len(asked) - 1]

    def tags() -> str:
        return subprocess.run(["git", "ls-remote", "--tags", "origin"], cwd=tree, capture_output=True, text=True, check=True, timeout=60).stdout

    monkeypatch.setattr(guard, "wait_for_ci", ci)
    monkeypatch.setattr(guard, "_warn_failed_legs", lambda api, args: None)
    command = ["tag", "99.0.0", "--repo-dir", str(tree), "--published", "v1.0.0", "--push"]
    assert guard.main(command) == 1 and "would change" in capsys.readouterr().out, "the commit is not prepared"
    guard.run_prep(tree, "99.0.0", "v1.0.0", write=True)
    assert guard.main(command) == 2 and "changes that are not in it: commit them first" in capsys.readouterr().out
    assert asked == []
    _git(tree, "commit", "-q", "-a", "-m", "Prepare 99.0.0")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tree, capture_output=True, text=True, check=True, timeout=60).stdout.strip()
    assert guard.main(command) == 1
    said = capsys.readouterr().out
    assert "::error::self-ci failed" in said and "v99.0.0 was not made" in said and "v99.0.0" not in tags()
    assert guard.main(command) == 0 and "v99.0.0 is pushed" in capsys.readouterr().out
    assert asked == [(head, "self-ci.yml", 5400.0)] * 2
    assert f"{head}\trefs/tags/v99.0.0^{{}}" in tags(), "an annotated tag on the commit that CI passed"


def test_tag_without_push_prints_the_command_that_publishes(tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr(guard, "wait_for_ci", lambda *args, **kwargs: ("green", "self-ci passed"))
    monkeypatch.setattr(guard, "_warn_failed_legs", lambda api, args: None)
    guard.run_prep(tree, "99.0.0", "v1.0.0", write=True)
    _git(tree, "commit", "-q", "-a", "-m", "Prepare 99.0.0")
    command = ["tag", "99.0.0", "--repo-dir", str(tree), "--published", "v1.0.0"]
    assert guard.main(command) == 0
    assert "v99.0.0 is made; publish it with: git push origin refs/tags/v99.0.0" in capsys.readouterr().out
    assert guard.main(command) == 1 and "git tag -a failed" in capsys.readouterr().out, "a tag is never moved"


def test_a_clone_without_its_git_hooks_is_named_except_on_ci(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """1.23.27 was tagged from a clone without hooks: no local check had run, and the Release run was the first to find two errors."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("PYTHONPATH", str(REPO / "src"))
    clone = make_repo(tmp_path / "clone", {"a.txt": "a\n"})
    assert guard._hooks_warning(clone) is None, "no .pre-commit-config.yaml, so there is no hook to install"
    (clone / ".pre-commit-config.yaml").write_text("default_install_hook_types: [pre-commit, pre-push]\nrepos: []\n", encoding="utf-8")
    assert "pre_commit install --hook-type pre-commit --hook-type pre-push" in str(guard._hooks_warning(clone))
    monkeypatch.setenv("CI", "true")
    assert guard._hooks_warning(clone) is None


_HOOK = """\
repos:
  - repo: local
    hooks:
      - id: ruff-blocking
        name: no tabs
        entry: python -c "import sys; bad = [n for n in sys.argv[1:] if chr(9) in open(n).read()]; print(bad); sys.exit(bool(bad))"
        language: system
        types: [python]
"""


def test_prepare_refuses_a_tree_that_the_fast_blocking_hook_rejects(tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """The hook of 1.23.27 was red on the tagged commit, `prepare` did not ask it, and a pushed tag is spent (58-U3)."""
    pytest.importorskip("pre_commit")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("PRE_COMMIT_HOME", str(tmp_path / "pre-commit"))
    monkeypatch.setattr(guard, "_hooks_warning", lambda repo_dir: None)
    (tree / ".pre-commit-config.yaml").write_text(_HOOK, encoding="utf-8")
    (tree / "tabs.py").write_text("if True:\n\tx = 1\n", encoding="utf-8")
    _git(tree, "add", "-A")
    before = {name: _text(tree, name) for name in guard.PREP_FILES}
    command = ["prepare", "99.0.0", "--repo-dir", str(tree), "--published", "v1.0.0", "--write"]
    assert guard.main(command) == 1
    said = capsys.readouterr().out
    assert "::error::`python -m pre_commit run ruff-blocking --all-files` fails on the tree to be released" in said and "tabs.py" in said
    assert {name: _text(tree, name) for name in guard.PREP_FILES} == before
    (tree / "tabs.py").write_text("if True:\n    x = 1\n", encoding="utf-8")
    assert guard.main(command) == 0
    assert {name: _text(tree, name) for name in guard.PREP_FILES} != before


def test_a_blocking_hook_that_cannot_run_is_no_clean_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("CI", raising=False)
    assert guard._tree_problem(tmp_path) is None, "no .pre-commit-config.yaml, so there is nothing to run"
    (tmp_path / ".pre-commit-config.yaml").write_text("repos: []\n", encoding="utf-8")

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise OSError("no such program")

    monkeypatch.setattr(guard.subprocess, "run", refuse)
    assert "could not run (OSError)" in str(guard._tree_problem(tmp_path))
    monkeypatch.setenv("CI", "true")
    assert guard._tree_problem(tmp_path) is None


def test_the_hook_that_prepare_runs_is_configured_in_this_repository():
    assert f"- id: {guard._TREE_HOOK}\n" in (REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8")


def test_prepare_prints_the_hooks_warning_and_keeps_its_exit_code(tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr(guard, "_hooks_warning", lambda repo_dir: f"no hooks in {repo_dir.name}")
    assert guard.main(["prepare", "99.0.0", "--repo-dir", str(tree), "--published", "v1.0.0"]) == 0
    assert f"::warning::no hooks in {tree.name}" in capsys.readouterr().out
