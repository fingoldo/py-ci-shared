"""Two tables that answer one question give one answer for every key they share.

One project matched a questionnaire to a vocabulary twice: once by the words of each question, once by hand. The two tables were read by different
parts of the program, and for 29 of 78 questions they named different terms ("did you vomit after coughing?" was vomiting in one and a cough in the other).
Each table had its own green tests. Nobody can find such a pair by a scan, so the pairs are declared; the comparison, the reasons and their upkeep are here.

A pair says how to read each table as a mapping ``key -> answer``. An answer that is a set, frozenset, list or tuple offers several, and it agrees with the other
side when they share one. Reported, per pair:

* ``tables-disagree``: a shared key with different answers and no reason;
* ``answer-missing``: a key of the left table that the right one lacks, when the pair says ``complete=True``;
* ``reason-not-needed``: a reason for a key on which the tables agree, or that neither of them has any more, so the list of reasons cannot rot;
* ``reason-too-short``: fewer than ``MIN_REASON`` characters say nothing to the next reader;
* ``too-few-shared``: fewer than ``min_shared`` keys in common. Keys spelled in two ways share nothing, and a comparison of nothing passes.

Usage in a consumer's meta test::

    from py_ci_shared.table_pair_agreement import TablePair, assert_tables_agree

    def test_tables_that_answer_one_question_agree():
        assert_tables_agree([
            TablePair(
                "question -> term (crosswalk.jsonl against concepts.py)",
                left=read_crosswalk,
                right=lambda: {question: concept.term for question, concept in CONCEPTS.items()},
                reasons={"Do you have asthma?": "the disease and the sign of one name: the concept table names the disease"},
                min_shared=70,
            )
        ])

``drifted_duplicate_literals`` finds literal tables that were copied and then changed. This gate compares what the tables say, whatever form they have.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Callable, Union

__all__ = ["MIN_REASON", "TablePair", "assert_tables_agree", "find_table_disagreements"]

MIN_REASON = 20
_Table = Union[Mapping[Any, Any], Callable[[], Mapping[Any, Any]]]
_SEVERAL = (set, frozenset, list, tuple)


@dataclass(frozen=True)
class TablePair:
    """Two tables under one question; *reasons* says per key why the answers may differ."""

    name: str
    left: _Table
    right: _Table
    reasons: Mapping[Any, str] = field(default_factory=dict)
    complete: bool = False
    min_shared: int = 1


def _read(table: _Table) -> Mapping[Any, Any]:
    """The mapping itself, or what its reader returns."""
    return table() if callable(table) else table


def _answers(value: Any) -> list[Any]:
    """The answers a value offers, one or several."""
    return list(value) if isinstance(value, _SEVERAL) else [value]


def _agree(left: Any, right: Any) -> bool:
    """Whether the two values are equal or share an answer."""
    return bool(left == right) or any(one == other for one in _answers(left) for other in _answers(right))


def find_table_disagreements(pair: TablePair) -> list[str]:
    """One line per problem of *pair*, in the order of the left table, the upkeep of the reasons last."""
    left, right = _read(pair.left), _read(pair.right)
    shared = [key for key in left if key in right]
    apart = {key for key in shared if not _agree(left[key], right[key])}
    lacking = {key for key in left if key not in right} if pair.complete else set()
    found: list[str] = []
    if len(shared) < pair.min_shared:
        found.append(f"{pair.name}: [too-few-shared] {len(shared)} keys in common, at least {pair.min_shared} expected: are the keys of both tables spelled alike?")
    for key in left:
        if key in pair.reasons:
            continue
        if key in apart:
            found.append(f"{pair.name}: [tables-disagree] {key!r}: {left[key]!r} against {right[key]!r}")
        elif key in lacking:
            found.append(f"{pair.name}: [answer-missing] {key!r}: {left[key]!r}, and the second table has no such key")
    for key, reason in pair.reasons.items():
        if key not in apart and key not in lacking:
            found.append(f"{pair.name}: [reason-not-needed] {key!r}: the tables do not differ on it, delete its reason")
        elif len(reason.strip()) < MIN_REASON:
            found.append(f"{pair.name}: [reason-too-short] {key!r}: {reason!r}")
    return found


def assert_tables_agree(pairs: Iterable[TablePair]) -> None:
    """Fail with every problem of every declared pair; see `find_table_disagreements`. No pair at all is a failure too."""
    import pytest

    declared = list(pairs)
    if not declared:
        pytest.fail("no pair of tables is declared: this check compares nothing")
    found = [line for pair in declared for line in find_table_disagreements(pair)]
    if found:
        pytest.fail(f"{len(found)} problem(s) between tables that answer one question; correct the wrong table, or give the pair a reason for the key:\n  " + "\n  ".join(found))
