"""Shared plumbing for the small single-rule gates: corpus scanning, text corpora, and the fail-or-ratchet report.

Every gate built on this module reports the same way: a floor on PARSED (or read) files, every unparsable or
unreadable file as a failure, then its findings either raw (no baseline) or against a :class:`Baseline` that
must exist, is a multiset, and is rewritten only on an explicit refresh.
"""

from __future__ import annotations

import ast
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from ._core.paths import display_root
from ._core.lockstep import paced
from ._core.perfile import FileCheck, run_check
from ._core import (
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
from ._core.vocabulary import TEST_DIR_NAMES

PathLike = Union[str, "os.PathLike[str]"]

__all__ = [
    "TextFile",
    "TextCorpus",
    "collect_findings",
    "collect_check",
    "tree_check",
    "scan_tree",
    "read_text_corpus",
    "report",
    "enclosing_functions",
    "skip_set",
]

#: Directory names that hold tests. Gates whose literals are legitimately the SUBJECT of a test skip these by default.
TEST_AND_TESTING_DIRS: frozenset[str] = TEST_DIR_NAMES | {"testing"}


def skip_set(skip_dir_names: Iterable[str] = (), *, include_tests: bool = True) -> frozenset[str]:
    """``DEFAULT_EXCLUDE`` plus the caller's names, plus the test directory names unless *include_tests*."""
    extra = frozenset(skip_dir_names)
    return DEFAULT_EXCLUDE | extra | (frozenset() if include_tests else TEST_AND_TESTING_DIRS)


def scan_tree(root: PathLike, *, skip: Iterable[str], use_git: Optional[bool] = None, patterns: Sequence[str] = ("*.py",)) -> ScanResult:
    """``scan_python`` over *root*, skipping *skip* directory names, and also skipping ``test_*.py`` files when the
    caller excluded the test directories (a test module living next to the code is still a test)."""
    skip = frozenset(skip)
    scan = scan_python(root, min_files=0, patterns=patterns, exclude=skip, use_git=use_git)
    if TEST_AND_TESTING_DIRS <= skip:
        scan.files = [f for f in scan.files if not is_test_path(f.rel)]
        scan.unparsed = [p for p in scan.unparsed if not is_test_path(p.rel)]
    return scan


def tree_check(
    root: PathLike,
    visit: "Callable[[ParsedFile], None]",
    finish: "Callable[[ScanResult], Any]",
    *,
    skip: Iterable[str],
    use_git: Optional[bool] = None,
    patterns: Sequence[str] = ("*.py",),
) -> FileCheck:
    """:func:`scan_tree` as a per-file check: *visit* gets each file it would list and *finish* a scan that counts only those."""
    skip = frozenset(skip)
    drop_tests = TEST_AND_TESTING_DIRS <= skip

    def each(parsed: ParsedFile) -> None:
        if drop_tests and is_test_path(parsed.rel):
            return
        visit(parsed)

    def done(scan: ScanResult) -> Any:
        if drop_tests:
            scan.files = [f for f in scan.files if not is_test_path(f.rel)]
            scan.unparsed = [p for p in scan.unparsed if not is_test_path(p.rel)]
        return finish(scan)

    return FileCheck(root, each, done, keep_files=True, min_files=0, patterns=patterns, exclude=skip, use_git=use_git)


def collect_check(
    root: PathLike,
    *,
    skip_dir_names: Iterable[str],
    include_tests: bool,
    use_git: Optional[bool],
    file_findings: Callable[[ParsedFile], list[Finding]],
) -> FileCheck:
    """:func:`collect_findings` as a per-file check: its ``finish`` returns the pair ``collect_findings`` returns."""
    findings: "list[Finding]" = []

    def finish(scan: ScanResult) -> "tuple[list[Finding], ScanResult]":
        return sorted(findings, key=lambda f: (f.path, f.line)), scan

    skip = skip_set(skip_dir_names, include_tests=include_tests)
    return tree_check(root, lambda parsed: findings.extend(file_findings(parsed)), finish, skip=skip, use_git=use_git)


def collect_findings(
    root: PathLike,
    *,
    skip_dir_names: Iterable[str],
    include_tests: bool,
    use_git: Optional[bool],
    file_findings: Callable[[ParsedFile], list[Finding]],
) -> tuple[list[Finding], ScanResult]:
    """Findings of *file_findings* over every file under *root*, sorted by path and line, with the scan they came from."""
    return run_check(collect_check(root, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git, file_findings=file_findings))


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


def read_corpus_text(path: Path) -> Optional[str]:
    """The text of *path*, or None for a binary file. A Python file is never binary: one with a NUL byte or in UTF-16 is source the interpreter refuses,
    so it raises, and the gate reports a file it could not judge."""
    if not path.name.lower().endswith(PYTHON_SUFFIXES):
        return read_text_if_not_binary(path)
    text = read_source(path)
    if "\0" in text:  # before Python 3.12 the decoder lets it through
        raise SourceParseError(path, "source code cannot contain null bytes", text.count("\n", 0, text.index("\0")) + 1)
    return text


def read_text_corpus(root: PathLike, *, patterns: Sequence[str], skip: Iterable[str], use_git: Optional[bool] = None, under: Iterable[str] = ()) -> TextCorpus:
    """Every file under *root* matching *patterns*, decoded with the BOM stripped; undecodable files are kept as problems.

    *under* names the top folders to stay in, all when empty: a file outside them is not opened."""
    base = Path(root)
    corpus = TextCorpus(base)
    tops = frozenset(under)
    named = ((path, relative_posix(path, base)) for path in iter_files(base, patterns, exclude=frozenset(skip), use_git=use_git))
    for path, rel in paced((one for one in named if not tops or one[1].split("/", 1)[0] in tops), lambda one: one[0]):
        _read_into(corpus, path, rel)
    return corpus


def _read_into(corpus: TextCorpus, path: Path, rel: str) -> None:
    try:
        text = read_corpus_text(path)
    except SourceError as exc:
        corpus.unreadable.append(SourceProblem(exc.path, rel, (exc.line if exc.line is not None else 1), exc.kind, exc.message))
        return
    if text is not None:  # a binary file (image, archive, profile) is not text: skipped, not reported
        corpus.files.append(TextFile(path, rel, text))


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
