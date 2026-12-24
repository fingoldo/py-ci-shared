"""An importer of records from another system accounts for every entry it is given.

*importer* takes a list of entries (mappings, as they come out of the file) and gives ``(facts, notes)``: what it took over, and what
it tells the reader about the rest. For each entry of a sample, which has to be valid and taken over, this expects:

* TRACE: with the entry there are other facts or other notes than without it;
* TYPE: a value of another type anywhere in the entry (a number, a text, a list, a mapping, nothing) never crashes the importer;
* LOSS: when a damaged value makes a fact disappear or change, a note says so;
* ORDER: the entries in another order give the same facts;
* REPEAT: an entry that is there twice counts once;
* SUBJECT: an entry about another person adds no fact, in any spelling of the reference (*foreign*);
* ABSENCE: an entry that says that there is nothing adds no fact (*absent*);
* KEYS: every key of the sample is read or declined with a reason (*not_read*).
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any, Optional

__all__ = ["assert_importer_accounts_for_everything", "importer_problems"]

Importer = Callable[[list[dict[str, Any]]], tuple[Any, Any]]
_OTHER_TYPES: tuple[Any, ...] = (None, 0, "", "no such value", [], {}, [None], {"value": None}, True)


def _canonical(value: Any) -> Any:
    """Facts without the order of their lists."""
    if isinstance(value, Mapping):
        return {str(k): _canonical(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return sorted((_canonical(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True, default=str))
    return value


def _places(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    if path:
        yield path
    items: Iterable[tuple[Any, Any]] = value.items() if isinstance(value, Mapping) else enumerate(value) if isinstance(value, list) else ()
    for key, inner in items:
        yield from _places(inner, (*path, key))


def _name(path: Sequence[Any]) -> str:
    return "".join("[]" if isinstance(step, int) else f".{step}" for step in path).lstrip(".")


def _replaced(entry: Any, path: tuple[Any, ...], value: Any) -> Any:
    changed = copy.deepcopy(entry)
    at = changed
    for step in path[:-1]:
        at = at[step]
    at[path[-1]] = value
    return changed


class _Run:
    """The importer over one sample, with the facts and notes of the whole of it."""

    def __init__(self, importer: Importer, sample: Sequence[dict[str, Any]]) -> None:
        self.importer = importer
        self.sample = [copy.deepcopy(entry) for entry in sample]
        self.facts, self.notes = self.of(self.sample)

    def of(self, entries: Sequence[Any]) -> tuple[Any, Any]:
        facts, notes = self.importer(copy.deepcopy(list(entries)))
        return _canonical(facts), _canonical(notes)

    def with_entry(self, index: int, entry: Any) -> tuple[Any, Any]:
        return self.of([*self.sample[:index], entry, *self.sample[index + 1 :]])


def _as_a_whole(run: _Run) -> Iterator[str]:
    if run.of(run.sample[::-1])[0] != run.facts:
        yield "ORDER: the entries the other way round give other facts"
    for i, entry in enumerate(run.sample):
        if run.of([*run.sample[:i], *run.sample[i + 1 :]]) == (run.facts, run.notes):
            yield f"TRACE: entry {i} leaves neither a fact nor a note"
        if run.of([*run.sample, entry])[0] != run.facts:
            yield f"REPEAT: entry {i} counts twice when it is there twice"


def _damaged(run: _Run, declined: frozenset[str]) -> Iterator[str]:
    read: dict[str, bool] = {}
    for i, entry in enumerate(run.sample):
        for path in _places(entry):
            name = _name(path)
            read.setdefault(name, False)
            for value in _OTHER_TYPES:
                shown = f"{name} = {value!r} in entry {i}"
                try:
                    facts, notes = run.with_entry(i, _replaced(entry, path, value))
                except Exception as exc:  # the crash is the finding
                    read[name] = True
                    yield f"TYPE: {shown} raises {type(exc).__name__}"
                    continue
                if (facts, notes) == (run.facts, run.notes):
                    continue
                read[name] = True
                if facts != run.facts and notes == run.notes and len(str(facts)) < len(str(run.facts)):
                    yield f"LOSS: {shown} takes something away, and no note says so"
    for name, is_read in read.items():
        if not is_read and name not in declined:
            yield f"KEYS: {name} is read by nothing"


def importer_problems(
    importer: Importer,
    sample: Sequence[dict[str, Any]],
    *,
    foreign: Sequence[dict[str, Any]] = (),
    absent: Sequence[dict[str, Any]] = (),
    not_read: Optional[Mapping[str, str]] = None,
) -> list[str]:
    """Everything the importer does not account for. *not_read* names paths of keys (``code.coding[].display``) with a reason."""
    if not sample:
        raise AssertionError("the sample is empty")
    run = _Run(importer, sample)
    if not run.facts:
        raise AssertionError("the importer takes nothing over from the sample, so nothing can be compared")
    problems = list(_as_a_whole(run))
    problems.extend(_damaged(run, frozenset(path for path, reason in (not_read or {}).items() if reason.strip())))
    for word, entries in (("SUBJECT: an entry about another person", foreign), ("ABSENCE: an entry that says there is nothing", absent)):
        problems.extend(
            f"{word} adds a fact: {json.dumps(entry, ensure_ascii=False, default=str)[:160]}"
            for entry in entries
            if run.of([*run.sample, entry])[0] != run.facts
        )
    return list(dict.fromkeys(problems))


def assert_importer_accounts_for_everything(
    importer: Importer,
    sample: Sequence[dict[str, Any]],
    *,
    foreign: Sequence[dict[str, Any]] = (),
    absent: Sequence[dict[str, Any]] = (),
    not_read: Optional[Mapping[str, str]] = None,
) -> None:
    """Fail on everything :func:`importer_problems` finds."""
    problems = importer_problems(importer, sample, foreign=foreign, absent=absent, not_read=not_read)
    if problems:
        raise AssertionError(f"the importer does not account for everything ({len(problems)}):\n  " + "\n  ".join(problems[:80]))
