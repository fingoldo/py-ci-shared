"""The candidate pairs of ``near_duplicate_function_body``, counted with numpy where it is installed: the same pairs, many times faster on a large repository.

A shingle is a window of tokens. Two entries are a pair when they share at least a given part of the shingles of the smaller one; a shingle that very many
entries hold says nothing and is left out.
"""

from __future__ import annotations

import math
from array import array
from collections.abc import Iterator, Sequence
from types import ModuleType
from typing import Any, Optional

_TABLE_BITS = 24
_BATCH_TOKENS = 1_000_000
_SLICE_BITS = 4
_SLICES = 2**_SLICE_BITS


def numpy_if_installed() -> Optional[ModuleType]:
    try:
        import numpy
    except ImportError:
        return None
    return numpy


def renumbered(np: Optional[Any], number_of: "array[int]", tokens: "array[int]") -> Any:
    """What *number_of* holds at each of the places *tokens*, as unsigned ints; through numpy when *np* is that module."""
    if np is None:
        return array("I", map(number_of.__getitem__, tokens))
    return np.frombuffer(number_of, dtype=np.uint32)[np.frombuffer(tokens, dtype=np.uint32)]


def candidate_pairs(np: Any, token_lists: "Sequence[Sequence[int]]", *, width: int, fraction: float, max_holders: int) -> "set[tuple[int, int]]":
    """The index pairs of *token_lists* (arrays of ``unsigned int``) that share enough shingles of *width* tokens, those of more than *max_holders* entries left out."""
    looks = _Holders(np, max_holders)
    sizes = np.zeros(len(token_lists), dtype=np.int64)
    for owners, shingles in _shingles_of(np, token_lists, width):
        sizes += np.bincount(owners, minlength=len(sizes))
        looks.add(owners, shingles)
    owners, ends = _postings(np, token_lists, width, max_holders, looks)
    del looks
    return _sharing(np, sizes, owners, ends, fraction)


def _shingles_of(np: Any, token_lists: "Sequence[Sequence[int]]", width: int) -> "Iterator[tuple[Any, Any]]":
    """The distinct shingles of each entry, many entries at a time: ``(owners, shingles)`` of one length, entry after entry, each with its hashes in order."""
    for owners, hashes in _windows(np, token_lists, width):
        begins = _begins_of_runs(np, owners)
        for begin, end in zip(begins.tolist(), [*begins[1:].tolist(), len(hashes)]):
            hashes[begin:end].sort()
        first = np.ones(len(hashes), dtype=bool)
        np.not_equal(hashes[1:], hashes[:-1], out=first[1:])
        first[begins] = True
        yield owners[first], hashes[first]


def _windows(np: Any, token_lists: "Sequence[Sequence[int]]", width: int) -> "Iterator[tuple[Any, Any]]":
    """Each window of each entry that has tokens, as ``(owners, hashes)`` for many entries at a time. A hash is a sum of the tokens times fixed odd numbers."""
    factors = np.random.Generator(np.random.PCG64(20261229)).integers(0, 2**63, size=width, dtype=np.uint64) * np.uint64(2) + np.uint64(1)
    batch: "list[tuple[int, Any]]" = []
    held = 0
    for index, tokens in enumerate(token_lists):
        if len(tokens):
            batch.append((index, np.frombuffer(tokens, dtype=np.uint32)))
            held += max(len(tokens), width)
        if held > _BATCH_TOKENS:
            yield _hashed(np, batch, factors)
            batch, held = [], 0
    if batch:
        yield _hashed(np, batch, factors)


