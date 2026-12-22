"""Shared plumbing for the small single-rule gates: corpus scanning, text corpora, and the fail-or-ratchet report.

Every gate built on this module reports the same way: a floor on PARSED (or read) files, every unparsable or
unreadable file as a failure, then its findings either raw (no baseline) or against a :class:`Baseline` that
must exist, is a multiset, and is rewritten only on an explicit refresh.
"""

from __future__ import annotations

import ast
import functools
import io
import os
import tokenize
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from ._core.paths import display_root
from ._core import (
    parse_text,
    DEFAULT_EXCLUDE,
    Baseline,
    Finding,
    ParsedFile,
    ScanResult,
    SourceError,
    SourceParseError,
    SourceProblem,
    child_nodes,
    iter_files,
    read_source,
    read_text_if_not_binary,
    refresh_requested,
    relative_posix,
    scan_python,
    tree_cached,
)
from ._core.corpus import PYTHON_SUFFIXES
from ._core.shared_helpers import is_test_path

PathLike = Union[str, "os.PathLike[str]"]

__all__ = ["TextFile", "TextCorpus", "collect_findings", "scan_tree", "read_text_corpus", "report", "enclosing_functions", "line_has_marker", "skip_set"]

#: Directory names that hold tests. Gates whose literals are legitimately the SUBJECT of a test skip these by default.
TEST_DIR_NAMES: frozenset[str] = frozenset({"tests", "test", "testing"})


def skip_set(skip_dir_names: Iterable[str] = (), *, include_tests: bool = True) -> frozenset[str]:
    """``DEFAULT_EXCLUDE`` plus the caller's names, plus the test directory names unless *include_tests*."""
    extra = frozenset(skip_dir_names)
    return DEFAULT_EXCLUDE | extra | (frozenset() if include_tests else TEST_DIR_NAMES)


def scan_tree(root: PathLike, *, skip: Iterable[str], use_git: Optional[bool] = None, patterns: Sequence[str] = ("*.py",)) -> ScanResult:
    """``scan_python`` over *root*, skipping *skip* directory names, and also skipping ``test_*.py`` files when the
    caller excluded the test directories (a test module living next to the code is still a test)."""
    skip = frozenset(skip)
    scan = scan_python(root, min_files=0, patterns=patterns, exclude=skip, use_git=use_git)
    if TEST_DIR_NAMES <= skip:
        scan.files = [f for f in scan.files if not is_test_path(f.rel)]
        scan.unparsed = [p for p in scan.unparsed if not is_test_path(p.rel)]
    return scan


def collect_findings(
    root: PathLike,
    *,
    skip_dir_names: Iterable[str],
    include_tests: bool,
    use_git: Optional[bool],
    file_findings: Callable[[ParsedFile], list[Finding]],
) -> tuple[list[Finding], ScanResult]:
    """Findings of *file_findings* over every file under *root*, sorted by path and line, with the scan they came from."""
    scan = scan_tree(root, skip=skip_set(skip_dir_names, include_tests=include_tests), use_git=use_git)
    findings = [f for parsed in scan for f in file_findings(parsed)]
    return sorted(findings, key=lambda f: (f.path, f.line)), scan


@dataclass(frozen=True)
class TextFile:
    path: Path
    rel: str
    text: str


@dataclass
class TextCorpus:
    """Non-Python files read as text: what was read, and what could not be."""

    root: Path
    files: list[TextFile] = field(default_factory=list)
    unreadable: list[SourceProblem] = field(default_factory=list)


def _text_of(path: Path) -> Optional[str]:
    """The text of *path*, or None for a binary file. A Python file is never binary: one with a NUL byte or in UTF-16 is source the interpreter refuses,
    so it raises, and the gate reports a file it could not judge."""
    if not path.name.lower().endswith(PYTHON_SUFFIXES):
        return read_text_if_not_binary(path)
    text = read_source(path)
    if "\0" in text:  # before Python 3.12 the decoder lets it through
        raise SourceParseError(path, "source code cannot contain null bytes", text.count("\n", 0, text.index("\0")) + 1)
    return text


def read_text_corpus(root: PathLike, *, patterns: Sequence[str], skip: Iterable[str], use_git: Optional[bool] = None) -> TextCorpus:
    """Every file under *root* matching *patterns*, decoded with the BOM stripped; undecodable files are kept as problems."""
    base = Path(root)
    corpus = TextCorpus(base)
    for path in iter_files(base, patterns, exclude=frozenset(skip), use_git=use_git):
        rel = relative_posix(path, base)
        try:
            text = _text_of(path)
            if text is not None:  # a binary file (image, archive, profile) is not text: skipped, not reported
                corpus.files.append(TextFile(path, rel, text))
        except SourceError as exc:
            corpus.unreadable.append(SourceProblem(exc.path, rel, (exc.line if exc.line is not None else 1), exc.kind, exc.message))
    return corpus


