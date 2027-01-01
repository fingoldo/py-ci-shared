"""A list that waits for a person names who reads it, what takes an entry off it, and how long an entry may wait.

A program that cannot decide writes the case into ``something_queue.json`` "for a person", and the run is green. Nobody is named, nothing closes an entry,
and the list grows for months. One table in the repository holds every such list as a :class:`WaitingQueue`. Reported:

* ``not in the table``: a file whose name matches *names* and that no row describes;
* ``no such file``: a row whose file is gone (an empty file is a finished queue and no problem);
* ``incomplete``: a row without an owner, without a way to close an entry, or with a maximum age of less than a day;
* ``overdue``: the oldest entry has waited longer than ``max_age_days``. The age is counted from the entry's own date (``dated_by`` names the field), or from
  ``since``, the day written in the row, when the entries carry none.

Entries that were answered elsewhere are left out with ``still_waits``: a list that a program wrote once shows them until it is written again.

The overdue message always says what to do: who is asked, what closes an entry, and that whoever decides to wait longer writes a new ``since`` with the reason
into ``note``. So the passing of time alone never leaves a red check that nobody can act on. :func:`queues_due_soon` gives the lists that
have used up three quarters of their time, for a caller that wants to warn before it happens.

Usage in a consumer's meta test::

    from py_ci_shared.waiting_queues import WaitingQueue, assert_queues_have_an_end

    QUEUES = (WaitingQueue("data/merge_queue.json", owner="the curator", closes="python -m app.merge --decide", since=date(2027, 1, 1), max_age_days=90),)

    def test_no_queue_waits_for_ever():
        assert_queues_have_an_end(ROOT, QUEUES, names=("data/*_queue.json",))
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional, Union

__all__ = ["WaitingQueue", "assert_queues_have_an_end", "find_queue_problems", "queues_due_soon"]


@dataclass(frozen=True)
class WaitingQueue:
    """One list that waits for a person."""

    path: str  # from the root of the repository, with forward slashes
    owner: str  # who reads it
    closes: str  # the command, or the act, that takes an entry off the list
    since: date  # the day from which an entry without a date of its own waits
    max_age_days: int
    rows_at: str = ""  # the key of the list inside a JSON object, "" when the document is the list; a key that holds an object counts its members
    dated_by: str = ""  # the field of an entry with its day (YYYY-MM-DD...), "" when the entries have none
    still_waits: Optional[Callable[[Any], bool]] = None  # whether an entry is still a question; a list written once keeps those that were answered elsewhere
    note: str = ""  # why it may wait this long


def _entries(root: Path, queue: WaitingQueue) -> list[Any]:
    """The entries of *queue* that still wait. A document of another shape is an error: an unread queue must not count as an empty one."""
    text = (root / queue.path).read_text(encoding="utf-8")
    if queue.path.endswith(".jsonl"):
        found = [json.loads(line) for line in text.split("\n") if line.strip()]
    else:
        found = json.loads(text)
        found = found[queue.rows_at] if queue.rows_at else found
    if isinstance(found, dict):
        found = list(found.values())
    if not isinstance(found, list):
        raise ValueError(f"{queue.path}: the entries are neither a list nor an object; name their key in rows_at")
    return [entry for entry in found if queue.still_waits is None or queue.still_waits(entry)]


def _oldest(entries: Sequence[Any], queue: WaitingQueue) -> date:
    """The day from which the oldest entry waits."""
    days = [str(entry.get(queue.dated_by) or "") for entry in entries if isinstance(entry, dict)] if queue.dated_by else []
    return min((date.fromisoformat(day[:10]) for day in days if day), default=queue.since)


def _ages(root: Path, queues: Sequence[WaitingQueue], today: date) -> Iterator[tuple[WaitingQueue, int, int]]:
    """``(queue, number of entries, days that the oldest has waited)`` for each queue with an entry."""
    for queue in queues:
        if (root / queue.path).is_file():
            entries = _entries(root, queue)
            if entries:
                yield queue, len(entries), (today - _oldest(entries, queue)).days


def _overdue(queue: WaitingQueue, count: int, age: int) -> str:
    """What to do about an overdue queue."""
    return (
        f"{queue.path}: overdue, {count} entries wait and the oldest for {age} days, {queue.max_age_days} are allowed. {queue.owner} closes them with: {queue.closes}. "
        "Whoever decides that they may wait longer writes today into `since` and the reason into `note` of its row"
    )


def find_queue_problems(root: Union[str, Path], queues: Sequence[WaitingQueue], *, names: Sequence[str] = (), today: Optional[date] = None) -> list[str]:
    """What is wrong with the table *queues* of the repository *root*; *names* are the glob patterns of the files that have to stand in it."""
    top, now = Path(root), today or datetime.now(timezone.utc).date()
    listed = {queue.path for queue in queues}
    found = [f"{path}: not in the table of queues; say who reads it, what closes an entry and how long it may wait" for path in _matching(top, names) if path not in listed]
    for queue in queues:
        if not (top / queue.path).is_file():
            found.append(f"{queue.path}: no such file; take the row off the table, or run the program that writes the list")
        if not queue.owner.strip() or not queue.closes.strip() or queue.max_age_days < 1:
            found.append(f"{queue.path}: incomplete, a row needs an owner, a way to close an entry and a maximum age of at least a day")
    found += [_overdue(queue, count, age) for queue, count, age in _ages(top, queues, now) if age > queue.max_age_days]
    return sorted(found)


def _matching(root: Path, names: Sequence[str]) -> list[str]:
    """The files that *names* match, from *root*."""
    return sorted({path.relative_to(root).as_posix() for name in names for path in root.glob(name) if path.is_file()})


def queues_due_soon(root: Union[str, Path], queues: Sequence[WaitingQueue], *, today: Optional[date] = None) -> list[str]:
    """One line for each queue whose oldest entry has used up three quarters of its time and is not overdue yet."""
    now = today or datetime.now(timezone.utc).date()
    return [
        f"{queue.path}: {count} entries, the oldest waits for {age} of {queue.max_age_days} days; {queue.owner} closes them with: {queue.closes}"
        for queue, count, age in _ages(Path(root), queues, now)
        if queue.max_age_days * 3 / 4 <= age <= queue.max_age_days
    ]


def assert_queues_have_an_end(root: Union[str, Path], queues: Sequence[WaitingQueue], *, names: Sequence[str] = (), today: Optional[date] = None) -> None:
    """Fail when a list that waits for a person is unlisted, incomplete, gone or overdue."""
    found = find_queue_problems(root, queues, names=names, today=today)
    if found:
        raise AssertionError(f"{len(found)} problem(s) with lists that wait for a person:\n  " + "\n  ".join(found))
