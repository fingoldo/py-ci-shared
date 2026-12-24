"""(internal) Run the per-file scanners over the corpus one slice at a time, so the whole corpus is never parsed more than once and never held at once.

A scanner walks every file itself, so a serial run of N scanners parses and indexes the corpus N times unless the parse cache holds all of it (55 times the source in memory: 2 GB for
mlframe's 37 MB). On a host that cannot spare that the cache is dropped as it fills, and each scanner pays the whole parse again: one scanner measured 91 to 104 s of CPU on mlframe whatever
the cache size, the node walk 77 s of it and the parse 47 s. Batching turns that around: the corpus is cut into slices that fit the cache, and EVERY scanner that looks at one file at a time
runs over one slice before the next is parsed, so each file is parsed and walked once for all of them.

Only a scanner whose findings for a file do not depend on any other file can be sliced; :data:`PER_FILE_SCANNERS` names them. A module that the file names
itself may be looked up on the disk (``file_in_tree``): the answer is the same in every slice. ``tests/test_code_audit_batched.py`` checks the source of every
listed scanner (one loop over the files, nothing carried between them) and compares the findings of both ways on a small corpus, where only some of the scanners
fire. A scanner that compares files (duplicate bodies, unused symbols, import cycles) is not listed and runs over the whole corpus as before.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

from .._core.memory import TREE_BYTES_PER_SOURCE_BYTE, parse_cache_budget_bytes
from . import _base
from ._base import Finding, _iter_py_files, clear_parse_cache, pinned_files

logger = logging.getLogger(__name__)

#: Built-in scanners whose result for a file never depends on another file (each is one loop over ``_iter_py_files`` with nothing carried between files,
#: which ``tests/test_code_audit_batched.py`` checks on the source).
PER_FILE_SCANNERS: frozenset[str] = frozenset(
    {
        "additive_epsilon_denominator",
        "asymmetric_except_siblings",
        "asymmetric_resource_guard",
        "async_primitive_reinit_per_call",
        "bare_except",
        "broad_except_swallow",
        "comment_cites_absolute_line",
        "constructor_param_overwritten",
        "count_then_fetch_same_table",
        "credential_shaped_log_arg",
        "dead_endpoint_parameter",
        "default_via_or",
        "deleted_attribute_read_unconditionally",
        "docstring_args_incomplete",
        "docstring_numbers_moved_to_config",
        "duplicate_condition",
        "duplicate_module_docstring",
        "except_skip_masks_call_under_test",
        "hardcoded_absolute_path_in_test",
        "late_binding_closure",
        "llm_call_missing_max_tokens_cap",
        "locals_get_fragile_lookup",
        "locals_globals_as_output",
        "log_only_except",
        "missed_await",
        "missing_network_timeout",
        "mutable_default",
        "mutation_during_iteration",
        "nan_equality",
        "non_neutral_except_fallback",
        "nondiscriminating_test",
        "parameter_aliasing_mutation",
        "partial_guard_across_siblings",
        "readonly_to_numpy_mutation",
        "redundant_test_fit_call",
        "regex_integer_parse_truncation",
        "resource_handle_safety",
        "retry_loop",
        "return_annotation_mismatch",
        "salted_hash_seed",
        "sentinel_cached_as_answer",
        "settings_container_field_needs_nodecode",
        "shielded_resource_release_race",
        "sibling_guard_missing",
        "signature_gated_kwarg_drop",
        "sleep_then_assert",
        "sql_aggregate_before_cast",
        "sql_limit_without_order_by",
        "sql_offset_pagination",
        "sql_selects_unread_column",
        "sql_sibling_missing_time_bound",
        "sync_blocking_in_async",
        "table_header_row_drift",
        "tautological_guard",
        "tautological_is_not_none_only_test",
        "test_asserts_against_production_constant",
        "threshold_below_documented_result",
        "timing_literal_in_call",
        "uncached_constant_cost_probe",
        "unit_suffix_mismatch",
        "unpicklable_resource_state",
        "unreachable_import_fallback",
        "unthrottled_hot_loop_log",
        "vacuous_assertion",
        "vacuous_empty_pattern_match",
        "wall_clock_assertion",
    }
)


def _size_or_zero(path: Path) -> int:
    """Size of *path* in bytes; 0 for a file that vanished or cannot be read, which the scanners skip as well."""
    try:
        return path.stat().st_size
    except OSError:  # best-effort: a size only decides where a slice ends; a file that vanished contributes nothing and the scanners skip it too
        return 0


def batches_of(files: "list[Path]", max_source_bytes: int) -> "list[list[Path]]":
    """*files* (kept in order) cut into consecutive slices of at most *max_source_bytes* of source each; a file larger than that gets a slice of its own."""
    batches: "list[list[Path]]" = []
    current: "list[Path]" = []
    used = 0
    for path in files:
        size = _size_or_zero(path)
        if current and used + size > max_source_bytes:
            batches.append(current)
            current, used = [], 0
        current.append(path)
        used += size
    if current:
        batches.append(current)
    return batches


def slice_source_bytes(budget_bytes: Optional[int]) -> Optional[int]:
    """Source bytes one slice may hold so that its parsed trees fit *budget_bytes* (``None`` or non-positive: no limit, one slice)."""
    if budget_bytes is None or budget_bytes <= 0:
        return None
    return max(1, budget_bytes // TREE_BYTES_PER_SOURCE_BYTE)


_MISSING = object()
#: ``(helper, root, exclude_dirs)`` -> the value of that corpus-wide helper over the WHOLE corpus, while a sliced run that needs it is in progress.
_INDEXES: "dict[tuple[Any, Path, frozenset[str]], Any]" = {}
_COMPUTING_INDEX = False


def corpus_index(merge: "Callable[[Any, Any], Any]") -> "Callable[[Callable[..., Any]], Callable[..., Any]]":
    """Mark ``helper(root, exclude_dirs)`` as a corpus-wide summary a sliced run can compute one slice at a time and combine with *merge*.

    Several scanners first summarise the whole corpus (every defined name, every class attribute) and then walk the files once more with that summary in hand. Sliced, the second walk
    is a loop over a slice but the summary must still cover everything: the run computes it slice by slice (``merge(so_far, this_slice)``, in corpus order, so the result is the one the
    unsliced call returns) and the helper then hands back that value inside the run. Called inside a slice with no such value the helper RAISES: answering from the slice alone would
    report what is missing from the slice as missing from the project."""

    def decorate(fn: "Callable[..., Any]") -> "Callable[..., Any]":
        @functools.wraps(fn)
        def wrapper(root: Path, exclude_dirs: "frozenset[str]", *args: Any, **kwargs: Any) -> Any:
            if not args and not kwargs:
                hit = _INDEXES.get((wrapper, root, exclude_dirs), _MISSING)
                if hit is not _MISSING:
                    return hit
            if _base._PINNED_FILES is not None and not _COMPUTING_INDEX:
                raise RuntimeError(
                    f"{fn.__name__} was called inside a slice of the corpus without its whole-corpus value; list it under INDEXED_SCANNERS in code_audit/registry.py"
                )
            return fn(root, exclude_dirs, *args, **kwargs)

        wrapper.index_inner = fn  # type: ignore[attr-defined]
        wrapper.index_merge = merge  # type: ignore[attr-defined]
        return wrapper

    return decorate


def merge_sets(left: "set[Any]", right: "set[Any]") -> "set[Any]":
    return left | right


def merge_lists(left: "list[Any]", right: "list[Any]") -> "list[Any]":
    return left + right


def merge_max_by_key(left: "dict[Any, int]", right: "dict[Any, int]") -> "dict[Any, int]":
    out = dict(left)
    for key, value in right.items():
        if value > out.get(key, -1):
            out[key] = value
    return out


def merge_tuple(*merges: "Callable[[Any, Any], Any]") -> "Callable[[Any, Any], Any]":
    """A merge for a helper that returns a tuple: element *i* is combined with ``merges[i]``."""

    def merged(left: "tuple[Any, ...]", right: "tuple[Any, ...]") -> "tuple[Any, ...]":
        return tuple(fn(a, b) for fn, a, b in zip(merges, left, right))

    return merged


def _run_names_on_slice(
    names: "list[str]",
    run_one: "Callable[[str], tuple[list[Finding], Optional[str]]]",
    findings: "list[Finding]",
    failed: "dict[str, str]",
) -> None:
    """Run *names* on the files that are pinned now; a scanner that raised is recorded in *failed* and removed from *names* so no later slice runs it."""
    for name in list(names):
        found, error = run_one(name)
        findings.extend(found)
        if error is not None:
            failed[name] = error
            names.remove(name)


def _add_slice_to_indexes(
    helpers: "list[Callable[..., Any]]",
    root: Path,
    exclude_dirs: frozenset[str],
    merged: "dict[Any, Any]",
    errors: "dict[Any, str]",
) -> None:
    """Compute each helper over the files pinned now and fold the value into *merged*; a helper that raised is recorded in *errors* and left out from then on."""
    global _COMPUTING_INDEX
    _COMPUTING_INDEX = True
    try:
        for helper in helpers:
            if helper in errors:
                continue
            try:
                value = helper.index_inner(root, exclude_dirs)  # type: ignore[attr-defined]
            except Exception as exc:  # one helper failing must not stop the others; the scanners that need it are reported failed
                errors[helper] = f"{type(exc).__name__}: {exc}"
                continue
            merged[helper] = value if helper not in merged else helper.index_merge(merged[helper], value)  # type: ignore[attr-defined]
    finally:
        _COMPUTING_INDEX = False


def _distinct_helpers(wanted: "Mapping[str, Sequence[Callable[..., Any]]]") -> "list[Callable[..., Any]]":
    """Every helper any of the scanners in *wanted* needs, once each, in first-use order."""
    helpers: "list[Callable[..., Any]]" = []
    for group in wanted.values():
        helpers.extend(h for h in group if h not in helpers)
    return helpers


def _scanners_with_their_indexes(wanted: "Mapping[str, Sequence[Callable[..., Any]]]", errors: "dict[Any, str]", failed: "dict[str, str]") -> "list[str]":
    """The scanners of *wanted* whose helpers all succeeded; the others are recorded in *failed* with the helper's error."""
    pending = []
    for name, group in wanted.items():
        broken = [errors[h] for h in group if h in errors]
        if broken:
            failed[name] = broken[0]
        else:
            pending.append(name)
    return pending


