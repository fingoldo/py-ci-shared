"""A run in which nothing changed asks the disk about no single file and reads none.

The meta-tests of a repository of 12,000 files took ten minutes, then one: nearly all of the difference was gates that parsed, read or ``stat``-ed every file
again, each in its own way (``path.is_file()`` in a loop, ``scan_python`` beside the shared walk, a setting that made every run the first one). No reader of a
new gate sees that, and on the small trees of its own tests it takes no time. So every gate is judged here on two sizes of the same repository, and what it
asks in a repeated run may not grow with the number of files.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from _gate_costs import Counted, add_and_change_a_file, alone, in_a_pass, with_ordinary_files
from test_gate_teeth import CANARIES

from py_ci_shared._core import corpus, perfile, visit_cache
from py_ci_shared._core.visit_cache import VisitCache

_FEW, _MORE = 8, 16  # how many of each kind of file are added, see with_ordinary_files
_INSTEAD = {
    "reads": "go through run_check(FileCheck(...)), findings_over(), collected_over() or, for text, visit_files(): each remembers what a file gave",
    "questions": "list the folders once: files_there(), Listing or Folders of _core/folders.py, iter_files() for a corpus, resolve_cached() for a real path",
    "programs": "start the program once for all files",
}
#: gate -> why it has to look at every file in every run. An entry whose gate no longer does is an error.
_HAS_TO: "dict[str, str]" = {}

_counted = Counted()  # an audit hook cannot be taken away again: one for the process


@pytest.fixture(autouse=True)
def _own_cache_and_no_small_corpus(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    home = str(tmp_path_factory.mktemp("home"))
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    monkeypatch.delenv("PY_CI_SHARED_NO_CACHE", raising=False)
    monkeypatch.setattr(corpus, "_MANY_FILES", 1)  # a few files are asked about one by one on purpose
    for module in (perfile, visit_cache):
        monkeypatch.setattr(module, "MANY_FILES", 1)  # and a gate that is called by itself remembers nothing of them


@pytest.fixture
def refused(monkeypatch: pytest.MonkeyPatch) -> "list[str]":
    """Why the checks were not remembered that the cache refused."""
    reasons: "list[str]" = []
    save = VisitCache.save

    def saved(self: VisitCache) -> None:
        save(self)
        reasons.extend(self.without.values())

    monkeypatch.setattr(VisitCache, "save", saved)
    return reasons


@pytest.mark.parametrize("run", [in_a_pass, alone])
@pytest.mark.parametrize("gate", sorted(CANARIES))
def test_a_repeated_run_costs_no_more_on_a_larger_repository(gate: str, run: "Callable[[str, Path], Any]", tmp_path: Path, refused: "list[str]") -> None:
    asked, after_an_edit = [], []
    for size in (_FEW, _MORE):
        repo = with_ordinary_files(gate, tmp_path / str(size), size)
        first = run(gate, repo)
        with _counted.within(repo):
            again = run(gate, repo)
        assert again == first, "a repeated run gives another verdict"
        asked.append(dict(_counted.asked))
        add_and_change_a_file(repo)
        with _counted.within(repo):
            run(gate, repo)
        after_an_edit.append(dict(_counted.asked))
    assert gate in _HAS_TO or not refused, f"{gate} is not remembered from run to run: {refused[0]}"
    costly = _growing(asked)
    if gate in _HAS_TO:
        assert costly, f"{gate} no longer looks at every file: take it out of _HAS_TO"
        return
    assert not costly, _told(gate, "where no file changed", costly)
    costly = _growing(after_an_edit)
    assert not costly, _told(gate, "where one file is new and one has changed", costly) + "\n  a setting of the visit that names every file is one cause of this"


def _growing(asked: "list[dict[str, int]]") -> "dict[str, float]":
    """What the run over the larger repository asked more often, for each group of files that was added."""
    each = {what: (asked[1].get(what, 0) - asked[0].get(what, 0)) / (_MORE - _FEW) for what in _INSTEAD}
    return {what: rate for what, rate in each.items() if rate > 0.25}


def _told(gate: str, when: str, costly: "dict[str, float]") -> str:
    where = "\n".join(f"    {count} x {who}" for who, count in _counted.who.most_common(4))
    told = "\n".join(f"  {rate:.1f} {what} for each group of files: {_INSTEAD[what]}" for what, rate in costly.items())
    return f"{gate}, in a run {when}:\n{told}\n  asked from (innermost first):\n{where}"
