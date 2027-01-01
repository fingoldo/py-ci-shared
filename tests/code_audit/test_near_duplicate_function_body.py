"""Tests for py_ci_shared.code_audit.near_duplicate_function_body.scan_near_duplicate_function_body.

Kept in its own file, separate from the main tests/test_code_audit.py, so it doesn't
collide with unrelated in-flight work in that file.
"""

from __future__ import annotations

import random
from array import array
from pathlib import Path

import pytest

from py_ci_shared.code_audit import scan_near_duplicate_function_body
from py_ci_shared.code_audit import _shingle_pairs
from py_ci_shared.code_audit import near_duplicate_function_body as ndf

_NEAR_DUP_PAIR = """
def process_records(records, threshold):
    results = []
    for r in records:
        if r.get("score", 0) > threshold:
            value = r["score"] * 2
            if value > 100:
                value = 100
            results.append({"id": r["id"], "value": value, "flag": True})
        else:
            results.append({"id": r["id"], "value": 0, "flag": False})
    return results
"""

_NEAR_DUP_DRIFTED = """
def process_entries(entries, cutoff):
    results = []
    for r in entries:
        if r.get("score", 0) > cutoff:
            value = r["score"] * 2
            if value > 100:
                value = 100
            results.append({"id": r["id"], "value": value, "flag": True})
        else:
            results.append({"id": r["id"], "value": 0, "flag": False})
    return results
"""

_SUBSET_SUPERSET = """
def process_entries(entries, cutoff):
    results = []
    for r in entries:
        if r.get("score", 0) > cutoff:
            value = r["score"] * 2
            if value > 100:
                value = 100
            results.append({"id": r["id"], "value": value, "flag": True})
        else:
            results.append({"id": r["id"], "value": 0, "flag": False})

    extra_total = 0
    for k in range(50):
        extra_total += k * k
        if extra_total > 10000:
            extra_total -= 5000
        for m in range(10):
            extra_total += m
            if extra_total % 7 == 0:
                extra_total *= 2
    print("done", extra_total, len(results))
    return results
"""

_UNRELATED = """
def unrelated_function_totally_different(x, y, z):
    total = 0
    for i in range(x):
        for j in range(y):
            total += i * j + z
    return total
"""


def _write(root: Path, name: str, content: str) -> None:
    (root / name).write_text(content, encoding="utf-8")


def test_flags_near_duplicate_pair(tmp_path):
    _write(tmp_path, "a.py", _NEAR_DUP_PAIR)
    _write(tmp_path, "b.py", _NEAR_DUP_DRIFTED)

    findings = scan_near_duplicate_function_body(tmp_path, min_nodes=5)

    near_dup = [f for f in findings if f.check == "near_duplicate_function_body"]
    assert len(near_dup) == 1
    assert near_dup[0].file == "b.py"


def test_flags_subset_containment(tmp_path):
    _write(tmp_path, "a.py", _NEAR_DUP_PAIR)
    _write(tmp_path, "c.py", _SUBSET_SUPERSET)

    findings = scan_near_duplicate_function_body(tmp_path, min_nodes=5)

    subset = [f for f in findings if f.check == "duplicate_function_body_subset"]
    assert len(subset) == 1
    assert subset[0].file == "c.py"
    assert "100%" in subset[0].detail


def test_ignores_unrelated_functions(tmp_path):
    _write(tmp_path, "a.py", _NEAR_DUP_PAIR)
    _write(tmp_path, "d.py", _UNRELATED)

    findings = scan_near_duplicate_function_body(tmp_path, min_nodes=5)

    assert findings == []


def test_ignores_exact_duplicates(tmp_path):
    # An EXACT duplicate is scan_duplicate_function_body's job, not this scanner's --
    # a byte-identical body must not also be reported here.
    _write(tmp_path, "a.py", _NEAR_DUP_PAIR)
    _write(tmp_path, "a_copy.py", _NEAR_DUP_PAIR)

    findings = scan_near_duplicate_function_body(tmp_path, min_nodes=5)

    assert findings == []


