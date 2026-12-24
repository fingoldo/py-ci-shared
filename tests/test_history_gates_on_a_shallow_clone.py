"""A gate that judges history must not pass where the history is cut off: ``actions/checkout`` makes a depth-1 clone unless told otherwise.

``append_only_log_shrink`` and ``stale_comment_age`` have their own cases; here are the others. Each repository below breaks the rule in a commit under the
tip, so the gate fails on the full repository and, on a depth-1 clone of it, must fail or say it cannot tell.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from py_ci_shared._core import CoreError
from py_ci_shared._core.git import git_env
from py_ci_shared.closed_audit_rounds import find_closed_round_edits
from py_ci_shared.commit_metadata import find_commit_metadata_problems
from py_ci_shared.git_dependency_pins import installed_pin_problem
from py_ci_shared.hook_attestation import find_hook_attestation
from py_ci_shared.version_tag_currency import find_version_tag_problems

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=git_env(), encoding="utf-8")
    return done.stdout.strip()


def _commit(root: Path, message: str, files: "dict[str, str]") -> str:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=A", "-c", "user.email=a@example.invalid", "commit", "-q", "--no-verify", "--allow-empty", "-m", message)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def history(tmp_path):
    """``(full repository, its depth-1 clone, the first commit)``. The second commit breaks every rule; the third changes nothing the rules read."""
    full = tmp_path / "full"
    full.mkdir()
    _git(full, "init", "-q")
    first = _commit(full, "first", {"audits/implemented/round.md": "finding one\nfinding two\n", "pubspec.yaml": "version: 1.0.0\n", "pkg_in_clone/__init__.py": "", ".pre-commit-config.yaml": "repos: []\n"})
    _git(full, "tag", "v1.0.0")
    _commit(full, "second\n\nReviewed-By: nobody", {"audits/implemented/round.md": "finding one\n"})
    _commit(full, "third", {"other.txt": "x\n"})
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", full.as_uri(), str(shallow)], check=True, capture_output=True, env=git_env())
    assert _git(shallow, "rev-parse", "--is-shallow-repository") == "true"
    return full, shallow, first


def test_closed_audit_rounds(history):
    full, shallow, first = history
    assert find_closed_round_edits(full, first)
    with pytest.raises(CoreError):
        find_closed_round_edits(shallow, first)


def test_commit_metadata(history):
    full, shallow, first = history
    assert find_commit_metadata_problems(full, f"{first}..HEAD", forbidden_trailers=["Reviewed-By"])
    with pytest.raises(CoreError):
        find_commit_metadata_problems(shallow, f"{first}..HEAD", forbidden_trailers=["Reviewed-By"])


def test_hook_attestation(history):
    full, shallow, first = history
    assert find_hook_attestation(full, f"{first}..HEAD")
    with pytest.raises(CoreError):
        find_hook_attestation(shallow, f"{first}..HEAD")


def test_version_tag_currency(history):
    full, shallow, _ = history
    assert find_version_tag_problems(full, "pubspec.yaml") == []
    problems = find_version_tag_problems(shallow, "pubspec.yaml")
    assert problems and "1.0.0" in problems[0]


def test_installed_pin(history, monkeypatch):
    _, shallow, first = history
    monkeypatch.syspath_prepend(str(shallow))
    monkeypatch.delitem(sys.modules, "pkg_in_clone", raising=False)
    problem, skip = installed_pin_problem("pkg_in_clone", first)
    assert skip is None and problem is not None and "without the pinned commit" in problem
