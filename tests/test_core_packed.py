"""The packed containers must answer exactly like the plain ones they replaced."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import corpus, lockstep
from py_ci_shared._core.packed import FactLog, FileFacts, LateDict, pack, unpack


@pytest.mark.parametrize("count", [0, 1, 7, 5000])
def test_a_fact_log_gives_back_its_items_in_order_and_more_than_once(count: int) -> None:
    items = [(f"name{n % 50}", n, None) for n in range(count)]
    log = FactLog(items)
    assert len(log) == count
    assert list(log) == items
    assert list(log) == items


def test_a_fact_log_takes_more_items_after_it_was_read() -> None:
    log = FactLog(range(3))
    assert list(log) == [0, 1, 2]
    log.append(3)
    assert list(log) == [0, 1, 2, 3]


def test_a_fact_log_packs_what_repeats() -> None:
    log = FactLog(["the same long sentence in every file " * 4] * 5000)
    assert len(log._blocks) > 1
    assert sum(map(len, log._blocks)) + len(log._open) < 100_000 < 5000 * 148


def test_an_item_changed_after_it_was_appended_keeps_its_value() -> None:
    names = ["a"]
    log = FactLog([names])
    names.append("b")
    assert list(log) == [["a"]]


@pytest.mark.parametrize("key", [Path("pkg") / "a.py", "a", ("a", 1), 3], ids=["path", "text", "tuple", "number"])
def test_a_late_dict_is_a_dictionary_before_and_after_the_first_reading(key: object) -> None:
    late: "LateDict[object, int]" = LateDict()
    late[key] = 1
    late["other"] = 2
    late[key] = 3
    assert late == {key: 3, "other": 2}
    assert key in late
    assert "absent" not in late
    late["added later"] = 4
    del late["other"]
    assert dict(late) == {key: 3, "added later": 4}
    with pytest.raises(KeyError):
        late["other"]


def test_file_facts_keep_the_listed_order_and_every_empty_value() -> None:
    a, b, c, d = (Path(name) for name in "abcd")
    facts: "FileFacts[object]" = FileFacts([a, b, c, d, a])
    facts.note(c, ["found"])
    facts.note(d, ())  # another empty value than the one most files have
    facts.note(b, [])
    facts.note(a, [])
    assert list(facts.items()) == [(a, []), (b, []), (c, ["found"]), (d, ())]
    assert facts[c] == ["found"]
    assert len(facts) == 4


def test_file_facts_do_not_share_one_empty_list() -> None:
    a, b = Path("a"), Path("b")
    facts: "FileFacts[list[int]]" = FileFacts([a, b])
    facts.note(a, [])
    facts.note(b, [])
    found = facts.as_dict()
    found[a].append(1)
    assert found[b] == []


def test_a_file_that_was_left_out_is_not_in_the_facts() -> None:
    a, b = Path("a"), Path("b")
    facts: "FileFacts[list[int]]" = FileFacts([a, b])
    facts.note(a, [1])
    facts.leave_out([b])
    assert dict(facts.items()) == {a: [1]}
    assert list(facts) == [a]


def test_an_answer_is_shared_inside_a_pass_and_forgotten_after_it() -> None:
    asked: "list[int]" = []

    def compute() -> "list[int]":
        asked.append(1)
        return [len(asked)]

    def gate() -> int:
        return id(lockstep.once_in_step("key of this test", compute))

    if lockstep.greenlet is None:
        pytest.skip("the shared pass needs greenlet")
    first, second = lockstep.run_in_step({"a": gate, "b": gate}).values()
    assert first.result() == second.result()
    assert len(asked) == 1
    lockstep.once_in_step("key of this test", compute)
    lockstep.once_in_step("key of this test", compute)
    assert len(asked) == 3


def test_one_path_gives_one_object_for_a_name_and_for_its_path(tmp_path: Path) -> None:
    file = tmp_path / "a.py"
    with corpus.listings_shared():
        assert corpus.one_path(str(file)) is corpus.one_path(Path(str(file)))
    assert corpus.one_path(str(file)) == file


def test_a_sentinel_is_the_same_object_after_packing() -> None:
    """A gate tells "no default" from None with ``is``; a copy of the sentinel turned that into a value."""
    missing = object()
    assert unpack(pack({"a": [missing]}))["a"][0] is missing
    assert next(iter(FactLog([("name", missing)])))[1] is missing
