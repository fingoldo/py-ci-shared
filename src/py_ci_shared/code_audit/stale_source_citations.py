"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs.

Shared-gate counterpart: py_ci_shared.stale_source_citations resolves self-citations, past-end lines
and cited symbols in .py citations. It leaves a cited file that no longer exists to this scanner, which
also reads .sql/.md/.toml/.yaml citations, so it stays (opt-in).
"""
from __future__ import annotations

import ast
import io
import os
import re
import tokenize
from pathlib import Path, PurePosixPath, PureWindowsPath
from collections.abc import Iterator
from typing import NamedTuple

from .._core.node_index import nodes_of
from .._core.corpus import git_ignored, relative_posix
from .._core.source import parse_text, read_bytes_cached
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines
import logging

__all__ = ["scan_stale_source_citations"]

logger = logging.getLogger(__name__)

# --- a comment citing `file:line` that no longer resolves ------------------------------------------------

# A path with a known extension, a colon, a line number and an optional "-end" range, not preceded by a path
# character (so a URL's tail never matches).
_CITATION = re.compile(r"(?<![\w/\\.-])([\w./\\-]+\.(?:py|pyi|sql|yaml|yml|toml|md|cfg|ini|json)):(\d+)(?:-(\d+))?")

#: A part of every citation that begins with a fixed character, which makes the search for it many times faster.
_SUFFIX_AND_LINE = re.compile(r"\.(?:py|pyi|sql|yaml|yml|toml|md|cfg|ini|json):\d")


def _docstring_lines(src: str) -> set[int]:
    """First lines of the real docstrings in *src*: the leading string of the module, a class or a function.

    A triple-quoted string passed as an argument -- a test fixture writing a file that contains a citation --
    is data, not prose about this code, and reading it produced most of the false hits in a first sweep.
    """
    try:
        tree = parse_text(src)
    except (SyntaxError, ValueError) as exc:
        logger.warning("_docstring_lines: source does not parse, no docstring lines collected: %s: %s", type(exc).__name__, exc)
        return set()
    lines: set[int] = set()
    for node in nodes_of(tree, ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef):
        if node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                lines.add(first.lineno)
    return lines


def _comment_and_docstring_tokens(src: str) -> Iterator[tuple[int, str]]:
    """``(line, text)`` for every comment and every docstring in *src*; code, and strings in code, are never read."""
    docstrings = _docstring_lines(src)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.COMMENT:
                yield tok.start[0], tok.string
            elif tok.type == tokenize.STRING and tok.start[0] in docstrings:
                yield tok.start[0], tok.string
    except (tokenize.TokenError, IndentationError, SyntaxError) as exc:
        logger.warning("_comment_and_docstring_tokens: tokenize failed, comments skipped: %s: %s", type(exc).__name__, exc)
        return


class _Index(NamedTuple):
    files: "dict[str, list[Path]]"  # by base name
    dirs: "frozenset[str]"  # the name of every folder on the way to one of the files
    ignored: "frozenset[str]"  # root-relative: files that git ignores, which are in no other checkout


def _index_tree(root: Path, exclude_dirs: frozenset[str]) -> _Index:
    """What the tree holds outside *exclude_dirs*.

    ``os.walk`` pruned in place, so an excluded or hidden directory (a virtualenv, ``.git``, a data dump) is
    never descended into; filtering ``rglob`` afterwards still walked all of it, 11 s on a checkout with data.
    """
    names: "dict[str, Path]" = {}
    for dirpath, dirnames, filenames in os.walk(root):  # walk-ok: pruned below by exclude_dirs and every dot-directory, .claude among them
        dirnames[:] = sorted(d for d in dirnames if d not in exclude_dirs and not d.startswith("."))
        names.update({relative_posix(path, root): path for path in (Path(dirpath) / name for name in filenames)})
    ignored = git_ignored(root, names)
    files: "dict[str, list[Path]]" = {}
    dirs: set[str] = set()
    for name, path in names.items():
        if name not in ignored:
            files.setdefault(path.name, []).append(path)
            dirs.update(name.split("/")[:-1])
    return _Index(files, frozenset(dirs), ignored)


def _is_there(candidate: Path, root: Path, index: _Index) -> bool:
    return candidate.is_file() and relative_posix(os.path.normpath(candidate), root) not in index.ignored


def _resolve(ref: str, citing: Path, root: Path, index: _Index) -> tuple[Path | None, bool]:
    """(the file *ref* names, or None; whether it is decidable here at all).

    Tried in order: relative to the root, relative to the citing file's folder, then the ONE indexed file whose
    path ends with *ref*. A multi-segment reference whose leading folder names no directory anywhere in this tree
    most likely points into another repository, which this scan cannot see, so it is undecidable rather than
    missing. (Anywhere, not only at the root: ``db_saver/helpers.py`` is cited from far away from
    ``glossum/llm/db_saver``, and after that module became a package it is exactly the stale case to report.)
    """
    if "://" in ref or PurePosixPath(ref).is_absolute() or PureWindowsPath(ref).anchor:
        # Not a path inside this repository. Joining it anyway is worse than wrong: an absolute ref
        # replaces the root outright, and on Windows `//host/share/...` is a UNC path, so is_file()
        # went to the network - 56 s per URL-shaped string, then WinError 64 on a runner without one.
        return None, False
    for candidate in (root / ref, citing.parent / ref):
        if _is_there(candidate, root, index):
            return candidate, True
    matches = [p for p in index.files.get(Path(ref).name, []) if p.as_posix().endswith("/" + ref) or p.name == ref]
    if len(matches) == 1:
        return matches[0], True
    if len(matches) > 1:
        return None, False  # ambiguous: several files would fit; not this scanner's call
    parts = Path(ref).parts
    if len(parts) > 1 and parts[0] not in index.dirs:
        return None, False
    return None, True


def _citation_problem(cited: str, first: str, last: str, py: Path, root: Path, index: _Index) -> str | None:
    """Why the citation of the lines *first* to *last* is demonstrably wrong now, or None when it resolves or cannot be decided."""
    ref = cited.replace("\\", "/")
    cited_line = int(last)
    target, decidable = _resolve(ref, py, root, index)
    if not decidable:
        return None
    if target is None:
        return f"cites `{ref}:{first}`, and no file in the tree resolves to `{ref}`"
    with target.open(encoding="utf-8", errors="replace") as handle:
        length = sum(1 for _ in handle)
    if cited_line <= length:
        return None
    return f"cites `{ref}:{cited_line}`, and `{target.relative_to(root).as_posix()}` has {length} lines"


def scan_stale_source_citations(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a comment or docstring citing ``file:line`` where the file is gone or the line is past its end.

    Code comments point at other code by location ("mirrors" a helper at some line of a named module). The
    location rots silently when a module is split into a package or grows and shrinks, and the comment keeps
    reading as a precise pointer. Two tiers are exact and reported:

    * the cited file resolves to nothing in the tree -- renamed, split into a package, or deleted;
    * the cited line (or the end of a cited ``a-b`` range) is past the end of the file it resolves to.

    Only comments and triple-quoted strings are read, through the tokenizer, so a string literal in code is
    never mistaken for a citation. A cited path is resolved against the root, then the citing file's folder,
    then the one file in the tree whose path ends with it.

    Not reported: a path that matches several files (ambiguous), and a multi-segment path whose leading folder
    is not in this tree (it most likely cites another repository). Not attempted: whether a line that still
    exists still holds what the comment describes -- that is heuristic, and these two tiers already catch every
    reference a rename breaks.

    Relation to ``comment_cites_absolute_line``: that opt-in scanner reports EVERY absolute-line citation, true
    or not, as a style risk (225 hits in one package, most of them accurate). This one reports only the
    citations that are demonstrably wrong now, which is what lets it run by default.

    Severity: P2.
    """
    citations: "list[tuple[Path, int, str, tuple[str, str, str]]]" = []
    unreadable: list[str] = []

    def visit(py: Path) -> None:
        try:
            src = read_bytes_cached(py).decode("utf-8", errors="replace")
        except OSError as exc:
            unreadable.append(f"{py}: {exc}")
            return
        # A citation in a comment is a citation in the raw text too, so a file with none skips the tokenizer, which
        # is the whole cost of this scan (8 of 9 s on a 1,500-file tree; most files cite nothing).
        if not _SUFFIX_AND_LINE.search(src) or not _CITATION.search(src):
            return
        src = src.replace("\r\n", "\n").replace("\r", "\n")
        # Read once per file rather than lazily: _read_src_lines returns an empty list on a read failure, not
        # None, so a "have I read it yet" guard could not tell the two apart.
        src_lines = _read_src_lines(py)
        for lineno, text in _comment_and_docstring_tokens(src):
            for m in _CITATION.finditer(text):
                citations.append((py, lineno, _line_text(src_lines, lineno), (m.group(1), m.group(2), m.group(3) or m.group(2))))

    each_py_file(root, exclude_dirs, visit)
    findings: list[Finding] = []
    index = _index_tree(root, exclude_dirs) if citations else None
    for py, lineno, snippet, cited in citations:
        problem = None if index is None else _citation_problem(*cited, py, root, index)
        if problem is not None:
            findings.append(
                Finding(
                    check="stale_source_citation",
                    severity="P2",
                    file=_rel(py, root),
                    line=lineno,
                    snippet=snippet,
                    detail=f"{problem}. A location citation that no longer resolves reads as a precise pointer; point it at the current place, or drop the line number.",
                )
            )
    if unreadable:
        logger.warning("%d file(s) could not be read and were not scanned: %s", len(unreadable), "; ".join(unreadable))
    return findings
