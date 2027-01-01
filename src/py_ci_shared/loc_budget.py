"""Shared harness for the "no file over N LOC" meta-test pattern.

realtime_applications and mlframe each independently wrote a near-identical
~75-line pytest test: walk production ``.py`` files, flag anything over a
line-count ceiling, grandfather pre-existing offenders via a committed
baseline JSON (path -> LOC at capture time) so existing debt doesn't block
adoption, and allow a small per-file growth slack so trivial edits to an
already-oversized file don't trip the gate while a real expansion still
does. This module is that logic, factored out to one place -- mirrors
``code_audit_meta.py``'s exact API shape (lazy imports, a ``--refresh-*``
CLI flag registered via ``register_refresh_option``, ``assert_*`` as the
test body) so a project already using that pattern for code-audit findings
recognizes this one immediately.

Usage (in a consuming repo's test_meta test module,
or an equivalent root-level file for flat-layout repos)::

    from pathlib import Path
    from py_ci_shared.loc_budget import assert_no_new_oversized_file

    def _production_py_files():
        # project-specific: whatever "production .py files" means here
        ...

    def test_no_new_file_over_1k_loc():
        assert_no_new_oversized_file(
            files=_production_py_files(),
            root=Path(__file__).resolve().parents[2],
            baseline_path=Path(__file__).resolve().parent / "_loc_over_1k_baseline.json",
        )

And in the same directory's ``conftest.py`` (or the repo's root
conftest.py)::

    from py_ci_shared.loc_budget import register_refresh_option

    def pytest_addoption(parser):
        register_refresh_option(parser)

Deliberately dependency-light: ``pytest`` is imported LAZILY inside the functions below, matching
``code_audit_meta.py``'s own convention, so importing ``py_ci_shared`` itself never requires it.

A missing baseline FAILS; it is created only by a refresh (``--refresh-loc-budget-baseline``, the
``PY_CI_SHARED_REFRESH=loc-budget`` env var that xdist workers inherit, or ``refresh=True``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional

from ._core.outcome import refreshed_skip
from ._core.visit_cache import call_gate, visit_files
from ._core import (
    BaselineGrowthError,
    SourceReadError,
    dump_json,
    load_json,
    read_source,
    refresh_requested,
    relative_posix,
    write_ratchet,
)
from ._core.refresh import refresh_option_registrar

__all__ = [
    "DEFAULT_GROWTH_SLACK",
    "DEFAULT_LOC_LIMIT",
    "REFRESH_FLAG",
    "assert_no_new_oversized_file",
    "oversized_files",
    "ratchet_problems",
    "register_refresh_option",
    "write_loc_baseline",
]

REFRESH_FLAG = "--refresh-loc-budget-baseline"

DEFAULT_LOC_LIMIT = 1000
DEFAULT_GROWTH_SLACK = 50


register_refresh_option = refresh_option_registrar(REFRESH_FLAG, "LOC-budget baseline JSON (intentional split/shrink)")


def _loc(path: Path) -> int:
    """Lines in *path*, decoded as the interpreter would (BOM stripped). Raises ``SourceReadError`` for a file that
    cannot be read or decoded: a missing or undecodable file is not a zero-line file."""
    text = read_source(path)
    return text.count("\n") + (1 if text and not text.endswith("\n") else 0)


def _measure(files: Iterable[Path], root: Path, limit: int) -> "tuple[dict[str, int], list[str], int]":
    """``(oversized {relpath: loc}, unreadable "relpath: why", files measured)``."""
    paths = [Path(path) for path in files]

    def measure_all() -> "tuple[dict[str, int], list[str], int]":
        out: "dict[str, int]" = {}
        unreadable: "list[str]" = []
        measured = 0

        def visit(path: Path) -> None:
            nonlocal measured
            rel = relative_posix(path, root)
            try:
                lines = _loc(path)
            except SourceReadError as exc:
                unreadable.append(f"{rel}: {exc.message}")
                return
            measured += 1
            if lines > limit:
                out[rel] = lines

        visit_files(paths, visit, root)
        return out, unreadable, measured

    return call_gate(measure_all)


def oversized_files(files: Iterable[Path], root: Path, limit: int = DEFAULT_LOC_LIMIT) -> "dict[str, int]":
    """``{path relative to root: loc}`` for every file over *limit* -- the map a baseline records. Raises
    ``SourceReadError`` on a file that cannot be read."""
    out: "dict[str, int]" = {}
    for p in files:
        n = _loc(Path(p))
        if n > limit:
            out[relative_posix(p, root)] = n
    return out


def write_loc_baseline(path: Path, current: "dict[str, int]", *, grow: Optional[bool] = None, request: Any = None, slack: int = 0) -> None:
    """Write *current* as the baseline, keys sorted, atomically, for a repo's own ``regenerate_baseline`` or a refresh.

    Shrink-only unless growth is allowed (see ``_core.write_ratchet``): a new oversized file, or a ceiling raised by
    more than *slack*, raises ``BaselineGrowthError`` after the removals are written."""
    previous = json.loads(Path(path).read_text(encoding="utf-8-sig")) if Path(path).is_file() else None
    write_ratchet(
        path, current, gate="loc-budget", previous=previous, render=lambda kept: dump_json(dict(sorted(kept.items()))), grow=grow, request=request, slack=slack
    )


def ratchet_problems(
    baseline: "dict[str, int]",
    current: "dict[str, int]",
    *,
    limit: int = DEFAULT_LOC_LIMIT,
    growth_slack: int = DEFAULT_GROWTH_SLACK,
    one_way: bool = True,
) -> "list[str]":
    """Every way the committed baseline and the tree disagree, as reviewer-readable lines.

    A pure function over two ``{relpath: loc}`` maps, so each rule can be exercised on inputs that do not
    exist in any tree. ``one_way`` (the default) makes the ratchet turn in one direction only:

    * a grandfathered file that SHRANK by more than ``growth_slack`` must have its ceiling lowered, or the
      headroom it left gets used -- production_scrapers watched a file carved from 1136 to 1021 lines grow
      back under a ceiling of 1136 + 50 without the gate objecting once (audit 2026-09-05 TEST-7);
    * a grandfathered file that dropped under ``limit`` entirely keeps its old, higher ceiling unless the
      entry FAILS -- it used to print to stderr in a green run, which nobody reads.

    ``one_way=False`` reproduces the original two rules (new file, growth past slack) for a repo that has
    not yet refreshed its baseline.
    """
    problems: "list[str]" = []
    for rel, loc in sorted(current.items()):
        if rel not in baseline:
            problems.append(f"NEW oversized: {rel} ({loc} LOC > {limit})")
        elif loc > baseline[rel] + growth_slack:
            problems.append(f"GREW: {rel} ({baseline[rel]} -> {loc} LOC, slack {growth_slack})")
        elif one_way and loc < baseline[rel] - growth_slack:
            problems.append(f"SHRANK: {rel} ({baseline[rel]} -> {loc} LOC) -- refresh the baseline to lock in the smaller ceiling")
    if one_way:
        drained = sorted(set(baseline) - set(current))
        if drained:
            problems.append(
                f"{len(drained)} grandfathered file(s) dropped under {limit} LOC and still hold their old ceiling -- "
                f"refresh the baseline ({REFRESH_FLAG}):\n    " + "\n    ".join(drained)
            )
    return problems


def assert_no_new_oversized_file(
    files: Iterable[Path],
    root: Path,
    baseline_path: Path,
    limit: int = DEFAULT_LOC_LIMIT,
    growth_slack: int = DEFAULT_GROWTH_SLACK,
    one_way: bool = True,
    *,
    min_files: int = 1,
    refresh: Optional[bool] = None,
    request: Any = None,
    grow: Optional[bool] = None,
) -> None:
    """Fail if any file in ``files`` exceeds ``limit`` lines UNLESS it's
    already in the baseline (grandfathered), or fail if a grandfathered
    file grew by more than ``growth_slack`` lines past its captured size.
    Also fails on a file that cannot be read, on fewer than *min_files* measured files, and on a missing
    baseline. A refresh (*refresh*, the ``--refresh-loc-budget-baseline`` flag via *request* or argv, or
    ``PY_CI_SHARED_REFRESH``) rewrites ``baseline_path`` and ``pytest.skip()``s that run instead of comparing.
    Call this directly as the body of a ``test_*`` function.

    Args:
        files: every production ``.py`` file to consider -- the caller
            decides what "production" means for its own layout (a
            ``src/`` tree, a flat-layout repo root, an exclusion list of
            docs and etc.), this function only applies the LOC policy.
        root: used to compute each file's path RELATIVE to it for the
            baseline keys/messages (so the baseline is portable across
            machines/checkouts, not tied to an absolute path).
        baseline_path: where the baseline JSON lives (and gets written on
            refresh) -- conventionally a sibling ``_loc_over_1k_baseline.json``
            next to the test file.
        limit: LOC ceiling; a file at or under this is never flagged.
        growth_slack: how many lines a grandfathered file may grow before
            it's flagged too -- 0 means any growth at all fails.
        one_way: also fail when a grandfathered file shrank by more than the slack
            or dropped under the limit, so its ceiling follows it down (see
            ``ratchet_problems``). On by default; False keeps the two original rules.
    """
    import pytest

    current, unreadable, measured = _measure(files, root, limit)
    if measured < min_files:
        pytest.fail(f"only {measured} file(s) measured; expected at least {min_files} -- Check the file list, this would check nothing")
    if unreadable:
        pytest.fail(f"{len(unreadable)} file(s) could not be read, so their size is unknown -- Fix them:\n  " + "\n  ".join(unreadable))

    if refresh if refresh is not None else refresh_requested(REFRESH_FLAG, request):
        try:
            write_loc_baseline(baseline_path, current, grow=grow, request=request, slack=growth_slack)
        except BaselineGrowthError as exc:
            pytest.fail(str(exc), pytrace=False)
        refreshed_skip(f"LOC-budget baseline refreshed at {baseline_path.name} ({len(current)} grandfathered file(s))")
    if not baseline_path.is_file():
        pytest.fail(f"LOC-budget baseline {baseline_path} does not exist, so nothing was compared. Create it with {REFRESH_FLAG}")

    baseline: dict[str, int] = load_json(baseline_path)

    problems = ratchet_problems(baseline, current, limit=limit, growth_slack=growth_slack, one_way=one_way)

    if problems:
        pytest.fail(
            f"{len(problems)} module(s) violate the {limit}-LOC budget. Put new "
            f"functionality in a new focused module, or carve via sibling "
            f"re-export. Refresh the baseline only after a real split/shrink:\n  " + "\n  ".join(problems)
        )
