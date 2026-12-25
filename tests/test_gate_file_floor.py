"""The caller's ``min_files`` and ``use_git`` reach the scan: without them a gate pointed at the wrong folder reports green."""

from __future__ import annotations

import functools

import pytest

from py_ci_shared._core import CorpusError, EmptyScanError
from py_ci_shared.cuda_grid_caps import find_cuda_grid_caps
from py_ci_shared.route_literal_after_catchall import find_route_literal_after_catchall
from py_ci_shared.sql_where_mixed_and_or import find_sql_where_mixed_and_or
from py_ci_shared.thread_lifecycle import find_thread_lifecycle

FINDERS = [find_thread_lifecycle, functools.partial(find_route_literal_after_catchall, router_names=("router",)), find_sql_where_mixed_and_or, find_cuda_grid_caps]


@pytest.mark.parametrize("find", FINDERS)
def test_a_floor_above_the_number_of_files_fails_the_scan(tmp_path, find):
    (tmp_path / "m.py").write_text("x = 1\n", encoding="utf-8")
    assert find(tmp_path, use_git=False, min_files=1) == []
    with pytest.raises(EmptyScanError):
        find(tmp_path, use_git=False, min_files=2)


@pytest.mark.parametrize("find", FINDERS)
def test_use_git_true_asks_git_for_the_files(tmp_path, find):
    (tmp_path / "m.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(CorpusError):
        find(tmp_path, use_git=True)