def test_respects_min_nodes_floor(tmp_path):
    _write(tmp_path, "a.py", "def f(x):\n    return x + 1\n")
    _write(tmp_path, "b.py", "def g(y):\n    return y + 1\n")

    findings = scan_near_duplicate_function_body(tmp_path, min_nodes=20)

    assert findings == []


def test_prefix_filtered_candidates_equal_the_all_postings_reference():
    """35-F5: the prefix-filtered generator returns the same pairs as counting every posting, on bodies with shared runs, drift and generic tokens."""
    import random

    from py_ci_shared.code_audit import near_duplicate_function_body as m

    rng = random.Random(7)
    vocab = [f"t{i}" for i in range(40)]
    base = [tuple(rng.choice(vocab) for _ in range(rng.randint(8, 60))) for _ in range(25)]
    entries = []
    for tokens in base:
        for _ in range(rng.randint(1, 4)):
            drifted = list(tokens)
            for _ in range(rng.randint(0, 6)):
                drifted[rng.randrange(len(drifted))] = rng.choice(vocab)
            cut = rng.randint(0, len(drifted) // 3)
            entries.append(tuple(drifted[cut:] + [rng.choice(vocab)] * rng.randint(0, 5)))
    entries.append(())
    assert m._candidate_pairs(entries) == m._candidate_pairs_all_postings(entries)
    assert len(m._candidate_pairs_all_postings(entries)) > 10, "the corpus must produce real candidates, or the equality is vacuous"


def _splat_module(names: str, fn: str) -> str:
    return f"def {fn}():\n    return [{', '.join('*' + n for n in names.split())}]\n"


def test_data_splat_bodies_over_different_module_names_are_not_reported(tmp_path):
    _write(tmp_path, "a.py", _splat_module("A1 A2 A3 A4 A5 A6 A7 A8", "build"))
    _write(tmp_path, "b.py", _splat_module("A1 A2 A3 A4 A5 A6 A7 B8", "build"))
    assert scan_near_duplicate_function_body(tmp_path, min_nodes=5) == []


def test_negative_control_a_call_in_the_return_is_still_compared(tmp_path):
    body = "def build():\n    return [*load(A1), *load(A2), *load(A3), *load(A4), *load(A5)]\n"
    _write(tmp_path, "a.py", body)
    _write(tmp_path, "b.py", body.replace("def build", "def build2"))
    findings = scan_near_duplicate_function_body(tmp_path, min_nodes=5)
    assert findings == []  # identical bodies are the exact-duplicate scanner's job; a near pair must differ
    _write(tmp_path, "b.py", body.replace("def build", "def build2").replace("A5", "Z9"))
    assert [f.check for f in scan_near_duplicate_function_body(tmp_path, min_nodes=5)] == ["near_duplicate_function_body"]


N_STEPS = 6
_SHORT_FRAGMENT_HOST = """
def host(entries, cutoff):
    results = []
    for r in entries:
        if r.get("score", 0) > cutoff:
            value = r["score"] * 2
            if value > 100:
                value = 100
            results.append({"id": r["id"], "value": value, "flag": True})
        else:
            results.append({"id": r["id"], "value": 0, "flag": False})
""" + "".join(f"    step_{i} = sum(k * {i} for k in range(entries_count_{i})) + len(results) * {i}\n    results.append(step_{i})\n" for i in range(N_STEPS)) + "    return results\n"


def test_a_short_fragment_of_a_long_function_is_not_a_subset_finding(tmp_path):
    _write(tmp_path, "a.py", _NEAR_DUP_PAIR)
    _write(tmp_path, "c.py", _SHORT_FRAGMENT_HOST)
    assert [f for f in scan_near_duplicate_function_body(tmp_path, min_nodes=5) if f.check == "duplicate_function_body_subset"] == []


def test_a_subset_finding_honours_the_audit_exempt_marker_on_the_container(tmp_path):
    _write(tmp_path, "a.py", _NEAR_DUP_PAIR)
    marker = "  # audit-exempt: duplicate_function_body_subset -- independent numerics, the module must stay a leaf"
    _write(tmp_path, "c.py", _SUBSET_SUPERSET.replace("def process_entries(entries, cutoff):", "def process_entries(entries, cutoff):" + marker))
    assert scan_near_duplicate_function_body(tmp_path, min_nodes=5) == []
    _write(tmp_path, "c.py", _SUBSET_SUPERSET)
    assert [f.check for f in scan_near_duplicate_function_body(tmp_path, min_nodes=5)] == ["duplicate_function_body_subset"]


def test_table_collisions_do_not_change_the_pairs(monkeypatch: pytest.MonkeyPatch) -> None:
    """With a tiny table every shingle looks generic; the holders are then counted one by one."""
    rng = random.Random(7)
    base = [[rng.randrange(40) for _ in range(rng.randrange(12, 90))] for _ in range(60)]
    lists = [tokens[:] for tokens in base] + [[*tokens[3:], 99] for tokens in base]
    expected = ndf._candidate_pairs_all_postings(lists)
    assert expected
    for marks in (1, 64, 2**12):
        monkeypatch.setattr(ndf, "_MARKS", marks)
        assert ndf._candidate_pairs(lists) == expected


def test_a_generic_shingle_is_dropped_whatever_the_table_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """More holders than the cap: no pair from it, also when the holders are listed one by one."""
    monkeypatch.setattr(ndf, "_MAX_POSTING_LIST", 5)
    lists = [list(range(20)) for _ in range(6)] + [list(range(100, 130)) for _ in range(5)]
    expected = ndf._candidate_pairs_all_postings(lists)
    assert expected == {(i, j) for i in range(6, 11) for j in range(i + 1, 11)}
    for marks in (1, 2**12):
        monkeypatch.setattr(ndf, "_MARKS", marks)
        assert ndf._candidate_pairs(lists) == expected


@pytest.mark.parametrize("table_bits", [2, 24])
def test_numpy_finds_the_same_pairs(monkeypatch: pytest.MonkeyPatch, table_bits: int) -> None:
    """Whatever collides in its tables; with short lists, lists without tokens and shingles that too many hold among them."""
    np = pytest.importorskip("numpy")
    monkeypatch.setattr(_shingle_pairs, "_TABLE_BITS", table_bits)
    monkeypatch.setattr(_shingle_pairs, "_BATCH_TOKENS", 500)
    monkeypatch.setattr(ndf, "_MAX_POSTING_LIST", 20)
    rng = random.Random(11)
    for _ in range(10):
        base = [array("I", [rng.randrange(12) for _ in range(rng.randrange(120))]) for _ in range(8)]
        lists = []
        for _ in range(120):
            tokens = array("I", rng.choice(base))
            for place in rng.sample(range(len(tokens)), min(len(tokens), rng.randrange(6))):
                tokens[place] = rng.randrange(12)
            lists.append(tokens[rng.randrange(20) :])
        expected = ndf._candidate_pairs(lists)
        assert expected
        assert _shingle_pairs.candidate_pairs(np, lists, width=ndf._SHINGLE_SIZE, fraction=0.5, max_holders=20) == expected


def test_numpy_gives_the_same_numbers() -> None:
    np = pytest.importorskip("numpy")
    number_of, tokens = array("I", [7, 0, 4_000_000_000]), array("I", [2, 0, 0, 1])
    assert _shingle_pairs.renumbered(None, number_of, tokens).tolist() == _shingle_pairs.renumbered(np, number_of, tokens).tolist() == [4_000_000_000, 7, 7, 0]


def test_a_large_repository_is_searched_with_numpy(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("numpy")
    _write(tmp_path, "a.py", _NEAR_DUP_PAIR)
    expected = scan_near_duplicate_function_body(tmp_path, min_nodes=5)
    monkeypatch.setattr(ndf, "_NUMPY_FROM_TOKENS", 1)
    monkeypatch.setattr(ndf, "_candidate_pairs", lambda _: pytest.fail("the search without numpy ran"))
    assert scan_near_duplicate_function_body(tmp_path, min_nodes=5) == expected