def line_has_marker(source_lines: Sequence[str], line: int, marker: str) -> bool:
    """True when the 1-based *line* of the source carries ``# <marker>`` (an explicit, reviewable opt-out)."""
    if not marker or not 0 < line <= len(source_lines):
        return False
    text = source_lines[line - 1]
    if marker not in text:  # the comment is part of the line, so a line without the marker has no marker comment: skips the character scan of nearly every line
        return False
    comment = _comment_of(text)
    return comment is not None and marker in comment and line not in _string_interior_lines(chr(10).join(source_lines))


@functools.lru_cache(maxsize=16)
def _string_interior_lines(text: str) -> frozenset[int]:
    """1-based lines that lie inside a multi-line string literal (its first line up to, not including, its last): a ``# x-ok:`` there is string
    text, not a comment. Empty when *text* is not Python (a YAML or shell file) or cannot be tokenized."""
    try:
        parse_text(text)
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (SyntaxError, ValueError, tokenize.TokenError):  # best-effort: text that is not Python has no string literals, so the plain line rule applies
        return frozenset()
    inside: set[int] = set()
    for tok in tokens:
        if tok.type == tokenize.STRING and tok.end[0] > tok.start[0]:
            inside.update(range(tok.start[0], tok.end[0]))
    return frozenset(inside)


def _comment_of(text: str) -> Optional[str]:
    """The trailing ``#`` comment of one line, ignoring a ``#`` inside a quoted string (``x = "# lf-ok"``). When a quote is left
    open on the line (a multi-line string, or an apostrophe in YAML prose) the first ``#`` is taken, as before."""
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            return text[i:]
        i += 1
    if quote:
        return text[text.index("#") :] if "#" in text else None
    return None


@tree_cached
def enclosing_functions(tree: ast.Module) -> dict[int, str]:
    """``{id(node): qualified function name}`` for every node inside a function (innermost function wins)."""
    out: dict[int, str] = {}

    # An explicit stack, not recursion: a deep expression in a generated module must not reach the interpreter's recursion limit.
    pending: list[tuple[ast.AST, str]] = [(tree, "")]
    while pending:
        node, name = pending.pop()
        for child in child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = f"{name}.{child.name}" if name else child.name
                out[id(child)] = name or "<module>"
                pending.append((child, inner))
            elif isinstance(child, ast.ClassDef):
                out[id(child)] = name or "<module>"
                pending.append((child, f"{name}.{child.name}" if name else child.name))
            else:
                if name:
                    out[id(child)] = name
                pending.append((child, name))
    return out


def report(
    findings: Sequence[Finding],
    *,
    gate: str,
    flag: str,
    guidance: str,
    parsed_count: int,
    problems: Sequence[SourceProblem] = (),
    min_files: int = 1,
    root: object = None,
    baseline_path: Optional[PathLike] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    allow_unparsed: bool = False,
) -> None:
    """Fail on a broken walk, then on findings (raw, or new against *baseline_path*).

    The floor counts files that were actually read and parsed; an unparsable file fails unless *allow_unparsed*.
    A baseline is never written from a broken walk. *flag* is the refresh flag, e.g. ``--refresh-x-baseline``.
    """
    import pytest

    broken: list[str] = []
    if parsed_count < min_files:
        where = f" under {display_root(str(root))}" if root is not None else ""
        broken.append(f"{gate}: only {parsed_count} file(s) parsed{where}; expected at least {min_files}. The gate is not reaching the code.")
    if problems and not allow_unparsed:
        broken.append(
            f"{gate}: {len(problems)} file(s) could not be read or parsed, so nothing vouches for them:\n    " + "\n    ".join(p.render() for p in problems)
        )
    if baseline_path is None:
        if findings:
            broken.append(f"{gate}: {len(findings)} finding(s). {guidance}\n    " + "\n    ".join(f.render() for f in findings))
        if broken:
            pytest.fail("\n".join(broken), pytrace=False)
        return
    if broken:
        pytest.fail("\n".join(broken), pytrace=False)
    short = flag.lstrip("-")
    if short.startswith("refresh-"):
        short = short[len("refresh-") :]
    if short.endswith("-baseline"):
        short = short[: -len("-baseline")]
    do_refresh = refresh if refresh is not None else refresh_requested(flag, request)
    baseline = Baseline(baseline_path, gate=gate, refresh_command=f"pytest {flag} (or PY_CI_SHARED_REFRESH={short})")
    baseline.enforce(findings, refresh=do_refresh, guidance=guidance, request=request).raise_for_pytest()
