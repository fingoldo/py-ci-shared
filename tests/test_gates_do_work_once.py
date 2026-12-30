"""A gate does no work twice, and takes no path apart that it has already seen.

A gate that judged which packages a CI job lacks followed the same import graph once for each shard of a matrix: 124 walks over 7,000 files, 57 of them different,
11 seconds of every run. Its own tests had one job, so nothing showed. Here every gate judges a small repository and one that is three times as large, both with
jobs that start the same tests, and of what the larger one costs more, hardly anything may be a function of the package called again with what it was given before.
Calls are counted and not seconds: the verdict is the same on a busy machine.

The remedy is a memo beside the caller (a dictionary of the run, ``once_in_step`` for all gates of a pass, ``tree_memo`` for one tree), or asking once.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _gate_costs import in_a_pass, with_ordinary_files
from _gate_repeats import Repeats, with_jobs_that_start_the_same
from test_gate_teeth import CANARIES
from test_gates_stay_fast import _own_cache_and_no_small_corpus  # noqa: F401 -- a fixture

from py_ci_shared._core import relative_posix
from py_ci_shared._core.packed import FactLog, LateDict
from py_ci_shared._import_graph import ModuleIndex
from py_ci_shared._import_guards import ModuleImport

_FEW, _MORE = 4, 12  # how many of each kind of file are added
_MOST = 0.08  # of the work that the added files cause, what one function may do a second time
_LITTLE = 2_000  # calls
_MOST_PATHS = 40  # taken apart in a repeated run for each group of files that is added, which is about ten files
#: (gate, function) -> why it is no waste. An entry that is not needed any more is an error.
_NEEDED: "dict[tuple[str, str], str]" = {}


def _run(gate: str, repo: Path) -> Repeats:
    seen = Repeats()
    with seen.watching():
        in_a_pass(gate, repo)
    return seen


@pytest.mark.parametrize("gate", sorted(CANARIES))
def test_a_gate_does_nothing_twice(gate: str, tmp_path: Path) -> None:
    in_a_pass(gate, with_ordinary_files(gate, tmp_path / "first", 1))  # what a process works out once, whatever it judges
    runs: "dict[str, list[Repeats]]" = {"first": [], "repeated": []}
    for size in (_FEW, _MORE):
        repo = with_ordinary_files(gate, tmp_path / str(size), size)
        with_jobs_that_start_the_same(repo)
        for seen in runs.values():
            seen.append(_run(gate, repo))
    wasted = {name: f"{share:.0%} of the {when} run" for when, (few, more) in runs.items() for name, share in _growing(few, more).items()}
    unneeded = [name for (of, name) in _NEEDED if of == gate and name not in wasted]
    assert not unneeded, f"take these out of _NEEDED: {unneeded}"
    told = "\n".join(f"  {name}: {share}" for name, share in wasted.items() if (gate, name) not in _NEEDED)
    assert not told, f"{gate} calls these again with the same arguments:\n{told}\n  keep the answer where it is asked for (a dictionary of the run, once_in_step, tree_memo)"
    for when, (_, more) in runs.items():
        assert not more.read_again(), f"{gate} reads a FactLog twice in the {when} run, and each reading unpacks it: go through it once, at {more.read_again()}"
    few, more = runs["repeated"]
    paths = (more.paths - few.paths) / (_MORE - _FEW)
    assert paths <= _MOST_PATHS, f"{gate} makes {paths:.0f} new Path objects for each group of added files in a repeated run: keep the object, or work on the text"


def _growing(few: Repeats, more: Repeats) -> "dict[str, float]":
    """The functions whose repeated work grows with the repository, with their share of all that grows."""
    before, work = few.by_function(), max(more.total - few.total, _LITTLE)  # of some gates the added files are no business
    shares = {name: (cost - before.get(name, 0)) / work for name, cost in more.by_function().items()}
    return {name: share for name, share in sorted(shares.items(), key=lambda item: -item[1]) if share > _MOST}


def test_the_watch_counts_a_repeated_call_and_no_other() -> None:
    seen = Repeats()
    with seen.watching():
        for name in ("a.py", "b.py", "a.py", "a.py"):
            relative_posix(f"/repo/{name}", "/repo")
    assert {code.co_name: times for code, times in seen.times.items()}["relative_posix"] == 2
    assert all(cost >= 0 for cost in seen.by_function().values())


def test_the_watch_sees_another_object_work_out_the_same(tmp_path: Path) -> None:
    """Each start folder of a CI job had an index of its own, and each index looked up the imports of the same 10,000 files."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_bytes(b"")
    imported = ModuleImport(1, "pkg")

    def work(*indexes: ModuleIndex) -> int:
        seen = Repeats()
        with seen.watching():
            assert all(index.find(tmp_path / "a.py", imported) for index in indexes)
        return {code.co_name: times for code, times in seen.times.items()}.get("find", 0)

    assert work(ModuleIndex([tmp_path]), ModuleIndex([tmp_path])) == 1
    assert work(ModuleIndex([tmp_path])) == 0


def test_the_watch_sees_a_log_of_facts_that_is_read_twice() -> None:
    def read(log: "FactLog[int]", times: int) -> "list[str]":
        seen = Repeats()
        with seen.watching():
            assert [list(log) for _ in range(times)] == [[1, 2]] * times
        return seen.read_again()

    assert read(FactLog([1, 2]), 1) == []
    assert len(read(FactLog([1, 2]), 2)) == 1


def test_the_watch_lets_a_late_dict_be_read_as_often_as_one_likes() -> None:
    late: "LateDict[str, int]" = LateDict()
    late["a"] = 1
    seen = Repeats()
    with seen.watching():
        assert [late["a"], late["a"], len(late)] == [1, 1, 1]
    assert seen.read_again() == []
