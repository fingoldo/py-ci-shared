"""The gates of one pass read the jobs of the CI workflows once, and each hears of what could not be read."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared import _ci_jobs
from py_ci_shared._ci_install_parts import Repo
from py_ci_shared._core import lockstep

_WORKFLOW = """on: push
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: pip install requests
      - run: pytest tests
"""


def _asked_by_two(root: Path, monkeypatch: pytest.MonkeyPatch, excludes: "tuple[tuple[str, ...], tuple[str, ...]]" = ((), ())) -> "tuple[list, int]":
    """What two gates of a pass are told, and how many times the workflows were read."""
    times: "list[object]" = []
    real = _ci_jobs._read_jobs
    monkeypatch.setattr(_ci_jobs, "_read_jobs", lambda repo, exclude: times.append(exclude) or real(repo, exclude))

    def gate(exclude: "tuple[str, ...]") -> object:
        repo = Repo(root)
        jobs, read = _ci_jobs.read_jobs(repo, exclude)
        return [(job.key, [start.command for start in job.starts]) for job in jobs], read, [problem.path for problem in repo.problems]

    outcomes = lockstep.run_in_step({"one": lambda: gate(excludes[0]), "two": lambda: gate(excludes[1])})
    return [outcome.result() for outcome in outcomes.values()], len(times)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / "ci.yml").write_text(_WORKFLOW, encoding="utf-8")
    (folder / "broken.yml").write_text("on: [push\n", encoding="utf-8")
    return tmp_path.resolve()


def test_the_jobs_are_read_once_for_all_gates_of_a_pass(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("greenlet")
    (one, two), times = _asked_by_two(root, monkeypatch)
    assert one == two and times == 1
    jobs, read, problems = one
    assert [key for key, _ in jobs] == ["ci.yml::test"] and read == 1
    assert problems == [".github/workflows/broken.yml"]


def test_a_gate_that_leaves_out_a_workflow_reads_for_itself(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("greenlet")
    (one, two), times = _asked_by_two(root, monkeypatch, ((), ("broken",)))
    assert one[2] == [".github/workflows/broken.yml"] and two[2] == [] and times == 2
