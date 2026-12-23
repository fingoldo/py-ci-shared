"""The consumer list and its checkout policy: private repos without a token are skipped loudly, failed clones fail."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional

import pytest

from _git_repo_helper import make_repo
from py_ci_shared import _consumers, adoption_matrix, consumer_import_census
from py_ci_shared._consumers import Consumer, checkout, checkout_age, load_consumers, write_repos_file
from py_ci_shared._core import CoreError
from py_ci_shared._core import git as core_git
from py_ci_shared.adoption_matrix import load_repo_list
from py_ci_shared._core.git import git_env

REPO = Path(__file__).resolve().parents[1]
CONFIG = REPO / "configs" / "consumers.toml"


def _config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "consumers.toml"
    path.write_bytes(text.encode("utf-8"))
    return path


def test_the_checked_in_list_names_every_consumer_with_owner_repo_and_branch():
    consumers = {c.name: c for c in load_consumers(CONFIG)}
    # Private repositories are not listed (their runs and sources need CONSUMER_READ_TOKEN, so the scheduled checks would be red for reasons this repo cannot fix).
    assert set(consumers) == {"pyutilz", "llm_bench", "claude-usage-notifier"}
    assert not any(c.private for c in consumers.values()), "a private consumer needs CONSUMER_READ_TOKEN in the scheduled workflows before it is listed"
    assert all(c.repo.startswith("fingoldo/") for c in consumers.values())
    assert consumers["llm_bench"].branch == "main"
    corpus = sorted(n for n, c in consumers.items() if c.corpus)
    # The nightly corpus is a decided set (every scanning gate runs over each member): growing it is a deliberate edit of this line.
    assert corpus == ["llm_bench", "pyutilz"], corpus


@pytest.mark.parametrize(
    "text, message",
    [
        ('[[consumer]]\nname = "a"\nrepo = "o/a"\n', "lacks ['branch']"),
        ('[[consumer]]\nname = "a"\nrepo = "a"\nbranch = "m"\n', "owner/name"),
        ('[[consumer]]\nname = "a"\nrepo = "o/a"\nbranch = "m"\n[[consumer]]\nname = "a"\nrepo = "o/b"\nbranch = "m"\n', "duplicate"),
    ],
)
def test_a_malformed_list_raises(tmp_path, text, message):
    with pytest.raises(CoreError, match=message.replace("[", r"\[").replace("]", r"\]")):
        load_consumers(_config(tmp_path, text))


def test_private_defaults_to_true_so_a_forgotten_flag_never_leaks_a_token_free_clone_attempt(tmp_path):
    (c,) = load_consumers(_config(tmp_path, '[[consumer]]\nname = "a"\nrepo = "o/a"\nbranch = "m"\n'))
    assert c.private and not c.corpus and c.url == "https://github.com/o/a.git"


def _fake(fail: set[str]):
    calls: list[tuple[str, Optional[str]]] = []

    def clone(consumer: Consumer, dest: Path, token: Optional[str]) -> Optional[str]:
        calls.append((consumer.name, token))
        if consumer.name in fail:
            return "fatal: repository not found"
        dest.mkdir(parents=True)
        return None

    return clone, calls


PUB = Consumer("pub", "o/pub", "main", private=False)
PRIV = Consumer("priv", "o/priv", "master", private=True)


def test_without_a_token_private_repos_are_skipped_and_public_ones_cloned(tmp_path):
    clone, calls = _fake(set())
    result = checkout([PUB, PRIV], tmp_path / "d", token=None, clone=clone)
    assert [c.name for c, _ in result.cloned] == ["pub"] and result.skipped == [PRIV] and not result.failed
    assert calls == [("pub", None)]


def test_with_a_token_every_repo_is_cloned_and_a_failure_is_reported(tmp_path):
    clone, calls = _fake({"priv"})
    result = checkout([PUB, PRIV], tmp_path / "d", token="t0k", clone=clone)
    assert [c.name for c, _ in result.cloned] == ["pub"] and not result.skipped
    assert result.failed == [(PRIV, "fatal: repository not found")]
    assert calls == [("pub", "t0k"), ("priv", "t0k")]


def test_the_written_repos_file_is_what_adoption_matrix_reads(tmp_path):
    root = tmp_path / "d" / "pub"
    root.mkdir(parents=True)
    listing = tmp_path / "repos.toml"
    write_repos_file(listing, [(PUB, root)])
    assert load_repo_list(listing) == [("pub", root.resolve())]


def test_a_skipped_private_consumer_is_named_in_the_report_and_still_not_a_repo(tmp_path):
    """47-F9: a consumer skipped for want of a token was in no file the report reads; it is now listed as not checked."""
    root = tmp_path / "d" / "pub"
    root.mkdir(parents=True)
    listing = tmp_path / "repos.toml"
    write_repos_file(listing, [(PUB, root)], skipped=[PRIV])
    assert load_repo_list(listing) == [("pub", root.resolve())]
    table = _consumers.not_checked_markdown(listing)
    assert "## Not checked" in table and "| priv | o/priv |" in table
    assert "| pub |" not in table


def test_no_skipped_consumer_means_no_not_checked_section(tmp_path):
    root = tmp_path / "d" / "pub"
    root.mkdir(parents=True)
    listing = tmp_path / "repos.toml"
    write_repos_file(listing, [(PUB, root)])
    assert _consumers.not_checked_markdown(listing) == ""


def test_main_warns_on_a_skip_and_fails_on_a_failed_clone(tmp_path, monkeypatch, capsys):
    config = _config(
        tmp_path,
        '[[consumer]]\nname = "pub"\nrepo = "o/pub"\nbranch = "m"\nprivate = false\ncorpus = true\n'
        '[[consumer]]\nname = "priv"\nrepo = "o/priv"\nbranch = "m"\n',
    )
    monkeypatch.delenv(_consumers.TOKEN_ENV, raising=False)
    clone, _ = _fake(set())
    monkeypatch.setattr(_consumers, "_git_clone", clone)
    args = ["checkout", str(config), "--dest", str(tmp_path / "d"), "--repos-file", str(tmp_path / "repos.toml")]
    assert _consumers.main(args) == 0
    out = capsys.readouterr().out
    assert "::warning title=consumer skipped::o/priv is private" in out and "cloned 1, skipped 1" in out
    clone, _ = _fake({"pub"})
    monkeypatch.setattr(_consumers, "_git_clone", clone)
    args = ["checkout", str(config), "--dest", str(tmp_path / "e"), "--repos-file", str(tmp_path / "r2.toml"), "--corpus-only"]
    assert _consumers.main(args) == 1
    assert "::error title=consumer checkout failed::o/pub@m: fatal: repository not found" in capsys.readouterr().out


def test_main_fails_when_nothing_was_cloned(tmp_path, monkeypatch, capsys):
    config = _config(tmp_path, '[[consumer]]\nname = "priv"\nrepo = "o/priv"\nbranch = "m"\n')
    monkeypatch.delenv(_consumers.TOKEN_ENV, raising=False)
    assert _consumers.main(["checkout", str(config), "--dest", str(tmp_path / "d"), "--repos-file", str(tmp_path / "r.toml")]) == 1
    capsys.readouterr()


class _LocalConsumer(Consumer):
    @property
    def url(self) -> str:  # a local repo instead of github.com
        return self.repo


def test_git_clone_is_shallow_on_the_branch_and_keeps_the_token_out_of_argv(tmp_path, monkeypatch):
    src = tmp_path / "src"
    git = ["git", "-C", str(src), "-c", "user.email=t@e", "-c", "user.name=t"]
    src.mkdir()
    subprocess.run([*git, "init", "-q", "-b", "staging"], check=True, capture_output=True)
    for msg in ("one", "two"):
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", msg], check=True, capture_output=True)
    seen: list[list[str]] = []
    real_run = subprocess.run

    def spy(cmd, *a, **k):
        seen.append(list(cmd))
        return real_run(cmd, *a, **k)

    monkeypatch.setattr(core_git.subprocess, "run", spy)
    consumer = _LocalConsumer("x", "file://" + src.as_posix(), "staging", private=True)
    assert _consumers._git_clone(consumer, tmp_path / "dst", "s3cret") is None
    assert "s3cret" not in " ".join(seen[0])
    monkeypatch.setattr(core_git.subprocess, "run", real_run)
    log = subprocess.run(["git", "-C", str(tmp_path / "dst"), "log", "--oneline"], check=True, capture_output=True, text=True, env=git_env()).stdout
    assert log.strip().endswith("two") and len(log.strip().splitlines()) == 1
    missing = _LocalConsumer("y", "file://" + src.as_posix(), "nope", private=False)
    assert "nope" in (_consumers._git_clone(missing, tmp_path / "dst2", None) or "")


def test_a_tool_that_reads_a_sibling_clone_says_how_old_it_is(tmp_path, capsys):
    """58-U20: one report of a round found no fix commits in mlframe, whose clone was 6,518 commits behind, and another built a finding on an old clone."""

    def git(repo: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, env=git_env(), check=True, capture_output=True, text=True).stdout.strip()

    upstream = make_repo(tmp_path / "upstream", {"a.py": "import lib\n"}, init_args=["-b", "main"])
    subprocess.run(["git", "clone", "-q", str(upstream), str(tmp_path / "clone")], check=True, capture_output=True, env=git_env())
    clone = tmp_path / "clone"
    head = git(clone, "log", "-1", "--format=%h of %cs")
    assert checkout_age(clone) == head
    for number in range(2):
        git(upstream, "commit", "-q", "--allow-empty", "-m", str(number))
        git(clone, "fetch", "-q")
        behind = f"{head}, {number + 1} commit{'s' if number else ''} behind origin/main of {git(upstream, 'log', '-1', '--format=%cs')}"
        assert checkout_age(clone) == behind
    assert checkout_age(tmp_path / "clone" / "missing") == ""
    adoption_matrix.main([str(clone), "--advisory", "--no-local-copies"])
    assert f"- clone: {behind}\n" in capsys.readouterr().out
    library = make_repo(tmp_path / "library", {"lib/__init__.py": ""})
    consumer_import_census.main(["--library", str(library), "--package", "lib", "--consumer", str(clone)])
    assert f"  clone: read at {behind}\n" in capsys.readouterr().out


def test_consumer_pins_tolerates_two_releases_behind_and_resolves_against_full_history():
    """--allow-behind is only applied with --resolve-in, and the count needs this checkout's tags (fetch-depth: 0)."""
    import yaml

    wf = yaml.safe_load((REPO / ".github" / "workflows" / "consumer-pins.yml").read_text(encoding="utf-8"))
    (job,) = wf["jobs"].values()
    checkout = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    run = next(str(s["run"]) for s in job["steps"] if "py_ci_shared.adoption_matrix" in str(s.get("run", "")))
    assert "--allow-behind 2" in run and "--resolve-in ." in run
