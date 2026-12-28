"""The cheap test in front of the near-duplicate matcher rules out only pairs that the matcher would not report."""

from __future__ import annotations

import difflib
import random
from array import array

from py_ci_shared.code_audit import near_duplicate_function_body as scanner


def _reported(one: "array[int]", other: "array[int]", similarity: float, containment: float) -> bool:
    """What the matcher itself decides about the pair."""
    matcher = difflib.SequenceMatcher(None, one, other, autojunk=False)
    matched = sum(block.size for block in matcher.get_matching_blocks())
    shorter, longer = sorted((len(one), len(other)))
    return matcher.ratio() >= similarity or (matched / shorter >= containment and matched / longer >= scanner._MIN_SUBSET_COVERAGE)


def test_the_filter_never_drops_a_pair_that_the_matcher_reports() -> None:
    """Copies with a few edits, copies inside a longer body and shuffled bodies, at loose and at strict thresholds."""
    rng = random.Random(7)
    reported = dropped = 0
    for _ in range(600):
        one = array("I", (rng.randrange(12) for _ in range(rng.randrange(20, 90))))
        other = array("I", one)
        for _ in range(rng.choice((0, 1, 1, 3, 12))):
            other[rng.randrange(len(other))] = rng.randrange(14)
        if rng.random() < 0.4:
            other.extend(rng.randrange(14) for _ in range(rng.randrange(1, 300)))
        if rng.random() < 0.2:
            other = array("I", rng.sample(list(other), len(other)))
        for similarity, containment in ((0.99, 0.98), (0.8, 0.7)):
            keeps = scanner._could_match(one, other, similarity, containment)
            assert keeps or not _reported(one, other, similarity, containment)
            reported += _reported(one, other, similarity, containment)
            dropped += not keeps
    assert reported > 100 and dropped > 100  # both sides of the claim were met


def test_a_body_too_short_for_the_container_is_dropped_without_matching() -> None:
    """A whole copy that covers less than the minimum share of the longer body is never reported, so it is not matched either."""
    one = array("I", range(20))
    assert not scanner._could_match(one, one + array("I", range(100, 200)), 0.99, 0.98)
    assert scanner._could_match(one, one + array("I", range(100, 110)), 0.99, 0.98)
