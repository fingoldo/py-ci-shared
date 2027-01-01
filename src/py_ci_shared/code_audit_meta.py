"""Shared harness for the "code-audit baseline" meta-test pattern.

Every consuming repo (glossum_backend_scripts, llm_bench,
realtime_applications, production_scrapers, pyutilz itself, mlframe,
algopacksimple) wired an identical ~90-line pytest test that runs
``py_ci_shared.code_audit.run_all()`` against its own source and gates on a
committed baseline JSON so pre-existing debt doesn't block adoption --
only a NET-NEW finding fails the test. This module is that logic,
factored out to one place so a bug fix or format change lands everywhere
at once instead of needing seven synchronized edits.

Usage (in a consuming repo's test_meta test module,
or an equivalent root-level file for flat-layout repos)::

    from pathlib import Path
    from py_ci_shared.code_audit_meta import assert_no_new_code_audit_findings

    import mypackage

    def test_no_new_code_audit_findings(request):
        assert_no_new_code_audit_findings(
            root=Path(mypackage.__file__).resolve().parent,
            baseline_path=Path(__file__).resolve().parent / "_code_audit_baseline.json",
            exclude_dirs=frozenset({"tests", "docs", "legacy"}),  # repo-specific, on top of the defaults
            request=request,  # xdist-safe --refresh-code-audit-baseline detection
        )

And in the same directory's ``conftest.py`` (or the repo's root conftest.py
if there's only one), register the refresh flag so pytest accepts it::

    from py_ci_shared.code_audit_meta import register_refresh_option

    def pytest_addoption(parser):
        register_refresh_option(parser)

Deliberately dependency-light like the rest of this package: ``pytest`` is
imported LAZILY inside the functions below, not at module level, so importing
``py_ci_shared`` itself never requires it.
"""

from __future__ import annotations
from ._core.outcome import entries_word
from ._core.console import write_text

import logging
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._core.outcome import refreshed_skip
from ._core import BaselineGrowthError, EmptyScanError, dump_json, load_json, refresh_requested, write_ratchet
from ._core.source import text_lines
from ._core.visit_cache import facts_of_files
from ._core.refresh import refresh_option_registrar

if TYPE_CHECKING:
    from .code_audit import Finding

__all__ = ["DEFAULT_EXCLUDE_DIRS", "REFRESH_FLAG", "assert_no_new_code_audit_findings", "register_refresh_option", "repo_consumer_roots"]

log = logging.getLogger(__name__)

REFRESH_FLAG = "--refresh-code-audit-baseline"

# The cache/vcs dirs every consumer needs regardless of its own layout.
# Repo-specific exclusions (tests/, legacy/, research/, ...) are passed in
# by the caller and merged with these, not a replacement for them.
DEFAULT_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        "__pycache__",
        ".git",
        ".venv",
        "venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
    }
)


register_refresh_option = refresh_option_registrar(REFRESH_FLAG, "code-audit baseline JSON")


def _legacy_key(f: "Finding") -> str:
    """The original ``check::file:line`` key. Read-only now; see ``_keys``."""
    return f"{f.check}::{f.file}:{f.line}"


def _snippet_fingerprint(f: "Finding") -> str:
    """Short stable digest of the flagged line's own text.

    A finding with no snippet is fingerprinted from its detail (and function, when the scanner reports one)
    rather than its line number, so it survives relocation like every other key; only a finding with neither
    falls back to the line.
    """
    import hashlib

    snippet = (getattr(f, "snippet", "") or "").strip()
    if not snippet:
        parts = [str(getattr(f, attr, "") or "").strip() for attr in ("detail", "function")]
        if not any(parts):
            return f"line{f.line}"
        return "d" + hashlib.blake2s("\x00".join(parts).encode("utf-8"), digest_size=6).hexdigest()
    return hashlib.blake2s(snippet.encode("utf-8"), digest_size=6).hexdigest()


def _keys(findings: "list[Finding]") -> "list[tuple[Finding, str]]":
    """Pair each finding with a key that does not move when unrelated code does.

    The key used to be ``check::file:line``. That made the baseline a line-number
    ratchet: inserting a comment above a known finding re-reported it as NEW while the
    old key showed up as DRAINED, so a commit that touched nothing relevant produced two
    misleading signals at once. In one glossum session this happened three times in a
    row, once turning 14 pure relocations into "14 findings fixed" -- the failure mode is
    not just noise, it is a false all-clear.

    Keying on a digest of the flagged line's own text instead makes the identity survive
    relocation, and change exactly when the flagged code changes. Repeats of an identical
    snippet in one file (say two identical ``except Exception:`` lines) would otherwise
    collapse into one key and let one of them be fixed unnoticed, so they are numbered in
    line order.
    """
    from collections import Counter

    seen: Counter = Counter()
    out = []
    for f in sorted(findings, key=lambda x: (str(x.check), str(x.file), x.line)):
        base = f"{f.check}::{f.file}::{_snippet_fingerprint(f)}"
        n = seen[base]
        seen[base] += 1
        out.append((f, base if n == 0 else f"{base}#{n}"))
    return out


