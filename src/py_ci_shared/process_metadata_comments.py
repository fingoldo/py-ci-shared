"""Comments and message descriptions carry no review dates, no numbers of audit findings and no note of who reported what.

A comment says what the code does and why.

One Flutter app carried 1272 lines of that kind in 391 files: ``// (2026-08-23 state audit, finding 1)`` behind a reason
that was useful without it. The reader has to read past them, the next round makes them stale, and the version history and
the audit reports hold all of it already.

Read are ``#`` and ``//`` comments (whole lines and the ones behind code), Python docstrings, and the ``description`` of a
message in an ``.arb`` catalogue. Reported in them:

* a calendar date (``2026-08-21`` without the backticks). **A date that is data stands in backticks or quotes**; one that is a part of
  a path, a file name, a URL or a timestamp is data as well;
* the number of a finding of this repository's own audits: the numbers are read from the headings and the first table cells
  of the Markdown files under every folder named ``audits`` (``## SEC-17 - P2 - ...``), so another product's ``ABC-12`` is no finding;
* who reported it: ``owner report``, ``user feedback``, ``audit finding 4``, ``review round 3``.

Not read: Markdown, everything under an ``audits`` folder, and generated Dart and protobuf files. An existing repository
starts with a baseline: an entry is one date, number or phrase in one file, so re-wrapping a comment does not change it.

Usage in a consumer's meta test::

    from py_ci_shared.process_metadata_comments import assert_process_metadata_comments

    def test_process_metadata_comments():
        assert_process_metadata_comments(REPO_ROOT, baseline_path=BASELINES / "process_metadata_comments.txt")
"""

from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Optional, Union

from ._core.corpus import one_path
from ._core import (
    Finding,
    ParsedFile,
    ScanResult,
    SourceError,
    SourceProblem,
    iter_files,
    parse_source,
    read_text_if_not_binary,
    relative_posix,
)
from ._core.source import read_named_text, text_lines
from ._gate_run import enforce_findings
from .comment_repo_paths import _EMPTY_TREE, _EXCLUDE, _PATTERNS, DEFAULT_ROOTS, _markers
from .phantom_code_references import python_comment_lines

__all__ = ["REFRESH_FLAG", "RULE", "assert_process_metadata_comments", "find_process_metadata_comments"]

RULE = "process-metadata-comment"
GATE = "process_metadata_comments"
REFRESH_FLAG = "--refresh-process-metadata-comments-baseline"
_GENERATED = re.compile(r"\.(?:g|gr|freezed|mocks|config)\.dart$|(?:^|/)app_localizations(?:_\w+)?\.dart$|_pb2(?:_grpc)?\.pyi?$")
# Data by its own spelling: a code span, a quoted text, a URL.
_DATA = re.compile(r"`[^`]*`|\"[^\"]*\"|(?<!\w)'[^']*'(?!\w)|«[^»]*»|\w+://\S+")
# The quotes around a docstring make no quoted text of its first and last line.
_DOCSTRING_QUOTES = re.compile(r'"""|\'\'\'')
# The characters around it make a date a part of a path, a file name or a timestamp.
_DATE = re.compile(r"(?<![\w/.\-])20\d\d-(?:0[1-9]|1[0-2])-[0-3]\d(?![\w/]|[-.]\w)")
_ID = r"[A-Z][A-Z0-9]*-\d{1,3}[a-z]?|\d{1,3}-[A-Z]{1,2}\d{1,3}"
_WHO = re.compile(
    r"\bowner(?:'s)? (?:report|review|feedback|screenshot|correction|complaint)\b"
    r"|\buser(?:'s)? (?:feedback|correction|complaint)\b"
    rf"|\b(?:audit|review) (?:finding|row|item|round|wave) (?:{_ID}|#?[a-z]{{0,4}}\d+)",
    re.IGNORECASE,
)
_DECLARED_ID = re.compile(rf"^(?:#{{1,6}}\s+|\|\s*)[*`]*({_ID})[*`]*\s*(?:[-:|.(–—]|$)", re.MULTILINE)
_ANY_ID = re.compile(rf"(?<![\w/.\-])(?:{_ID})(?![\w/]|[-.]\w)")
# Names of standards and models that are spelled like a finding.
_NOT_A_FINDING = re.compile(r"^(?:UTF|UCS|ISO|SHA|MD|CP|RFC|PEP|ICD|CVE|CWE|WCAG|HTTP|TLS|COVID|GPT|PY|T|X)-")
_DESCRIPTION = re.compile(r'"description"\s*:\s*("(?:[^"\\]|\\.)*")')


def _declared_ids(repo_root: Path, use_git: Optional[bool]) -> frozenset[str]:
    """The numbers of the findings that the audit reports of this repository declare."""
    out: set[str] = set()
    for path in iter_files(repo_root, ("*.md",), exclude=_EXCLUDE, use_git=use_git):
        if "audits" in Path(relative_posix(path, repo_root)).parts[:-1]:
            out.update(_DECLARED_ID.findall(read_text_if_not_binary(path) or ""))
    return frozenset(i for i in out if not _NOT_A_FINDING.match(i))