def _hashed(np: Any, batch: "list[tuple[int, Any]]", factors: Any) -> "tuple[Any, Any]":
    width = len(factors)
    lengths = np.array([max(len(tokens), width) for _, tokens in batch], dtype=np.int64)
    stops = np.cumsum(lengths)
    # A list shorter than a window is one shingle. The numbers begin with 1, so the 0 that it is filled up with is no token.
    joined = np.zeros(int(stops[-1]), dtype=np.uint64)
    for begin, (_, tokens) in zip((stops - lengths).tolist(), batch):
        joined[begin : begin + len(tokens)] = tokens
        joined[begin : begin + len(tokens)] += np.uint64(1)
    hashes = np.zeros(len(joined) - width + 1, dtype=np.uint64)
    for place, factor in enumerate(factors):
        hashes += joined[place : place + len(hashes)] * factor  # overflow is the modulus
    inside = np.ones(len(hashes), dtype=bool)
    for over in range(1, width):  # the windows that reach into the next entry
        inside[stops[:-1] - over] = False
    return np.repeat(np.array([index for index, _ in batch], dtype=np.uint32), lengths - width + 1), hashes[inside]


def _begins_of_runs(np: Any, values: Any) -> Any:
    """Where a new value begins in *values*, in which equal ones stand side by side."""
    return np.flatnonzero(np.concatenate([np.ones(min(1, len(values)), dtype=bool), values[1:] != values[:-1]]))


class _Holders:
    """How many entries hold a shingle at the most, read off two small tables: a collision makes the number too large, never too small."""

    def __init__(self, np: Any, max_holders: int) -> None:
        self._np, self._most = np, max_holders + 1
        self._tables = [np.zeros(2**_TABLE_BITS, dtype=np.uint16 if self._most > 255 else np.uint8) for _ in range(2)]

    def _places(self, shingles: Any) -> "Iterator[tuple[Any, Any]]":
        np = self._np
        yield self._tables[0], (shingles >> np.uint64(64 - _TABLE_BITS)).astype(np.int64)
        yield self._tables[1], ((shingles >> np.uint64(64 - 2 * _TABLE_BITS)) & np.uint64(2**_TABLE_BITS - 1)).astype(np.int64)

    def add(self, owners: Any, shingles: Any) -> None:
        """Count the distinct *shingles* of some entries, one entry at a time: a place that is given twice in one step counts once."""
        begins = _begins_of_runs(self._np, owners).tolist()
        for table, places in self._places(shingles):
            for begin, end in zip(begins, [*begins[1:], len(places)]):
                mine = places[begin:end]
                held = table[mine]
                held += held < self._most
                table[mine] = held

    def of(self, shingles: Any) -> Any:
        first, second = (table[places] for table, places in self._places(shingles))
        return self._np.minimum(first, second)


def _postings(np: Any, token_lists: "Sequence[Sequence[int]]", width: int, max_holders: int, looks: _Holders) -> "tuple[Any, Any]":
    """``(owners, ends)``: the entries that hold each shingle of 2 to *max_holders* entries, one shingle after the other, and where each shingle ends."""
    parts: "list[list[tuple[Any, Any]]]" = [[] for _ in range(_SLICES)]
    generic = _Generic(np, max_holders)
    for owners, shingles in _shingles_of(np, token_lists, width):
        holders = looks.of(shingles)
        generic.add(shingles[holders > max_holders])
        shared = (holders > 1) & (holders <= max_holders)
        _put(np, parts, owners[shared], shingles[shared])
    mistaken = generic.not_so_many()
    if len(mistaken):  # both tables had a collision: these are held by few
        for owners, shingles in _those_among(np, _windows(np, token_lists, width), mistaken):
            _put(np, parts, owners, shingles)
    found: "list[Any]" = []
    counts: "list[Any]" = []
    while parts:
        part = parts.pop()
        if not part:
            continue
        held_by, hashes = (np.concatenate(columns) for columns in zip(*part))
        order = np.argsort(hashes, kind="stable")
        hashes = hashes[order]
        begins = _begins_of_runs(np, hashes)
        count = np.diff(np.append(begins, len(hashes)))
        wanted = (count > 1) & (count <= max_holders)
        found.append(held_by[order][np.repeat(wanted, count)])
        counts.append(count[wanted])
    if not found:
        return np.zeros(0, dtype=np.uint32), np.zeros(1, dtype=np.int64)
    return np.concatenate(found), np.concatenate([[0], np.cumsum(np.concatenate(counts))])