def _key(f: "Finding") -> str:
    """Single-finding key. Kept for callers that key one finding at a time.

    Prefer ``_keys`` on a whole result set: it is the only way duplicate snippets in one
    file get distinct keys.
    """
    return f"{f.check}::{f.file}::{_snippet_fingerprint(f)}"


_REPO_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg", ".git")
_CONSUMER_DIRS = ("tests", "benchmarks")


def repo_consumer_roots(root: Path) -> list[Path]:
    """The ``tests/`` and ``benchmarks/`` directories of the repo that ``root`` sits in.

    The repo is the nearest ancestor of ``root`` (``root`` included) holding a packaging or VCS marker. A name a
    test or benchmark imports or accesses is live, so these are passed to the code-audit scanners as consumers:
    a re-export only the consumers use is not reported as possibly dead. Empty when no repo marker is found.
    """
    resolved = root.resolve()
    for candidate in (resolved, *resolved.parents):
        if any((candidate / marker).exists() for marker in _REPO_MARKERS):
            return [candidate / name for name in _CONSUMER_DIRS if (candidate / name).is_dir()]
    return []


def _marked_lines(path: Path) -> "dict[int, str]":
    """The lines of a file that name the marker, by their number: in nearly every file none."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        log.warning("cannot read %s to check its audit-exempt markers (%s); the finding stays", path.name, type(exc).__name__)
        return {}
    return {number: line for number, line in enumerate(text_lines(text), 1) if "audit-exempt" in line} if "audit-exempt" in text else {}


def _without_exempted(root: Path, findings: "list[Finding]") -> "list[Finding]":
    """The *findings* whose own line carries no valid ``# audit-exempt: <check> -- <reason>`` marker.

    A reasoned, in-place exemption: the decision lives beside the code it excuses, so it is not a baseline entry
    that can only be carried forward. A finding in an unreadable file stays.
    """
    from .code_audit import is_line_exempt

    names = list(dict.fromkeys(f.file for f in findings))
    marked = dict(zip(names, facts_of_files([root / name for name in names], _marked_lines, root)))
    return [f for f in findings if f.line not in marked[f.file] or not is_line_exempt([marked[f.file][f.line]], 1, f.check)]


def _run_scanners(
    root: Path, checks: list[str] | None, exclude_dirs: frozenset[str], consumer_roots: Iterable[Path] = ()
) -> tuple[list[Finding], dict[str, str]]:
    """Every scanner's findings, and the scanners that raised (name -> error)."""
    from .code_audit import registry

    findings, failed = registry.run_all_checked(root, checks=checks, exclude_dirs=exclude_dirs, consumer_roots=list(consumer_roots))
    return list(findings), dict(failed)


def _check_floor(root: Path, exclude_dirs: frozenset[str], min_files: int) -> None:
    """``EmptyScanError`` when the scanners get fewer than *min_files* files: a moved source folder looked like a clean one, its findings like fixed ones."""
    from .code_audit.registry import python_files

    count = len(python_files(root, exclude_dirs))
    if count < min_files:
        raise EmptyScanError(f"the code audit reads {count} Python file(s) under {root}, expected at least {min_files}: check root and exclude_dirs")


def _refresh_code_audit_baseline(baseline_path: Path, current_keys: set[str], request) -> None:
    """Rewrite ``baseline_path`` to ``current_keys`` and skip the test (a refresh is not a check)."""
    import pytest

    previous = dict.fromkeys(load_json(baseline_path), 1) if baseline_path.exists() else None
    try:
        write_ratchet(
            baseline_path,
            dict.fromkeys(current_keys, 1),
            gate="code-audit",
            previous=previous,
            render=lambda kept: dump_json(sorted(kept)),
            request=request,
        )
    except BaselineGrowthError as exc:
        pytest.fail(str(exc), pytrace=False)
    refreshed_skip(f"code-audit baseline refreshed at {baseline_path.name} " f"({len(current_keys)} existing finding(s))")


_WHOLE = (1, 1)


