"""Shared check: a finding marked RESOLVED names artefacts that exist.

An audit disposition is a sentence somebody wrote while the fix was still in flight. Nobody
re-walks a 160-row tracker afterwards, so the prose and the tree drift apart silently and the
tracker then reads as coverage. In the 2026-09-02 round eight dispositions across two repositories
recorded RESOLVED while describing changes nobody had made:

* a CI step "removed" that still pointed at a directory which had left the repo months earlier;
* ``permissions: contents: read`` "added to both workflows", present in neither;
* a pre-commit hook that "re-stages only what was already staged" and still ran ``git add -u``;
* size caps "added" to an edge function deployed with JWT verification off;
* ``migration 039`` named by a disposition, with no such file in ``supabase/migrations/``;
* ``tool/check-live-rpc-exists.py`` named by another, which did not exist either.

Every one was found later by a gate. This is the gate that finds them at the source, and it is
cheap: a disposition that claims a file, a script or a migration is making a checkable statement
about the tree, so check it.

What it does NOT try to do is judge whether the fix is correct - only whether the things it names
are there. A disposition that says "the callback upserts" is prose this cannot verify; one that
says ``migration 039`` or ``tool/check-x.py`` is a claim with a filename in it.

Deliberately regex over Markdown, no parser and no dependency. The finding-id and disposition
shapes are passed in, because every project writes its audit files slightly differently.

Usage::

    from py_ci_shared.audit_disposition_parity import assert_dispositions_name_real_artefacts

    def test_resolved_findings_name_things_that_exist():
        assert_dispositions_name_real_artefacts(
            REPO / "audits" / "implemented" / "2026-09-02", REPO
        )
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Union

from ._core import SourceReadError, read_source
from ._core.folders import Listing
from ._core.visit_cache import facts_of_files

__all__ = ["assert_dispositions_name_real_artefacts", "find_unsupported_dispositions", "parse_disposition"]

# `- Disposition: RESOLVED - ...` / `Disposition: PARTIAL - ...`, the Markdown-bold forms ``**Disposition:** RESOLVED. text``
# and ``**Disposition**: Resolved``, any list marker, any case.
_DISPOSITION_RE = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:\*\*|__)?Disposition(?: of this (?:item|report))?\s*(?:\*\*|__)?\s*:\s*(?:\*\*|__)?\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
# Multi-word and variant spellings, normalised to one verdict. Longest first, so PARTIALLY RESOLVED is not read as PARTIALLY.
_VERDICT_ALIASES = {
    "PARTIALLY RESOLVED": "PARTIAL",
    "PARTIALLY FIXED": "PARTIAL",
    "PARTIALLY": "PARTIAL",
    "NOT A DEFECT": "NOT A DEFECT",
    "WON'T FIX": "WON'T FIX",
    "WON\u2019T FIX": "WON'T FIX",
    "WONT FIX": "WON'T FIX",
    "WONTFIX": "WON'T FIX",
    "RESOLVED": "RESOLVED",
    "PARTIAL": "PARTIAL",
    "DEFERRED": "DEFERRED",
    "DOC": "DOC",
    "FIXED": "FIXED",
    "DONE": "DONE",
    "IMPLEMENTED": "IMPLEMENTED",
    "OPEN": "OPEN",
    "REJECTED": "REJECTED",
    "DUPLICATE": "DUPLICATE",
}
_VERDICT_PREFIX_RE = re.compile(
    r"^(?P<verdict>" + "|".join(re.escape(v) for v in sorted(_VERDICT_ALIASES, key=len, reverse=True)) + r")(?![\w'])", re.IGNORECASE
)
_UPPER_VERDICT_RE = re.compile(r"^(?P<verdict>[A-Z][A-Z']*(?: [A-Z][A-Z']*)*)\b")
_SEPARATOR_RE = re.compile(r"^(?:\*\*|__)?\s*(?:[-\u2013\u2014]+|[:.;,])?\s*")
# A backticked token that looks like a repository path: it carries a separator and an extension, and may end in a
# `:line` / `:start-end` reference that is not part of the path.
_BACKTICK_PATH_RE = re.compile(r"`((?:[A-Za-z]:)?[\w./\\\-]*[/\\][\w./\\\-]+\.[\w]{1,6})(?::\d+(?:-\d+)?)?`")
# A bare path written without backticks, which audit prose does constantly.
_BARE_PATH_RE = re.compile(r"(?<![\w`/])((?:lib|tool|test|web|e2e|scripts|deploy|supabase|\.github|\.githooks)/[\w./\-]+\.[\w]{1,6})")
# `migration 039`, `migration 034`, `migrations 034-039`
_MIGRATION_RE = re.compile(r"\bmigrations?\s+(\d{3})(?:\s*[-\u2013]\s*(\d{3}))?", re.IGNORECASE)
# Verdicts that assert something was done. DEFERRED and WON'T FIX assert the opposite.
_ASSERTIVE_VERDICTS = frozenset({"RESOLVED", "PARTIAL", "DOC", "FIXED", "DONE", "IMPLEMENTED"})


def parse_disposition(line: str) -> "tuple[str, str] | None":
    """``(normalised VERDICT, text)`` for a disposition line, or None when the line is not one."""
    match = _DISPOSITION_RE.match(line.strip())
    if not match:
        return None
    rest = match.group("rest")
    known = _VERDICT_PREFIX_RE.match(rest)
    if known:
        verdict = _VERDICT_ALIASES[known.group("verdict").upper()]
        tail = rest[known.end() :]
    else:
        upper = _UPPER_VERDICT_RE.match(rest)
        if not upper:
            return None
        verdict, tail = upper.group("verdict").strip(), rest[upper.end() :]
    return verdict, _SEPARATOR_RE.sub("", tail, count=1)


def _is_outside(path: str) -> bool:
    return path.startswith("/") or re.match(r"^[A-Za-z]:/", path) is not None or ".." in path.split("/")


def _artefacts(text: str) -> set[str]:
    """Paths a disposition claims exist, POSIX-normalised, trailing sentence punctuation removed."""
    found = set(_BACKTICK_PATH_RE.findall(text))
    found.update(_BARE_PATH_RE.findall(text))
    return {p.replace("\\", "/").rstrip(".,;)") for p in found}


def _migration_numbers(text: str) -> set[str]:
    numbers: set[str] = set()
    for start, end in _MIGRATION_RE.findall(text):
        if end:
            lo, hi = sorted((int(start), int(end)))
            numbers.update(f"{n:03d}" for n in range(lo, hi + 1))
        else:
            numbers.add(start)
    return numbers


def _claim_problems(
    where: str, verdict: str, text: str, ignored: set[str], roots: Sequence[Path], migration_prefixes: set[str], migrations_name: str, there: Listing
) -> list[str]:
    """Problems for one assertive disposition at *where* (``file:line``): artefacts and migrations it names that are absent."""
    problems: list[str] = []
    for artefact in sorted(_artefacts(text)):
        if artefact in ignored:
            continue
        if _is_outside(artefact):
            problems.append(
                f"{where}: disposition says {verdict} and names `{artefact}`, which is outside "
                f"the repository, so this check cannot verify it. Name the repository path, or list it in ignore_paths."
            )
            continue
        if any(there.kind(os.fspath(root / artefact)) for root in roots):
            continue
        problems.append(
            f"{where}: disposition says {verdict} and names `{artefact}`, "
            f"which does not exist. Either the change was not made, or the disposition "
            f"names the wrong path."
        )
    for number in sorted(_migration_numbers(text)):
        if number in migration_prefixes:
            continue
        problems.append(f"{where}: disposition says {verdict} and names migration {number}, and no {number}*.sql exists under {migrations_name}/.")
    return problems


# Verdicts that claim a code change, which must cite the test that pins it. ``require_test_citation`` turns the check on.
_TEST_CITED_VERDICTS = frozenset({"FIXED"})
# A test path: a ``tests`` directory path ending in ``.py`` or a bare ``test_*.py`` name. A disposition that claims a fix and names none has left its fix unpinned.
_TEST_PATH_RE = re.compile(r"(?<![\w/])(?:tests?/[\w./\-]+\.py|test_[\w]+\.py)(?![\w])")


def _test_citation_problems(where: str, verdict: str, text: str, roots: Sequence[Path], there: Listing) -> list[str]:
    """Problems for a fix disposition (``require_test_citation``): it must name a test file, and that file must exist."""
    cited = {m.replace("\\", "/") for m in _TEST_PATH_RE.findall(text)}
    if not cited:
        return [
            (
                f"{where}: disposition says {verdict} and names no test file. A fix is only recorded once a regression "
                f"test pins it: cite the test path (tests/...py) in the disposition."
            )
        ]
    if any(there.kind(os.fspath(root / name)) for path in cited for root in roots for name in (path, path.split("/", 1)[-1])):
        return []
    return [f"{where}: disposition says {verdict} and cites test {sorted(cited)[0]!r}, which does not exist under the repository."]


def _dispositions(path: Path) -> "Union[list[tuple[int, str, str]], str]":
    """``(line, verdict, text)`` of every disposition in one audit file, or why the file cannot be read."""
    try:
        lines = read_source(path).splitlines()
    except SourceReadError as exc:  # best-effort: the problem is reported to the caller as a finding
        return exc.message
    return [(lineno, *parsed) for lineno, line in enumerate(lines, start=1) if (parsed := parse_disposition(line)) is not None]


def _file_problems(
    path: Path,
    dispositions: "Union[list[tuple[int, str, str]], str]",
    assertive: set[str],
    ignored: set[str],
    roots: Sequence[Path],
    migration_prefixes: set[str],
    migrations_name: str,
    there: Listing,
    require_test_citation: bool = False,
) -> tuple[list[str], int]:
    """``(problems, dispositions seen)`` for one audit file; an unreadable file is itself a problem."""
    if isinstance(dispositions, str):
        return [f"{path.name}: could not be read, so its dispositions were not checked: {dispositions}"], 0
    problems: list[str] = []
    for lineno, verdict, text in dispositions:
        if verdict in assertive:
            problems.extend(_claim_problems(f"{path.name}:{lineno}", verdict, text, ignored, roots, migration_prefixes, migrations_name, there))
            if require_test_citation and verdict in _TEST_CITED_VERDICTS:
                problems.extend(_test_citation_problems(f"{path.name}:{lineno}", verdict, text, roots, there))
    return problems, len(dispositions)


def find_unsupported_dispositions(
    audit_dir: Path,
    repo_root: Path,
    *,
    migrations_dir: "Path | None" = None,
    ignore_paths: Iterable[str] = (),
    verdicts: Sequence[str] = tuple(sorted(_ASSERTIVE_VERDICTS)),
    search_roots: Sequence[Path] = (),
    require_test_citation: bool = False,
) -> list[str]:
    """Return one problem string per disposition that claims a file or migration which is absent.

    ``search_roots`` are extra directories a named path may be relative to, beyond ``repo_root``: dispositions
    routinely write a path relative to the source package (``training/splitting.py``).

    ``ignore_paths`` lists artefacts a disposition may legitimately name without them existing
    here: a path in another repository, or one a CORRECTION line is quoting precisely because it
    was missing.
    """
    assertive = {_VERDICT_ALIASES.get(v.upper(), v.upper()) for v in verdicts}
    ignored = set(ignore_paths)
    migrations_dir = migrations_dir or (repo_root / "supabase" / "migrations")
    migration_prefixes = {p.name[:3] for p in migrations_dir.glob("*.sql")} if migrations_dir.is_dir() else set()

    files = sorted(audit_dir.glob("*.md")) if audit_dir.is_dir() else []
    if not files:
        return [f"{audit_dir}: no audit files found - this check examined nothing, which reads as a pass."]

    problems: list[str] = []
    # A file whose findings are ALL deferred is normal, while a run where no line matches the
    # disposition shape at all means this check is reading the wrong format and would pass everything.
    seen_any = 0
    there = Listing()
    for path, told in zip(files, facts_of_files(files, _dispositions, audit_dir)):
        file_problems, seen = _file_problems(
            path, told, assertive, ignored, (repo_root, *search_roots), migration_prefixes, migrations_dir.name, there, require_test_citation
        )
        problems.extend(file_problems)
        seen_any += seen
    if seen_any == 0:
        problems.append(
            f"{audit_dir}: no line matched the disposition shape, so this check examined nothing. "
            f"Either the audit format differs from `Disposition: <VERDICT> - ...` or it is "
            f"pointed at the wrong directory."
        )
    return problems


def assert_dispositions_name_real_artefacts(
    audit_dir: Path,
    repo_root: Path,
    *,
    migrations_dir: "Path | None" = None,
    ignore_paths: Iterable[str] = (),
    search_roots: Sequence[Path] = (),
) -> None:
    """Fail when a RESOLVED/PARTIAL disposition names a file or migration that is not there."""
    import pytest

    problems = find_unsupported_dispositions(audit_dir, repo_root, migrations_dir=migrations_dir, ignore_paths=ignore_paths, search_roots=search_roots)
    if problems:
        pytest.fail(f"{len(problems)} disposition(s) claim something that is not in the tree:\n  " + "\n  ".join(problems))