def _behind_code(line: str, marker: str) -> str:
    """The comment behind the code of *line*, or ``""``: the marker counts after white space and outside a quoted text."""
    at = line.find(marker)
    while at > 0:
        head = line[:at]
        if head[-1].isspace() and head.count("'") % 2 == 0 and head.count('"') % 2 == 0:
            return line[at:]
        at = line.find(marker, at + 1)
    return ""


def _comments(path: Path, rel: str, source: str) -> list[tuple[int, str]]:
    if path.suffix == ".arb":
        lines = enumerate(text_lines(source), start=1)
        return [(n, json.loads(m)) for n, line in lines for m in _DESCRIPTION.findall(line)]
    markers = _markers(path, rel, source, DEFAULT_ROOTS)
    if markers is None:
        return []
    out: list[tuple[int, str]] = []
    for lineno, line in enumerate(text_lines(source), start=1):
        stripped = line.lstrip()
        text = stripped if stripped.startswith(markers) else _behind_code(line, markers[0])
        if text and not text.startswith("#!"):
            out.append((lineno, text))
    return out


def _notes_in(text: str, ids: frozenset[str]) -> list[tuple[str, str]]:
    """``(token, what it is)`` of every process note in one comment line."""
    bare = _DATA.sub(lambda m: " " * len(m.group(0)), _DOCSTRING_QUOTES.sub("   ", text))
    out = [(m.group(0), "the date {} (a date that is data stands in backticks)") for m in _DATE.finditer(bare)]
    out += [(m.group(0), "{}, a finding of this repository's audits") for m in _ANY_ID.finditer(bare) if m.group(0) in ids]
    out += [(" ".join(m.group(0).split()), "{!r}") for m in _WHO.finditer(bare)]
    return [(token, what.format(token)) for token, what in out]


def _scan(repo_root: Path, files: Optional[Iterable[Path]], skip: Sequence[str], use_git: Optional[bool]) -> tuple[list[Finding], ScanResult]:
    patterns = (*_PATTERNS, "*.arb", *(f"{r}/*" for r in DEFAULT_ROOTS))
    paths = [one_path(p) for p in files] if files is not None else iter_files(repo_root, patterns, exclude=_EXCLUDE, use_git=use_git)
    ids = _declared_ids(repo_root, use_git)
    scan = ScanResult(root=repo_root, min_files=0)
    findings: list[Finding] = []
    for path in paths:
        rel = relative_posix(path, repo_root)
        if _GENERATED.search(rel) or "audits" in Path(rel).parts[:-1] or rel.startswith(tuple(skip)):
            continue
        try:
            if path.suffix == ".py":
                source, tree = parse_source(path)
                lines = python_comment_lines(source, tree)
            else:
                text = read_text_if_not_binary(path)
                if text is None:
                    # Under the folders of the tools every name is taken, so an image may be among them.
                    if any(fnmatch.fnmatchcase(path.name, pattern) for pattern in (*_PATTERNS, "*.arb")):
                        read_named_text(path)
                    continue
                lines = _comments(path, rel, text)
        except SourceError as exc:
            scan.unparsed.append(SourceProblem(path, rel, (exc.line if exc.line is not None else 1), exc.kind, exc.message))
            continue
        scan.files.append(ParsedFile(path, rel, _EMPTY_TREE, ""))
        seen: set[tuple[int, str]] = set()
        for lineno, comment in lines:
            for token, what in _notes_in(comment, ids):
                if (lineno, token) not in seen:
                    seen.add((lineno, token))
                    findings.append(Finding(rel, lineno, RULE, f"the comment holds {what}", key=f"{RULE}::{rel}::{token.lower()}"))
    return sorted(findings, key=lambda f: (f.path, f.line, f.message)), scan


def find_process_metadata_comments(
    repo_root: Union[str, Path],
    files: Optional[Iterable[Path]] = None,
    *,
    skip: Sequence[str] = (),
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every process note in the comments under *repo_root*, plus one ``unparsed-file`` finding per file that cannot be read.

    *skip* holds the starts of repo-relative paths that are not read, for example ``("test/fixtures/",)``."""
    findings, scan = _scan(Path(repo_root), files, skip, use_git)
    return sorted(findings + scan.unparsed_findings(), key=lambda f: (f.path, f.line, f.message))


def assert_process_metadata_comments(
    repo_root: Union[str, Path],
    *,
    files: Optional[Iterable[Path]] = None,
    skip: Sequence[str] = (),
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a process note in a comment (or, with *baseline_path*, on one the baseline does not accept), on fewer than
    *min_files* files read, and on a file that cannot be read unless *allow_unparsed*."""
    findings, scan = _scan(Path(repo_root), files, skip, use_git)
    if allow_unparsed:
        scan.unparsed = []
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="say what the code does and why; when it came and who asked for it stand in the version history and the audit report",
    )