def _checks_of(part: "tuple[int, int]", checks: "list[str] | None") -> "list[str] | None":
    """The names of the scanners that *part*, ``(number, of how many)``, runs: every so-manyth one of those that run at all."""
    from .code_audit import registry

    number, count = part
    if not 1 <= number <= count:
        raise ValueError(f"part={part!r}: expected (number, count) with 1 <= number <= count, such as (1, 3)")
    return checks if count == 1 else sorted(registry._select_scanners(checks))[number - 1 :: count]


def _entries_of(part: "tuple[int, int]", checks: "list[str] | None", entries: "set[str]") -> "set[str]":
    """Those of the baseline's *entries* that *part* judges. The first part has also the ones that no scanner of this run can report."""
    from .code_audit import registry

    if part == _WHOLE:
        return entries
    everyone, own = set(registry._select_scanners(checks)), set(_checks_of(part, checks) or ())
    scanner = {entry: registry.resolve_check(entry.partition("::")[0]) for entry in entries}
    return {entry for entry in entries if scanner[entry] in own or (part[0] == 1 and scanner[entry] not in everyone)}


def _part_to_run(part: "tuple[int, int]", refresh: bool) -> "tuple[int, int]":
    """*part*, but for a refresh the first one does it all and the others are skipped: the parts share one baseline file."""
    if not refresh or part == _WHOLE:
        return part
    if part[0] > 1:
        refreshed_skip("the code-audit baseline is refreshed by the first part")
    return _WHOLE


def _scanners_run(*_: Any, checks: "list[str] | None" = None, part: "tuple[int, int]" = _WHOLE, **__: Any) -> int:
    """The weight of a call in a shared pass that is split over workers: a scanner takes a little less time than a gate."""
    from .code_audit import registry

    own = _checks_of(part, checks)  # a name that is no scanner is reported by the run, not here
    return max(1, round(0.85 * len(registry._select_scanners(None) if own is None else own)))


def _current_findings(
    root: Path, checks: "list[str] | None", part: "tuple[int, int]", exclude_dirs: frozenset[str], consumer_roots: Iterable[Path]
) -> "list[Finding]":
    """What the scanners of *part* find, without the exempted lines; the test fails when one of them raised."""
    import pytest

    current, failed = _run_scanners(root, _checks_of(part, checks), exclude_dirs, consumer_roots)
    if failed:
        # A scanner that raised has no findings to report, so an empty list from it is not a clean result (audit S-01).
        pytest.fail(
            "code-audit scanners raised, so their findings are unknown:\n  " + "\n  ".join(f"{name}: {err}" for name, err in sorted(failed.items())),
            pytrace=False,
        )
    if part[0] > 1:
        current = [f for f in current if f.check != "unparsable"]  # every part sees such a file, the first one reports it
    return _without_exempted(root, current)