def _those_among(np: Any, windows: "Iterator[tuple[Any, Any]]", wanted: Any) -> "Iterator[tuple[Any, Any]]":
    """The distinct shingles of each entry that are in *wanted*. A table of the first bits passes over nearly all others before anything is sorted."""
    bits = np.uint64(64 - 20)
    begins_like_one = np.zeros(2**20, dtype=bool)
    begins_like_one[(wanted >> bits).astype(np.int64)] = True
    for owners, hashes in windows:
        some = begins_like_one[(hashes >> bits).astype(np.int64)]
        owners, hashes = owners[some], hashes[some]
        some = np.isin(hashes, wanted)
        owners, hashes = owners[some], hashes[some]
        order = np.lexsort((owners, hashes))
        owners, hashes = owners[order], hashes[order]
        first = np.ones(len(hashes), dtype=bool)
        first[1:] = (hashes[1:] != hashes[:-1]) | (owners[1:] != owners[:-1])
        yield owners[first], hashes[first]


def _put(np: Any, parts: "list[list[tuple[Any, Any]]]", owners: Any, shingles: Any) -> None:
    """File the *shingles* with their *owners* under the slices of the hash range that they are in."""
    slices = (shingles >> np.uint64(64 - _SLICE_BITS)).astype(np.uint8)
    order = np.argsort(slices, kind="stable")
    ends = np.cumsum(np.bincount(slices, minlength=len(parts))).tolist()
    owners, shingles = owners[order], shingles[order]
    for part, begin, end in zip(parts, [0, *ends], ends):
        if end > begin:
            part.append((owners[begin:end], shingles[begin:end]))


class _Generic:
    """The exact number of holders of the shingles that look as if very many entries held them. They are few, and each comes up very often."""

    _PENDING = 1_000_000

    def __init__(self, np: Any, max_holders: int) -> None:
        self._np, self._most = np, max_holders
        self._known, self._counts = np.zeros(0, dtype=np.uint64), np.zeros(0, dtype=np.int64)
        self._pending: "list[Any]" = []
        self._held = 0

    def add(self, shingles: Any) -> None:
        self._pending.append(shingles)
        self._held += len(shingles)
        if self._held > self._PENDING:
            self._settle()

    def _settle(self) -> None:
        np = self._np
        new, count = np.unique(np.concatenate([np.zeros(0, dtype=np.uint64), *self._pending]), return_counts=True)
        self._pending, self._held = [], 0
        known, where = np.unique(np.concatenate([self._known, new]), return_inverse=True)
        self._counts = np.bincount(where, weights=np.concatenate([self._counts, count]), minlength=len(known)).astype(np.int64)
        self._known = known

    def not_so_many(self) -> Any:
        """Those that at least two entries hold and no more than the limit, sorted."""
        self._settle()
        return self._known[(self._counts > 1) & (self._counts <= self._most)]


def _sharing(np: Any, sizes: Any, owners: Any, ends: Any, fraction: float) -> "set[tuple[int, int]]":
    """The pairs of entries that share at least *fraction* of the shingles of the smaller one."""
    held = np.bincount(owners, minlength=len(sizes))
    numbers = np.repeat(np.arange(len(ends) - 1, dtype=np.int64), np.diff(ends))[np.argsort(owners, kind="stable")]  # the shingles of each entry, end to end
    stops = np.cumsum(held)
    pairs: "set[tuple[int, int]]" = set()
    for index in np.flatnonzero((sizes > 0) & (held >= np.ceil(fraction * sizes))).tolist():
        size = int(sizes[index])
        mine = numbers[stops[index] - held[index] : stops[index]]
        begins, lengths = ends[mine], ends[mine + 1] - ends[mine]
        # the places of all holders of all these shingles: each run of them counted on from where it begins
        places = np.repeat(begins - np.concatenate([[0], np.cumsum(lengths)[:-1]]), lengths) + np.arange(int(lengths.sum()))
        others, shared = np.unique(owners[places], return_counts=True)
        for other in others[shared >= math.ceil(fraction * size)].tolist():
            # A pair is judged from its smaller side; of two that are the same size, from the first.
            if (int(sizes[other]), other) > (size, index):
                pairs.add((min(index, other), max(index, other)))
    return pairs
