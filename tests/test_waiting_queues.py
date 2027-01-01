"""Tests for py_ci_shared.waiting_queues."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date

import pytest

from py_ci_shared.waiting_queues import WaitingQueue, assert_queues_have_an_end, find_queue_problems, queues_due_soon

START = date(2027, 1, 1)
QUEUE = WaitingQueue("data/merge_queue.json", owner="the curator", closes="python -m app.merge --decide", since=START, max_age_days=100)


@pytest.fixture
def root(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data/merge_queue.json").write_text(json.dumps([{"id": 1}, {"id": 2, "asked": "2026-10-01T10:00"}]), encoding="utf-8")
    return tmp_path


def test_a_list_within_its_time_is_no_problem_and_is_told_before_it_ends(root):
    assert find_queue_problems(root, [QUEUE], names=["data/*_queue.json"], today=date(2027, 4, 11)) == []
    assert queues_due_soon(root, [QUEUE], today=date(2027, 3, 1)) == []
    assert "2 entries, the oldest waits for 100 of 100 days; the curator" in queues_due_soon(root, [QUEUE], today=date(2027, 4, 11))[0]


def test_an_overdue_list_says_what_to_do(root):
    with pytest.raises(AssertionError, match=r"overdue, 2 entries(?s:.*)the curator closes them with: python -m app\.merge(?s:.*)`since`"):
        assert_queues_have_an_end(root, [QUEUE], today=date(2027, 4, 12))


def test_the_date_of_an_entry_goes_before_the_date_of_the_table(root):
    dated = replace(QUEUE, dated_by="asked")
    assert "the oldest for 101 days" in find_queue_problems(root, [dated], today=date(2027, 1, 10))[0]


def test_answered_entries_and_empty_lists_do_not_wait(root):
    late = date(2030, 1, 1)
    assert "1 entries" in find_queue_problems(root, [replace(QUEUE, still_waits=lambda entry: entry["id"] == 1)], today=late)[0]
    assert find_queue_problems(root, [replace(QUEUE, still_waits=lambda entry: False)], today=late) == []


def test_unlisted_gone_and_incomplete(root):
    assert "not in the table" in find_queue_problems(root, [], names=["data/*_queue.json"])[0]
    assert "no such file" in find_queue_problems(root, [replace(QUEUE, path="data/gone.json")])[0]
    assert "incomplete" in find_queue_problems(root, [replace(QUEUE, owner=" ")], today=START)[0]


def test_a_document_of_another_shape_is_no_empty_list(root):
    (root / "data/merge_queue.json").write_text('"text"', encoding="utf-8")
    with pytest.raises(ValueError, match="rows_at"):
        find_queue_problems(root, [QUEUE], today=START)


def test_the_other_shapes(root):
    (root / "data/merge_queue.json").write_text('{"rows": {"a": 1, "b": 2, "c": 3}}', encoding="utf-8")
    (root / "data/x.jsonl").write_text('{"id": 1}\n\n{"id": 2}\n', encoding="utf-8")
    queues = [replace(QUEUE, rows_at="rows"), replace(QUEUE, path="data/x.jsonl")]
    assert [line.split(", ")[1].split()[0] for line in find_queue_problems(root, queues, today=date(2030, 1, 1))] == ["3", "2"]