def assert_no_new_code_audit_findings(
    root: Path,
    baseline_path: Path,
    exclude_dirs: frozenset[str] = frozenset(),
    checks: list[str] | None = None,
    request: Any = None,
    fail_on_drained: bool = True,
    consumer_roots: Iterable[Path] | None = None,
    min_files: int = 1,
    part: "tuple[int, int]" = _WHOLE,
) -> None:
    """Run ``py_ci_shared.code_audit.run_all()`` against ``root`` and either
    rewrite ``baseline_path`` (a refresh was requested: ``--refresh-code-audit-baseline``,
    ``--py-ci-refresh=code-audit`` or ``PY_CI_SHARED_REFRESH=code-audit``), or ``pytest.fail()``
    if any finding is NOT already in the baseline. A MISSING baseline fails too: seeding it
    silently would turn a deleted or mistyped baseline into a green, skipped test that also
    writes into the tree during CI. Call this directly as the body of a ``test_*`` function.

    Args:
        root: directory to scan (a package dir, or a repo root for
            flat-layout projects).
        baseline_path: where the baseline JSON lives (and gets written on
            refresh) -- conventionally a sibling ``_code_audit_baseline.json``
            next to the test file.
        exclude_dirs: repo-specific directories to skip, merged with
            ``DEFAULT_EXCLUDE_DIRS`` (cache/vcs dirs every repo needs).
        checks: optional subset of check names to run (``None`` runs every
            registered scanner, the normal case).
        request: the pytest ``request`` fixture, if the caller's test function
            accepts one. Pass it whenever the repo's ``addopts``/CI invocation
            may run under pytest-xdist (``-n``) -- without it, the refresh flag
            is detected via ``sys.argv``, which xdist worker subprocesses don't
            reliably carry (see ``refresh_requested``).
        fail_on_drained: fail when a baseline entry no longer matches a finding.
            A drained entry used to be printed to stderr and left in place, so a
            fixed finding kept its slot and the next one written the same way was
            excused by it; the baseline only ever grew back. ``False`` restores the
            print for a repo mid-migration.
        consumer_roots: trees that only read ``root`` (the repo's ``tests/`` and ``benchmarks/``). A name they
            import or access counts as used by the possibly_dead_import check. ``None`` (the default) derives them
            with :func:`repo_consumer_roots`; ``[]`` disables that.
        min_files: the fewest Python files that ``root`` may hold; with fewer the test fails, also when a refresh was asked for.
        part: ``(number, count)``: run only that share of the scanners and judge only its entries of the baseline. With one test for each of the *count* parts,
            pytest-xdist can give them to different workers. A refresh is done by the first part, which then runs every scanner; the others are skipped.

    A file that cannot be parsed is a finding (check ``unparsable``). A file that git ignores is not read, so a scratch file
    does not make this test red on one machine only.
    """
    import pytest

    merged_exclude = DEFAULT_EXCLUDE_DIRS | exclude_dirs
    _check_floor(root, merged_exclude, min_files)
    if consumer_roots is None:
        consumer_roots = repo_consumer_roots(root)
    _checks_of(part, checks)  # refuses a part that does not exist, before anything is skipped
    refresh = refresh_requested(REFRESH_FLAG, request)
    part = _part_to_run(part, refresh)
    current = _current_findings(root, checks, part, merged_exclude, consumer_roots)
    keyed = _keys(current)
    current_by_key = {k: f for f, k in keyed}
    current_keys = set(current_by_key)

    if refresh:
        _refresh_code_audit_baseline(baseline_path, current_keys, request)
    if not baseline_path.exists():
        pytest.fail(
            f"code-audit baseline {baseline_path} does not exist, so nothing was checked against it "
            f"({len(current_keys)} current finding(s)). Create it deliberately with {REFRESH_FLAG} "
            f"(or PY_CI_SHARED_REFRESH=code-audit) and commit it."
        )

    baseline = _entries_of(part, checks, set(load_json(baseline_path)))

    # Transitional: a baseline written before the key format changed holds
    # ``check::file:line`` entries, which match nothing under the new scheme. Without
    # this, the format change would report every existing finding as NEW and every
    # baseline entry as DRAINED in all seven consuming repos at once. A finding counts
    # as known if EITHER key is present, so an old baseline keeps working until someone
    # refreshes it, and the refresh writes the new format.
    legacy_known = {_legacy_key(f) for f, _ in keyed if _legacy_key(f) in baseline}
    if legacy_known:
        write_text(
            err=True,
            text=f"\n[assert_no_new_code_audit_findings] {baseline_path.name} is in the legacy "
            f"line-numbered key format ({len(legacy_known)} of {len(baseline)} entries matched "
            f"that way). It still gates correctly; refresh it with {REFRESH_FLAG} to move to "
            f"the relocation-proof format.\n",
        )
    new = sorted(k for f, k in keyed if k not in baseline and _legacy_key(f) not in baseline)
    matched_legacy = {_legacy_key(f) for f, k in keyed if k not in baseline and _legacy_key(f) in baseline}
    fixed = sorted(baseline - current_keys - matched_legacy)

    if fixed and fail_on_drained and not new:
        pytest.fail(
            f"{len(fixed)} code-audit baseline {entries_word(len(fixed))} no longer match a finding -- Refresh the baseline with "
            f"{REFRESH_FLAG} so the fixed findings leave it:\n  " + "\n  ".join(fixed[:20]) + (f"\n  ... and {len(fixed) - 20} more" if len(fixed) > 20 else "")
        )
    if fixed:
        write_text(
            err=True,
            text=f"\n[assert_no_new_code_audit_findings] {len(fixed)} finding(s) DRAINED:\n  "
            + "\n  ".join(fixed[:15])
            + (f"\n  ... and {len(fixed) - 15} more" if len(fixed) > 15 else "")
            + f"\n  Refresh: pytest ... {REFRESH_FLAG}\n",
        )

    if new:
        detail_lines = []
        for k in new[:20]:
            f = current_by_key.get(k)
            detail_lines.append(f"{f.check} [{f.severity}] {f.file}:{f.line} -- {f.detail}" if f is not None else k)
        pytest.fail(
            f"{len(new)} new static-analysis finding(s) from py_ci_shared.code_audit "
            f"(see py-ci-shared/src/py_ci_shared/code_audit/ for check descriptions). "
            f"Fix the code, OR if this is a confirmed false positive, refresh the baseline "
            f"after review:\n  " + "\n  ".join(detail_lines) + (f"\n  ... and {len(new) - 20} more" if len(new) > 20 else "")
        )


assert_no_new_code_audit_findings.pass_weight = _scanners_run  # type: ignore[attr-defined]
