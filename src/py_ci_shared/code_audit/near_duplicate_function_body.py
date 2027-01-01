"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs.

Shared-gate counterpart: py_ci_shared.drifted_duplicate_functions groups copies by name and signature.
This scanner compares bodies across names, so the two report different pairs.
"""

from __future__ import annotations

import ast
import difflib
import math
import re
import sys
import zlib
from array import array
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from itertools import chain
from pathlib import Path
from typing import NamedTuple, Optional

from .._core.node_index import nodes_of
from .._core.packed import FactLog
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, is_line_exempt, walk_nodes
from ._shingle_pairs import candidate_pairs, numpy_if_installed, renumbered
from .duplicate_function_body import _has_nodes, _rendered_body, _stripped_body

__all__ = ["scan_near_duplicate_function_body"]

# Fuzzy matching a trivial body (a short property getter, a one-line delegate) produces spurious
# high-ratio hits between structurally-unrelated functions purely because there isn't enough text
# for the ratio to discriminate on. Set well above scan_duplicate_function_body's exact-match floor
# of 8: exactness has no such noise floor, similarity does.
_MIN_BODY_NODES = 20

_DEFAULT_MIN_SIMILARITY = 0.99  # overall-similarity threshold: comparable length AND content
_DEFAULT_MIN_CONTAINMENT = 0.98  # subset threshold: the SHORTER body appears ~wholly inside the longer one

# A subset hit must also cover this FRACTION of the LONGER (container) body, by matched tokens. A short helper that matches a small slice of a much
# longer function is a shared idiom (a bounded-call wrapper, a progress loop, a numba/CUDA twin with different numerics), not an inlined copy of
# the helper. Chosen from the measured coverage (matched tokens / container tokens) of every subset hit at the 0.98 containment floor:
#   py-ci-shared src, 13 hits: 0.08 0.12 0.17 0.18 0.27 | 0.38 0.59 0.64 0.66 0.74 0.94 0.94 0.95 (widest gap 0.27 -> 0.38)
#   autopsia (2026-11-16), 62 hits: 25 hits at 0.04-0.28 (the build() splat functions 0.07-0.17, _assignment_log_weight / _hidden_p1_cuda
#   0.22), then 0.33 0.33 0.33 0.35 0.37 0.37 0.39 0.43 0.47 ... (gap 0.28 -> 0.33).
# 0.30 falls in the gap of both corpora. Hits below it were never inlined helpers in either sample; a real inlined helper is a material part of
# the function that absorbed it.
_MIN_SUBSET_COVERAGE = 0.30

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[^\sA-Za-z0-9_]")

# Candidate-generation shingle size, in tokens of the structural AST dump (not source tokens).
# 8 AST-dump tokens is specific enough (node type + field names + a couple of operators/values)
# that two functions sharing one is already a strong signal, not noise.
_SHINGLE_SIZE = 8

# A function pair must share at least this FRACTION of the SHORTER function's own shingle
# count before paying for the exact SequenceMatcher pass. Using min(len_i, len_j) as the
# denominator (not the union, as a Jaccard-style estimate would) matters: it is what makes
# this threshold work for BOTH detection modes below -- for two comparable-length functions it
# approximates their overall similarity, and for a small function embedded in a much larger
# one it approximates CONTAINMENT (the union-based Jaccard alternative was tried and rejected:
# it dilutes a small function's shingles into irrelevance against a much bigger superset's
# total, systematically missing the containment case this scanner exists to catch). A genuine
# >=99%-similar or >=98%-contained pair clears this easily; it exists purely to reject the long
# tail of pairs sharing a couple of shingles by chance (confirmed in the wild: a flat absolute
# count threshold of 2 on a ~2000-function real corpus produced 116830 "candidate" pairs,
# almost all noise, each still paying for a real SequenceMatcher call). This is a
# candidate-generation floor, never a correctness filter -- every pair that passes it still
# goes through the real ratio/containment check.
_MIN_SHARED_SHINGLE_FRACTION = 0.5

# A shingle shared by more functions than this is generic boilerplate (a common control-flow
# shape reproduced independently across many unrelated functions), dropped from the index
# purely to bound candidate-generation work. Keep this MODERATE, not aggressive: too low is a
# correctness bug (confirmed in the wild -- a cap of 25 silently dropped true-positive pairs in
# unrelated production files depending on whether tests/ was scanned alongside them, since
# common test-fixture shingles could push a shared production shingle's count over a too-low
# cap), while too high reintroduces the O(bucket_size^2) blowup the cap exists to prevent (also
# confirmed in the wild at a cap of 250). This is a candidate-generation backstop, not the
# primary noise filter -- `_MIN_SHARED_SHINGLE_FRACTION` above does that job; a shingle common
# enough to hit this cap is common enough that dropping it costs negligible recall on a
# genuine near-duplicate/subset pair, which still shares plenty of other, more specific shingles.
_MAX_POSTING_LIST = 80

# difflib.SequenceMatcher over TOKEN sequences (not raw source) is adversarial for very large
# functions: a structural AST dump is dominated by a small vocabulary of repeated tokens
# ("Name", "Load", "Store", punctuation), so `find_longest_match`'s internal b2j index entries
# grow into long lists precisely for the elements it has to scan most -- confirmed in the wild,
# a handful of candidate pairs among functions of a few thousand tokens each took tens of
# seconds apiece with `autojunk=False` (deliberately off so a real match isn't miscounted as
# junk). A function large enough to hit this cap already has bigger problems a size/complexity
# check should flag directly; treating it as out of scope here trades a small amount of recall
# on enormous functions for a hard bound on worst-case per-pair cost.
_MAX_TOKENS_FOR_EXACT_CHECK = 3000

#: From so many tokens on it pays to load numpy.
_NUMPY_FROM_TOKENS = 1_000_000


def _tokenize(normalized: str) -> tuple[str, ...]:
    """Split a structural AST dump into identifier/punctuation tokens.

    Comparing token LISTS instead of raw characters cuts the sequence length
    difflib.SequenceMatcher has to work over by roughly the average token
    width (~5-8x for typical AST-dump text), which is what makes running it
    over thousands of function bodies tractable at all.
    """
    return tuple(_TOKEN_RE.findall(normalized))


import builtins as _builtins_module

# Builtins/common dunder-protocol method names are excluded from `_called_names`: two unrelated
# functions both calling `range()`/`len()`/`str()`, or both doing `.append()`/`.get()`, share
# nothing meaningful -- crediting that as "delegates to a shared helper" would blind the guard
# entirely (confirmed while adding it: a synthetic pair whose only call was `range(x)` in both
# was wrongly exempted). Only a call to a NAMED, presumably project-defined function/method is
# a genuine signal that both sites funnel through one already-shared implementation.
_BUILTIN_CALL_NAMES = frozenset(dir(_builtins_module)) | {
    "append",
    "extend",
    "update",
    "get",
    "items",
    "keys",
    "values",
    "pop",
    "join",
    "format",
    "split",
    "strip",
    "lower",
    "upper",
    "replace",
    "startswith",
    "endswith",
    "sort",
    "copy",
}


def _called_names(node: "ast.FunctionDef | ast.AsyncFunctionDef") -> set[str]:
    """The simple names of every NON-builtin function/method called anywhere in ``node``'s
    body (``foo(...)`` -> ``"foo"``, ``self.bar(...)``/``obj.bar(...)`` -> ``"bar"``), excluding
    builtins and common dunder-protocol method names (see ``_BUILTIN_CALL_NAMES``)."""
    names: set[str] = set()
    for child in nodes_of(node, ast.Call):
        if not isinstance(child, ast.Call):
            continue
        func = child.func
        name = None
        if isinstance(func, ast.Name):
            name = func.id
        elif isinstance(func, ast.Attribute):
            name = func.attr
        if name and name not in _BUILTIN_CALL_NAMES:
            names.add(name)
    return names


def _delegates_to_shared_helper(sub: "_Entry", sup: "_Entry") -> bool:
    """True if ``sub`` and ``sup`` both call at least one function/method of the SAME name
    somewhere in their own bodies (excluding calls to each other).

    Confirmed false-positive pattern found dogfooding this scanner on pyutilz's own source
    (2026-08-04): thin wrapper functions that both delegate their actual work to one already-
    shared helper (e.g. ``safe_execute``/``safe_execute_values`` both calling
    ``basic_db_execute``, or ``tune_spec``/``retune_all`` both calling ``_run_spec_tuning``)
    necessarily have near-identical short bodies -- that's the INTENDED DRY shape (the logic
    already lives in one place), not "someone inlined a whole helper's logic instead of
    calling it". The subset/containment check exists to catch the OPPOSITE failure mode
    (duplicating a helper's internals instead of importing it), so a shared-callee pair is
    the false-positive case for this specific check, not its target.
    """
    return bool((set(sub.calls) - {sup.name}) & (set(sup.calls) - {sub.name}))


def _is_deprecated_alias_boilerplate(node: "ast.FunctionDef | ast.AsyncFunctionDef") -> bool:
    """True if ``node``'s body calls ``warnings.warn(..., DeprecationWarning, ...)`` (or any
    other ``*Warning`` class) anywhere -- the standard "deprecated alias" shim shape used
    throughout this codebase's legacy PascalCase/Hungarian-notation function names.

    Confirmed false-positive pattern found dogfooding this scanner on pyutilz's own source
    (2026-08-04): ``EnsurePgTableExists``/``ReadTableIntoDic``/``ReadTableIntoDicReversed`` are
    three independent deprecated aliases (for three DIFFERENT modern functions), each just
    ``warnings.warn(...); return <modern_name>(...)``. That boilerplate is deliberately
    reproduced identically across every deprecated alias for consistency -- it isn't one
    alias's logic copy-pasted into another (they don't even delegate to the same callee), it's
    every alias independently following the same documented shim convention.
    """
    for child in nodes_of(node, ast.Call):
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) and child.func.attr == "warn":
            for arg in list(child.args) + [kw.value for kw in child.keywords]:
                if isinstance(arg, ast.Name) and arg.id.endswith("Warning"):
                    return True
    return False


def _is_nested(outer: "_Entry", inner: "_Entry") -> bool:
    """True if ``inner`` is lexically defined somewhere inside ``outer`` (a closure, a decorator factory's builder function, ...), read
    from the two spans: definitions of one file either nest or do not overlap."""
    return outer.path == inner.path and outer.span != inner.span and outer.span[0] <= inner.span[0] and inner.span[1] <= outer.span[1]


def _shingles(tokens: Sequence, k: int = _SHINGLE_SIZE) -> set[int]:
    """The set of hashed overlapping k-token windows in ``tokens`` (or a single hash of the
    whole tuple if it's shorter than ``k``, or empty for an empty tuple)."""
    if len(tokens) < k:
        return {hash(tuple(tokens))} if tokens else set()
    # zip over k offset slices yields the same windows as indexing each one, but the window
    # tuples are built in C instead of one Python-level slice per position.
    return set(map(hash, zip(*(tokens[i:] for i in range(k)))))


_SPLAT_NODES = (ast.List, ast.Tuple, ast.Set, ast.Starred, ast.Name, ast.Attribute, ast.Constant, ast.Load, ast.BinOp, ast.Add, ast.BitOr)


def _is_data_splat_body(body: list) -> bool:
    """True when the body is one ``return``/expression that only assembles module-level data: starred or plain names, attributes and
    literals joined in a list/tuple/set or by ``+``/``|``, with no call. ``return [*ROWS_A, *ROWS_B]`` is structurally identical to
    ``return [*ROWS_C, *ROWS_D]`` while meaning different data, so token similarity says nothing about copy-paste there."""
    if len(body) != 1 or not isinstance(body[0], (ast.Return, ast.Expr)) or body[0].value is None:
        return False
    value = body[0].value
    nodes = list(walk_nodes(value))
    return any(isinstance(n, ast.Name) for n in nodes) and all(isinstance(n, _SPLAT_NODES) for n in nodes)


class _Entry(NamedTuple):
    """What comparing and reporting one function needs. It holds no AST node, so the file's tree can be released
    before the next file is read."""

    path: Path
    name: str
    lineno: int
    span: tuple[tuple[int, int], tuple[int, int]]
    calls: tuple[str, ...]
    is_alias_shim: bool
    packed: bytes  # the numbers of its tokens: mlframe's 24,326 bodies have 27 million of them, and they are held until the last file was read
    size: int  # how many tokens there are
    line: str  # the text of the line ``lineno``, which a finding quotes

    @property
    def tokens(self) -> "array[int]":
        """The numbers of the tokens, unpacked anew on every reading."""
        out = array("I")
        out.frombytes(zlib.decompress(self.packed))
        return out


class _TokenLists(Sequence):  # type: ignore[type-arg]
    """The tokens of each entry, one of them unpacked at a time."""

    def __init__(self, entries: "list[_Entry]") -> None:
        self._entries = entries

    def __len__(self) -> int:
        return len(self._entries)

    def __getitem__(self, index: int) -> "array[int]":  # type: ignore[override]
        return self._entries[index].tokens

    def __iter__(self) -> "Iterator[array[int]]":
        return (entry.tokens for entry in self._entries)


def _collect_entries(
    root: Path,
    exclude_dirs: frozenset[str],
    min_nodes: int,
) -> list[_Entry]:
    """Return an entry for every non-dunder function whose body is large enough to compare and not too long for it. Equal tokens get equal numbers across all entries."""
    #: For each file its tokens and its entries, whose numbers are places in that list: what a file gives must not depend on the files before it.
    of_files: "FactLog[tuple[list[str], list[_Entry]]]" = FactLog()

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        entries: list[_Entry] = []
        token_ids, src_lines = _numbering(), _read_src_lines(py)
        for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
            if node.name.startswith("__") and node.name.endswith("__"):
                continue
            body = _stripped_body(node)
            if not _has_nodes(body, min_nodes) or _is_data_splat_body(body):
                continue
            tokens = array("I", map(token_ids.__getitem__, _tokenize(_rendered_body(tree, node, body))))
            if not tokens or len(tokens) > _MAX_TOKENS_FOR_EXACT_CHECK:
                continue  # one that is too long is never compared, and on mlframe those held a quarter of all tokens
            span = ((node.lineno, node.col_offset), (node.end_lineno or node.lineno, node.end_col_offset or node.col_offset))
            calls = tuple(_called_names(node))
            is_shim, line = _is_deprecated_alias_boilerplate(node), _line_text(src_lines, node.lineno)
            entries.append(_Entry(py, node.name, node.lineno, span, calls, is_shim, zlib.compress(tokens, 1), len(tokens), line))
        if entries:
            of_files.append((list(token_ids), entries))

    each_py_file(root, exclude_dirs, visit)
    return _with_common_numbers(of_files)


def _with_common_numbers(of_files: "FactLog[tuple[list[str], list[_Entry]]]") -> list[_Entry]:
    """The entries of all files, whose tokens were numbered file by file."""
    all_ids = _numbering()
    found: list[_Entry] = []
    size = 0
    np = None
    for spelled, entries in of_files:
        number_of = array("I", map(all_ids.__getitem__, spelled))
        for entry in entries:
            tokens = renumbered(np, number_of, entry.tokens)
            found.append(entry._replace(calls=tuple(map(sys.intern, entry.calls)), packed=zlib.compress(tokens, 1)))
            size += entry.size
        if np is None and size >= _NUMPY_FROM_TOKENS:
            np = numpy_if_installed()
    return found


def _numbering() -> "defaultdict[str, int]":
    """A dictionary that gives each new key the next number."""
    numbers: "defaultdict[str, int]" = defaultdict()
    numbers.default_factory = numbers.__len__
    return numbers


def _candidate_pairs_all_postings(token_lists: Sequence[Sequence]) -> set[tuple[int, int]]:
    """The reference candidate generator: count every shared shingle of every entry (kept as the oracle ``_candidate_pairs`` must equal)."""
    shingle_index: dict[int, list[int]] = defaultdict(list)
    entry_shingles: list[set[int]] = []
    for idx, tokens in enumerate(token_lists):
        sh = _shingles(tokens)
        entry_shingles.append(sh)
        for h in sh:
            shingle_index[h].append(idx)

    generic_shingles = {h for h, postings in shingle_index.items() if len(postings) > _MAX_POSTING_LIST}
    for h in generic_shingles:
        del shingle_index[h]

    candidate_pairs: set[tuple[int, int]] = set()
    for idx, sh in enumerate(entry_shingles):
        if not sh:
            continue
        # Counter.update over a flat chain counts in C; the self-match is dropped afterwards.
        shared_counts = Counter(chain.from_iterable(shingle_index.get(h, ()) for h in sh))
        shared_counts.pop(idx, None)
        for other, count in shared_counts.items():
            threshold = _MIN_SHARED_SHINGLE_FRACTION * min(len(sh), len(entry_shingles[other]))
            if count >= threshold:
                candidate_pairs.add((idx, other) if idx < other else (other, idx))
    return candidate_pairs


# The shingles are indexed one slice of the hash range at a time, so only one slice exists as Python objects.
_HASH_SLICES = 32
_SLICE_STARTS = [-(2**63) + n * (2**64 // _HASH_SLICES) for n in range(1, _HASH_SLICES)]


class _Postings:
    """For each numbered shingle the entries that hold it, end to end in one array: an array object for each of a million shingles takes 100 MB."""

    def __init__(self) -> None:
        self._entries = array("I")
        self._ends = array("I", [0])

    def __len__(self) -> int:
        return len(self._ends) - 1

    def __getitem__(self, shingle: int) -> "array[int]":
        return self._entries[self._ends[shingle] : self._ends[shingle + 1]]

    def append(self, held_by: "list[int]") -> None:
        """Give the next number to the shingle that the entries *held_by* hold."""
        self._entries.extend(held_by)
        self._ends.append(len(self._entries))

    def holders(self, shingle: int) -> int:
        """How many entries hold it."""
        return self._ends[shingle + 1] - self._ends[shingle]


_MARKS = 2**25


def _most_holders(token_lists: Sequence[Sequence]) -> bytearray:
    """A table that says at ``shingle % _MARKS`` how many entries hold the shingle at the most, up to one more than ``_MAX_POSTING_LIST``.

    Collisions make a number too large and never too small. Three quarters of what the entries hold is generic, and the index would need 12 bytes for each."""
    marks = bytearray(_MARKS)
    last_bits = (_MARKS - 1).__and__  # ``shingle % _MARKS`` for a power of two, called from C
    for tokens in token_lists:
        for place in map(last_bits, _shingles(tokens)):
            if marks[place] <= _MAX_POSTING_LIST:
                marks[place] += 1
    return marks


def _rare_shingles(token_lists: Sequence[Sequence]) -> "tuple[list[int], list[tuple[array[int], array[int]]], list[list[int]]]":
    """The count of all distinct shingles of each entry, and the shingles that are not generic with their holders: most as ``(shingles, entries)`` for each
    slice of the hash range, those that looked generic at first as finished lists of holders."""
    most = _most_holders(token_lists)
    many: dict[int, Optional[list[int]]] = {}  # the holders of a shingle that looks generic; None once it is
    sizes: list[int] = []
    slices = [(array("q"), array("I")) for _ in range(_HASH_SLICES)]
    for idx, tokens in enumerate(token_lists):
        shingles = _shingles(tokens)
        sizes.append(len(shingles))
        shared: list[int] = []
        for shingle in shingles:
            holders = most[shingle % _MARKS]
            if holders < 2:
                continue
            if holders <= _MAX_POSTING_LIST:
                shared.append(shingle)
            elif (known := many.setdefault(shingle, [])) is not None:
                known.append(idx)
                if len(known) > _MAX_POSTING_LIST:
                    many[shingle] = None
        ordered = array("q", sorted(shared))
        cuts = [0, *(bisect_left(ordered, start) for start in _SLICE_STARTS), len(ordered)]
        for (hashes, owners), begin, end in zip(slices, cuts, cuts[1:]):
            hashes.extend(ordered[begin:end])
            owners.extend(array("I", [idx]) * (end - begin))
    return sizes, slices, [held_by for held_by in many.values() if held_by is not None]


def _shared_shingles(token_lists: Sequence[Sequence]) -> tuple[list[int], list["array[int]"], _Postings]:
    """Number the shingles that can make a pair: held by at least two entries and by at most ``_MAX_POSTING_LIST``.

    Returns the count of all distinct shingles of each entry, the numbered shingles of each entry, and the entries holding each numbered
    shingle. Most shingles occur in one function only; they never reach the result, which is what keeps it small.
    """
    sizes, slices, groups = _rare_shingles(token_lists)
    kept = [array("I") for _ in sizes]
    postings = _Postings()
    while True:
        for held_by in groups:
            if len(held_by) > 1:
                for idx in held_by:
                    kept[idx].append(len(postings))
                postings.append(held_by)
        if not slices:
            return sizes, kept, postings
        hashes, owners = slices.pop()
        holders: dict[int, list[int]] = {}
        repeated = {h for h, count in Counter(hashes).items() if 2 <= count <= _MAX_POSTING_LIST}
        for h, idx in zip(hashes, owners):
            if h in repeated:
                holders.setdefault(h, []).append(idx)
        groups = list(holders.values())


def _candidate_pairs(token_lists: Sequence[Sequence]) -> set[tuple[int, int]]:
    """Return index pairs of entries that share enough shingles to be worth an exact comparison.

    Same pairs as :func:`_candidate_pairs_all_postings`, without counting every posting of every shingle. A pair qualifies when its shared
    (non-generic) shingles reach ``fraction * min(len)`` of the SMALLER entry, so each pair is looked at once, from its smaller side, and that side
    only has to follow a prefix of its rarest shingles: if it needs ``need`` shared ones out of ``m``, any qualifying partner holds at least one of
    any ``m - need + 1`` of them (pigeonhole). The partners found that way get their exact shared count from a set intersection.
    """
    sizes, kept, postings = _shared_shingles(token_lists)
    candidate_pairs: set[tuple[int, int]] = set()
    for idx, size in enumerate(sizes):
        need = math.ceil(_MIN_SHARED_SHINGLE_FRACTION * size)
        if not size or len(kept[idx]) < need:
            continue
        mine = set(kept[idx])
        for other in _partners(kept[idx], need, postings):
            # (size, index): a pair is visited from the side that sorts first, which is also the side whose size is the min.
            if (sizes[other], other) > (size, idx) and len(mine.intersection(kept[other])) >= need:
                candidate_pairs.add((idx, other) if idx < other else (other, idx))
    return candidate_pairs


def _pairs_to_compare(entries: "list[_Entry]") -> set[tuple[int, int]]:
    """:func:`_candidate_pairs`, by way of numpy for a large repository where it is installed: the same pairs."""
    token_lists = _TokenLists(entries)
    np = numpy_if_installed() if sum(entry.size for entry in entries) >= _NUMPY_FROM_TOKENS else None
    if np is None:
        return _candidate_pairs(token_lists)
    return candidate_pairs(np, token_lists, width=_SHINGLE_SIZE, fraction=_MIN_SHARED_SHINGLE_FRACTION, max_holders=_MAX_POSTING_LIST)


def _partners(mine: "array[int]", need: int, postings: _Postings) -> set[int]:
    """Entries holding at least one of the ``len(mine) - need + 1`` rarest shingles of ``mine`` (pigeonhole prefix)."""
    rare_first = sorted(mine, key=postings.holders)
    partners: set[int] = set()
    for shingle in rare_first[: len(mine) - need + 1]:
        partners.update(postings[shingle])
    return partners


def _near_duplicate_finding(root: Path, first: _Entry, second: _Entry, ratio: float) -> Optional[Finding]:
    """Build the near-duplicate finding for two similarly sized bodies, or None for a deprecated-alias shim pair."""
    if first.is_alias_shim and second.is_alias_shim:
        return None  # both are independent deprecated-alias shims -- see docstring
    if is_line_exempt([second.line], 1, "near_duplicate_function_body"):
        return None
    return Finding(
        check="near_duplicate_function_body",
        severity="Low",
        file=_rel(second.path, root),
        line=second.lineno,
        snippet=second.line,
        detail=(
            f"def {second.name}(...) is {ratio:.0%} structurally similar to "
            f"{_rel(first.path, root)}:{first.lineno} (def {first.name}) -- likely copy-paste that "
            "then drifted; consider unifying into one shared function, or confirm "
            "these are genuinely independent implementations that happen to look alike."
        ),
    )


def _subset_finding(root: Path, first: _Entry, second: _Entry, containment: float, coverage: float) -> Optional[Finding]:
    """Build the subset finding when the shorter body sits verbatim inside the longer one, or None for a suppressed pair.

    ``coverage`` is the share of the longer body the match accounts for; below ``_MIN_SUBSET_COVERAGE`` the hit is a shared idiom. The
    finding sits on the container's ``def`` line and honours ``# audit-exempt: duplicate_function_body_subset -- <reason>`` there."""
    if coverage < _MIN_SUBSET_COVERAGE:
        return None
    # Whichever body is SHORTER is the one (near-)wholly embedded in the longer one.
    sub, sup = (first, second) if first.size <= second.size else (second, first)
    if is_line_exempt([sup.line], 1, "duplicate_function_body_subset"):
        return None
    if _delegates_to_shared_helper(sub, sup):
        return None  # both funnel through one already-shared helper -- see docstring
    if sub.is_alias_shim and sup.is_alias_shim:
        return None  # both are independent deprecated-alias shims -- see docstring

    return Finding(
        check="duplicate_function_body_subset",
        severity="Low",
        file=_rel(sup.path, root),
        line=sup.lineno,
        snippet=sup.line,
        detail=(
            f"def {sup.name}(...) contains {containment:.0%} of "
            f"{_rel(sub.path, root)}:{sub.lineno} (def {sub.name})'s body verbatim -- "
            "looks like that helper's whole logic was inlined here instead of called; "
            "consider extracting the shared part into one function both use."
        ),
    )


def _longest_common(one: "array[int]", other: "array[int]") -> int:
    """How many tokens the longest common subsequence has, one number of ``len(one)`` bits per step (Hyyrö 2004): blocks that the matcher finds in this order make
    a common subsequence, so it never matches more."""
    places: dict[int, int] = {}
    for place, token in enumerate(one):
        places[token] = places.get(token, 0) | 1 << place
    every = free = (1 << len(one)) - 1
    for token in other:
        hit = free & places.get(token, 0)
        if hit:
            free = (free + hit | free - hit) & every
    return len(one) - bin(free).count("1")


def _could_match(one: "array[int]", other: "array[int]", min_similarity: float, min_containment: float) -> bool:
    """Whether the pair can reach a threshold at all: three limits of what the matcher can find, the cheapest first. It is many times dearer than any of them."""
    shorter, longer = sorted((len(one), len(other)))
    for most in (lambda: shorter, lambda: sum((Counter(one) & Counter(other)).values()), lambda: _longest_common(one, other)):
        matched = most()
        if 2.0 * matched / (shorter + longer) < min_similarity and (matched / shorter < min_containment or matched / longer < _MIN_SUBSET_COVERAGE):
            return False
    return True


def _pair_finding(
    root: Path,
    first: _Entry,
    second: _Entry,
    min_similarity: float,
    min_containment: float,
) -> Optional[Finding]:
    """Compare one candidate pair and return its near-duplicate or subset finding, or None when it is not reported."""
    longer_len = max(first.size, second.size)
    if _is_nested(first, second) or _is_nested(second, first):
        # A nested def is trivially "contained" in its enclosing function's AST -- that's
        # not copy-paste, it's just lexical scope. Confirmed in the wild: this was the
        # dominant false-positive source before the check existed (e.g. a closure factory
        # whose inner builder function got reported as "inlining" the outer function).
        return None

    one, other = first.tokens, second.tokens
    if one == other:
        return None  # exact duplicate: scan_duplicate_function_body's job, not ours
    if not _could_match(one, other, min_similarity, min_containment):
        return None
    matcher = difflib.SequenceMatcher(None, one, other, autojunk=False)
    ratio = matcher.ratio()
    matched = sum(block.size for block in matcher.get_matching_blocks())
    containment = matched / min(first.size, second.size)
    if ratio >= min_similarity:
        return _near_duplicate_finding(root, first, second, ratio)
    if containment >= min_containment:
        return _subset_finding(root, first, second, containment, matched / longer_len)
    return None


def scan_near_duplicate_function_body(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
    min_nodes: int = _MIN_BODY_NODES,
    min_similarity: float = _DEFAULT_MIN_SIMILARITY,
    min_containment: float = _DEFAULT_MIN_CONTAINMENT,
) -> list[Finding]:
    """Find functions/methods whose bodies are NEARLY (but not exactly) identical, in
    either of two shapes:

    1. **Near-duplicate** (``Finding.check == "near_duplicate_function_body"``): two bodies
       of comparable length whose overall ``difflib.SequenceMatcher`` ratio over the
       structural AST-dump tokens (the same normalization ``scan_duplicate_function_body``
       uses for its exact-match check) is ``>= min_similarity``. Catches a copy-paste that
       then drifted by one renamed variable, one changed constant, or one extra guard clause.

    2. **Subset** (``Finding.check == "duplicate_function_body_subset"``): the SHORTER of two
       bodies appears ~wholly (``>= min_containment`` of its tokens, by matched-block length)
       inside the LONGER one, regardless of how much extra code the longer one has around it.
       A plain overall-similarity ratio would miss this: ratio normalizes by the COMBINED
       length of both sequences, so a 20-node helper fully duplicated inside a 200-node
       function scores a low overall ratio despite being a complete, verbatim copy. Catches
       "someone inlined a whole existing helper's logic instead of calling it."

    Both exclude EXACT matches (``scan_duplicate_function_body``'s job) and dunder methods
    (legitimate protocol-shape convergence, not drift). Candidate pairs are found via a
    token-shingle inverted index rather than an all-pairs sweep -- comparing every function to
    every other function directly is O(n^2) exact-match calls over already-large token
    sequences, intractable past a few hundred functions; see the module-level comments on
    ``_MIN_SHARED_SHINGLE_FRACTION``, ``_MAX_POSTING_LIST``, and ``_MAX_TOKENS_FOR_EXACT_CHECK``
    for how candidate generation stays both fast and correct across different ``exclude_dirs``.

    ``min_nodes`` guards against fuzzy-matching trivial bodies: a reasonable minimum length
    is what makes a high similarity/containment score a meaningful signal instead of two
    unrelated one-liners (or one tiny helper embedded in countless unrelated functions)
    coincidentally looking alike.

    Severity: Low for both shapes -- unlike an exact duplicate, either might be two
    independently evolved implementations that happen to still look alike, or a deliberate
    inlining; a human should judge whether to unify before acting on this.

    Known limitation: candidate generation is a bounded heuristic (see ``_MAX_POSTING_LIST``),
    so which pairs get reported can shift slightly depending on what ELSE is in the scanned
    tree -- confirmed in the wild, scanning a large test suite alongside production code can
    push a shared-but-informative shingle's global count over the cap and drop a production
    pair that a narrower scan would have found. This project's own convention (see
    ``test_code_audit_baseline.py``) is to exclude ``tests/`` from this class of scanner for
    exactly this reason; a fully cap-free, always-consistent scan would need true O(n^2)
    exact comparison, which is intractable at real-codebase scale (see the same constant's
    comment for the concrete blowups measured without it).
    """
    entries = _collect_entries(root, exclude_dirs, min_nodes)
    findings: list[Finding] = []
    for i, j in sorted(_pairs_to_compare(entries)):
        finding = _pair_finding(root, entries[i], entries[j], min_similarity, min_containment)
        if finding is not None:
            findings.append(finding)
    return findings