def run_per_file(
    names: Iterable[str],
    root: Path,
    exclude_dirs: frozenset[str],
    run_one: "Callable[[str], tuple[list[Finding], Optional[str]]]",
    *,
    max_source_bytes: Optional[int] = None,
    indexed: "Optional[Mapping[str, Sequence[Callable[..., Any]]]]" = None,
) -> "tuple[list[Finding], dict[str, str]]":
    """Run each of *names* over the corpus one slice at a time; returns ``(findings, {name: error})`` as the sequential run would.

    *run_one(name)* runs that scanner over whatever ``_iter_py_files(root, exclude_dirs)`` yields, which inside a slice is only the slice. A scanner that raised in one slice is left out of the
    later ones: its findings are unknown anyway. The parse cache is emptied between slices when there is more than one, which is what keeps the memory of the run at one slice.

    *indexed* maps further scanner names to the :func:`corpus_index` helpers they call before their loop. The first pass over the slices runs *names* and computes those helpers; the second runs the
    indexed scanners, whose helpers now answer for the whole corpus. Two passes over the corpus in all, however many scanners there are."""
    plain = list(names)
    wanted = dict(indexed or {})
    findings: "list[Finding]" = []
    failed: "dict[str, str]" = {}
    if not plain and not wanted:
        return findings, failed
    files = list(_iter_py_files(root, exclude_dirs))
    limit = slice_source_bytes(parse_cache_budget_bytes()) if max_source_bytes is None else max_source_bytes
    slices = [files] if limit is None else batches_of(files, limit)
    helpers = _distinct_helpers(wanted)
    merged: "dict[Any, Any]" = {}
    errors: "dict[Any, str]" = {}
    try:
        for part in slices:
            with pinned_files(root, exclude_dirs, part):
                _run_names_on_slice(plain, run_one, findings, failed)
                _add_slice_to_indexes(helpers, root, exclude_dirs, merged, errors)
            if len(slices) > 1:
                clear_parse_cache()
        for helper, value in merged.items():
            _INDEXES[(helper, root, exclude_dirs)] = value
        pending = _scanners_with_their_indexes(wanted, errors, failed)
        if pending:
            for part in slices:
                with pinned_files(root, exclude_dirs, part):
                    _run_names_on_slice(pending, run_one, findings, failed)
                if len(slices) > 1:
                    clear_parse_cache()
    finally:
        for key in [k for k in _INDEXES if k[1] == root and k[2] == exclude_dirs]:
            del _INDEXES[key]
    return findings, failed
