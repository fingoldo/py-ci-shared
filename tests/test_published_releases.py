"""Which releases are published? Every tool gives one answer.

v1.23.27 has a tag and no release: its Release run failed. ``adoption_matrix`` told a consumer that it was a release behind that tag, which nobody can
use, and ``release_guard`` took a draft, or a local tag of a repository without releases, for the newest release (46-U6, 47-U1, 51-U4, 51-U6).
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from typing import Any, Callable

import pytest

from _git_repo_helper import make_repo
from py_ci_shared._core.git import git_env
from py_ci_shared.adoption_matrix import RefResolver, main, render_markdown, scan_repo

GUARD_PATH = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "release_guard.py"
URL = "git+https://github.com/fingoldo/py-ci-shared"


def _load_guard() -> Any:
    spec = importlib.util.spec_from_file_location("release_guard_published", GUARD_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load_guard()


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, env=git_env(), capture_output=True, text=True, check=True, timeout=60)
    return done.stdout.strip()


def _release(repo: Path, tag: str) -> None:
    _git(repo, "commit", "-q", "--allow-empty", "-m", tag)
    _git(repo, "tag", "-a", tag, "-m", tag)


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """The tags v1.0.0, v1.0.1 and v1.0.2; the Release run of the last one failed, so ``v1`` names v1.0.1."""
    repo = make_repo(tmp_path / "library", {"a.txt": "a\n"}, tags=["v1.0.0"])
    _release(repo, "v1.0.1")
    _git(repo, "tag", "v1")
    _release(repo, "v1.0.2")
    return repo


def _consumer(tmp_path: Path, ref: str) -> Path:
    return make_repo(tmp_path / f"on-{ref}", {"requirements.txt": f"py-ci-shared @ {URL}@{ref}\n"})


def _github(*releases: "dict[str, Any]") -> "Callable[[str], Callable[[str], Any]]":
    return lambda token: lambda path: list(releases)


ONE, TWO, DRAFT = {"tag_name": "v1.0.0"}, {"tag_name": "v1.0.1"}, {"tag_name": "v1.0.2", "draft": True}
WORLDS = {"not listed": (TWO, ONE), "a draft": (DRAFT, TWO, ONE), "a pre-release": ({"tag_name": "v1.0.2", "prerelease": True}, TWO, ONE)}


@pytest.mark.parametrize("releases", WORLDS.values(), ids=WORLDS)
def test_every_tool_names_the_same_newest_release(library: Path, releases: "tuple[dict[str, Any], ...]", monkeypatch, capsys):
    monkeypatch.setattr(guard, "_github", _github(*releases))
    tags = guard._git_tags(library)
    assert guard._published_release("o/n", "", tags) == "v1.0.1"
    assert guard.main(["rollback", "v1.0.2", "--repo", "o/n", "--repo-dir", str(library)]) == 1
    assert guard.main(["rollback", "v1.0.1", "--repo", "o/n", "--repo-dir", str(library)]) == 0
    capsys.readouterr()
    assert guard.main(["published", "--repo", "o/n"]) == 0
    listed = capsys.readouterr().out.split()
    assert listed == ["v1.0.0", "v1.0.1"] == RefResolver(library).releases() == RefResolver(library, listed).releases()


def test_a_repository_without_releases_has_no_newest_one(library: Path, monkeypatch, capsys):
    """The newest local tag is the one that failed, and with ``v0.0.0`` in its place ``prepare --write`` would rewrite the ``since`` of every module."""
    monkeypatch.setattr(guard, "_github", _github())
    assert guard._published_release("o/n", "", guard._git_tags(library)) is None
    assert guard._published_release("o/n", "", []) == "v0.0.0", "nothing was ever tagged, so this is the first release"
    assert guard.main(["prepare", "1.0.3", "--repo-dir", str(library), "--repo", "o/n"]) == 2
    said = capsys.readouterr().out
    assert "lists no vX.Y.Z release although release tags exist" in said and "--published X.Y.Z" in said


def test_an_unreadable_listing_is_an_error_beside_the_list(monkeypatch, capsys):
    def refuse(path: str) -> Any:
        raise guard.urllib.error.URLError("no route")

    monkeypatch.setattr(guard, "_github", lambda token: refuse)
    monkeypatch.setattr(guard.time, "sleep", lambda seconds: None)
    assert guard.main(["published", "--repo", "o/n"]) == 1
    said = capsys.readouterr()
    assert said.out == "" and "::error::cannot read the GitHub releases of o/n" in said.err


@pytest.mark.parametrize("listed", [None, ["v1.0.0", "v1.0.1"]])
def test_a_consumer_is_behind_published_releases_only(library: Path, tmp_path: Path, listed):
    resolver = RefResolver(library, listed)
    old = scan_repo(_consumer(tmp_path, "v1.0.0"), local_copies=False, resolver=resolver)
    assert old.behind == {"v1.0.0": (1, "v1.0.1")} and old.unpublished == {}
    dead = scan_repo(_consumer(tmp_path, "v1.0.2"), local_copies=False, resolver=resolver)
    assert dead.behind == {"v1.0.2": (0, "v1.0.1")} and not dead.failing
    (note,) = dead.findings()
    assert note.rule == "unpublished-pin" and "pinned to v1.0.2: v1.0.2 has no release" in note.message
    assert "unpublished-pin" in render_markdown([dead])


def test_the_list_still_leaves_a_dead_tag_out_when_the_next_release_contains_it(library: Path):
    _release(library, "v1.0.3")
    _git(library, "tag", "-f", "v1")
    assert RefResolver(library, ["v1.0.0", "v1.0.1", "v1.0.3"]).releases() == ["v1.0.0", "v1.0.1", "v1.0.3"]
    assert RefResolver(library).releases() == ["v1.0.0", "v1.0.1", "v1.0.2", "v1.0.3"], "v1 contains v1.0.2 now, and nothing in git says that it failed"


def test_without_a_major_tag_every_release_tag_counts(library: Path):
    _git(library, "tag", "-d", "v1")
    assert RefResolver(library).releases() == ["v1.0.0", "v1.0.1", "v1.0.2"] and RefResolver(library).unpublished() == []


def test_the_command_names_the_tags_that_it_does_not_count(library: Path, tmp_path: Path, capsys):
    consumer = str(_consumer(tmp_path, "v1.0.1"))
    command = [consumer, "--no-local-copies", "--resolve-in", str(library)]
    assert main(command) == 0
    assert "not counted as releases: v1.0.2 (no major tag contains them" in capsys.readouterr().err
    listing = tmp_path / "published.txt"
    listing.write_bytes(b"v1.0.0\nv1.0.1\n")
    assert main([*command, "--published", str(listing)]) == 0
    assert "not counted as releases: v1.0.2 (--published does not list them)" in capsys.readouterr().err
    listing.write_bytes(b"v9.9.9\n")
    assert main([*command, "--published", str(listing)]) == 1
    assert "--published lists none of them" in capsys.readouterr().err


def test_the_nightly_run_counts_against_the_published_list():
    """Without the list the count goes by ``v1``, which contains a dead tag as soon as the next release is out."""
    text = (GUARD_PATH.parents[1] / "workflows" / "consumer-pins.yml").read_text(encoding="utf-8")
    listing = text.index('release_guard.py published --repo "$GITHUB_REPOSITORY" > "$RUNNER_TEMP/published.txt"')
    assert listing < text.index('--published "$RUNNER_TEMP/published.txt"')
