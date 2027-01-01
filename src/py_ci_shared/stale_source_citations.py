"""``file.py:NNN`` citations that no longer point where they say.

A citation of a source line rots on every edit above it. A sweep of one package found 183 of 185 log-message
citations pointing at the wrong line. Three rules, all SELF-VERIFYING (a correct citation passes by construction, so no
allowlist judgement is needed):

* ``self-citation``: a string literal in code (not a docstring) that cites ITS OWN file (``"suppressed in _mah.py:118"``)
  with a line outside the statement that holds it. ``logging`` already records the true location, so the fix is to delete the
  ``file:line`` fragment.
* ``line-past-end``: any comment or string citing ``path.py:N`` (its own file, or a path that resolves to exactly one
  file in the corpus) where ``N`` is past the end of that file. Exact: the line cannot exist.
* ``bare-line-citation`` (off by default: name it in *rules*): a comment or docstring that sends the reader to "at line 612" with no file and no name.
  Nothing says what should be there, so nothing can check it. Numbers below 10 and quoted examples are not read.
* ``symbol-not-at-line``: a comment, docstring or string that cites ``path.py:N`` next to a symbol (```sym`` (a.py:12)``,
  ``a.py:12 `sym```, ``sym() at a.py:12``, ``a.py:12 (sym)``), where the path resolves to exactly one file in the corpus
  and ``sym`` does not appear within :data:`WINDOW` lines of ``N`` (or ``N`` is past the end of the file). A citation
  whose path matches no file or several files is not judged (pyutilz's ``stale_source_citation`` reports vanished
  files); a bare ``file:line`` with no symbol is not judged either: nothing says what should be there.

``line-past-end`` and ``symbol-not-at-line`` also read *extra_globs* (``"*.md"``, ``"*.sql"``, ``"*.toml"``, ``"*.yaml"``):
a non-Python file's citation of a ``.py`` source in the SAME corpus rots exactly like a comment's does, and neither
Python's tokenizer nor a docstring boundary applies to it, so every line is read as plain text. ``self-citation`` stays
Python-only, since it is specifically about a string a logger emits from the file it names. Resolution still requires
the cited path to match exactly one file in the (Python) corpus; a citing file outside that corpus is not itself judged.

Scope *extra_globs* away from a dated, closed audit-report archive with *exclude_parts* (``("audits",)``, say): a
report's prose cites the line a finding sat on AT THE TIME it was written, which the code moving on is EXPECTED to
make stale -- that is a historical record, not a live-documentation defect, and scanning one produced ~100 such
findings on a real tree, none of them a live doc pointing at the wrong place.

Fix by citing the symbol instead of the line (``see `_mah._fit` ``), which ``phantom_code_references`` then validates.
"""

from __future__ import annotations

import functools
import io
import logging
import os
import re
import tokenize
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional, Union

from ._core import DEFAULT_EXCLUDE, Finding, ParsedFile, ScanResult, SourceError, iter_files, read_source, relative_posix
from ._core.node_index import nodes_of, tree_memo
from ._core.source import comment_tokens, text_lines
from ._core.visit_cache import facts_of_files
from ._gate_run import enforce_findings
from ._core.perfile import FileCheck, checked_per_file, run_check

logger = logging.getLogger(__name__)

__all__ = ["REFRESH_FLAG", "WINDOW", "assert_no_stale_source_citations", "find_stale_source_citations"]

REFRESH_FLAG = "--refresh-stale-source-citations-baseline"
GATE = "stale-source-citations"
RULE_SELF = "self-citation"
RULE_SYMBOL = "symbol-not-at-line"
RULE_PAST_END = "line-past-end"
RULE_UNREADABLE = "unreadable-citation-source"
RULE_BARE_LINE = "bare-line-citation"
_BARE_LINE = re.compile(r"\b(?:at|on|see|around) line (\d{2,})\b")
_QUOTED = re.compile(r'"[^"]*"|``.*?``|`[^`]*`', re.DOTALL)
#: How far from the cited line the symbol may be (a citation of a def's decorator or docstring is still right).
WINDOW = 3
_PATH = r"(?P<path>[A-Za-z_][\w./\\-]*\.py):(?P<line>\d+)(?:-(?P<end>\d+))?"
_SYM = r"(?P<sym>[A-Za-z_][\w.]*)"
_CITATIONS = [
    re.compile(r"`" + _SYM + r"(?:\(\))?`\s*\(?\s*(?:in|at|@)?\s*" + _PATH),
    re.compile(_PATH + r"\s*\(?\s*`" + _SYM + r"(?:\(\))?`"),
    re.compile(_SYM + r"\(\)\s+(?:in|at|@)\s+" + _PATH),
    re.compile(_PATH + r"\s*\(\s*" + _SYM + r"(?:\(\))?\s*\)"),
]
_ANY_CITATION = re.compile(r"(?P<path>[A-Za-z_][\w./-]*\.py):(?P<line>\d+)")


def _tokens(f: ParsedFile) -> "Optional[list[tokenize.TokenInfo]]":
    """The token list of the file, computed once per tree (three gate passes read it), or None when it does not tokenize."""

    def build() -> "Optional[list[tokenize.TokenInfo]]":
        if ".py:" not in f.source:
            # every citation pattern needs a ``<name>.py:<digits>`` text, so a file without ``.py:`` holds none to find, and tokenizing it is wasted
            return []
        try:
            return list(tokenize.generate_tokens(io.StringIO(f.source).readline))
        except (tokenize.TokenError, SyntaxError) as exc:
            logger.debug("could not tokenize source for citations: %s", type(exc).__name__)
            return None

    return tree_memo(f.tree, "py_ci_shared.stale_citation_tokens", build)


_TEXT_TOKENS = (tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", -1))


def _texts(f: ParsedFile) -> Iterable[tuple[int, int, str, bool]]:
    """``(start_line, end_line, text, is_code_string)`` for every comment and string token of the file."""
    tokens = _tokens(f)
    if tokens is None:
        return
    for tok in tokens:
        if tok.type == tokenize.COMMENT:
            yield tok.start[0], tok.end[0], tok.string, False
        elif tok.type in _TEXT_TOKENS:
            yield tok.start[0], tok.end[0], tok.string, True


def _statement_lines(f: ParsedFile) -> "list[tuple[int, int]]":
    """The (first, last) line of every statement of the file, computed once per tree."""
    import ast

    return tree_memo(f.tree, "py_ci_shared.stale_statement_lines", lambda: [(n.lineno, n.end_lineno or n.lineno) for n in nodes_of(f.tree, ast.stmt)])


def _statement_span(f: ParsedFile, line: int) -> tuple[int, int]:
    """The smallest statement containing *line* (so a multi-line call's literal may cite the call's first line)."""
    best = (line, line)
    for lo, hi in _statement_lines(f):
        if lo <= line <= hi and (best == (line, line) or hi - lo < best[1] - best[0]):
            best = (lo, hi)
    return best


def _docstring_lines(f: ParsedFile) -> set[int]:
    import ast

    def build() -> set[int]:
        out: set[int] = set()
        for node in [f.tree, *nodes_of(f.tree, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)]:
            body = getattr(node, "body", None) or []
            if body:
                first = body[0]
                if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                    out.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
        return out

    return tree_memo(f.tree, "py_ci_shared.stale_docstring_lines", build)


def _self_citations(f: ParsedFile) -> list[Finding]:
    own = f.path.name
    docstrings = _docstring_lines(f)
    out: list[Finding] = []
    for start, end, text, is_code in _texts(f):
        if not is_code or start in docstrings or ".py:" not in text:
            continue
        for m in _ANY_CITATION.finditer(text):
            if m.group("path").replace("\\", "/").rsplit("/", 1)[-1] != own:
                continue
            cited = int(m.group("line"))
            lo, hi = _statement_span(f, start)
            if not (min(lo, start) <= cited <= max(hi, end)):
                message = f"a string cites its own file `{m.group(0)}` but sits on line {start}; drop the fragment (logging records the location)"
                out.append(Finding(f.rel, start, RULE_SELF, message, key=f"{RULE_SELF}::{f.rel}::{m.group(0)}"))
    return out


def _top_package(rel: str) -> str:
    """The first directory of a corpus-relative path; ``""`` for a file at the corpus root."""
    parts = rel.split("/")
    return parts[0] if len(parts) > 1 else ""


class _Target:
    """What the gate keeps of a parsed file: where it is, not its tree or its text. A file that some citation names is read again for its lines."""

    __slots__ = ("path", "rel")

    def __init__(self, path: Path, rel: str) -> None:
        self.path, self.rel = path, rel

    @property
    def lines(self) -> list[str]:
        """The lines of the file."""
        return _lines_of(self.path)


@functools.lru_cache(maxsize=64)
def _lines_of(path: Path) -> list[str]:
    return text_lines(read_source(path))


class _Index:
    """Parsed files by name and by relative path, for resolving a cited path to exactly one file."""

    def __init__(self, files: "Iterable[_Target]") -> None:
        self.by_name: "dict[str, list[_Target]]" = {}
        for f in files:
            self.by_name.setdefault(f.path.name, []).append(f)

    def resolve(self, cited: str, citing: "Optional[_Target]" = None) -> "Optional[_Target]":
        """The one corpus file *cited* names. A bare name (``core.py``) must also share its top-level package with the
        citing file: ``core.py:2992`` in a strategy module more likely means a library's ``core.py`` than ours."""
        cited = cited.replace("\\", "/")
        candidates = [f for f in self.by_name.get(cited.rsplit("/", 1)[-1], []) if f.rel.endswith(cited) or "/" not in cited]
        if len(candidates) != 1:
            return None
        target = candidates[0]
        if "/" not in cited and citing is not None and _top_package(target.rel) != _top_package(citing.rel):
            return None
        return target


def _symbol_citations(f: ParsedFile) -> "list[tuple[int, str, str, int]]":
    """``(line of the string, symbol, path, cited line)`` of every citation that names a symbol."""
    out: "list[tuple[int, str, str, int]]" = []
    for start, _end, text, _is_code in _texts(f):
        if ".py:" not in text:
            continue  # every citation pattern ends in `.py:<line>`
        for pattern in _CITATIONS:
            out.extend((start, m.group("sym"), m.group("path"), int(m.group("line"))) for m in pattern.finditer(text))
    return out


def _symbol_findings(f: _Target, citations: "list[tuple[int, str, str, int]]", index: _Index) -> list[Finding]:
    out: list[Finding] = []
    for start, sym, path, line in citations:
        target = index.resolve(path, f)
        if target is None:
            continue
        lines = target.lines
        leaf = sym.rsplit(".", 1)[-1]
        window = lines[max(0, line - 1 - WINDOW) : line + WINDOW]
        if line <= len(lines) and any(re.search(r"\b" + re.escape(leaf) + r"\b", ln) for ln in window):
            continue
        where = "past the end of the file" if line > len(lines) else f"not within {WINDOW} lines of it"
        message = f"cites `{sym}` at {path}:{line}, but it is {where}; cite the symbol, not the line"
        out.append(Finding(f.rel, start, RULE_SYMBOL, message, key=f"{RULE_SYMBOL}::{f.rel}::{sym}@{path}:{line}"))
    return out


def _line_citations(f: ParsedFile) -> "list[tuple[int, str, str, int]]":
    """``(line of the string, the whole citation, path, cited line)`` of every citation."""
    out: "list[tuple[int, str, str, int]]" = []
    for start, _end, text, _is_code in _texts(f):
        if ".py:" not in text:
            continue
        out.extend((start, m.group(0), m.group("path"), int(m.group("line"))) for m in _ANY_CITATION.finditer(text))
    return out


def _past_end_findings(f: _Target, citations: "list[tuple[int, str, str, int]]", index: _Index) -> list[Finding]:
    out: list[Finding] = []
    for start, whole, cited, line in citations:
        target = f if cited.replace("\\", "/").rsplit("/", 1)[-1] == f.path.name and "/" not in cited else index.resolve(cited, f)
        if target is None:
            continue
        n_lines = len(target.lines)
        if line > n_lines:
            message = f"cites {whole}, but {target.rel} has {n_lines} lines; cite the symbol, not the line"
            out.append(Finding(f.rel, start, RULE_PAST_END, message, key=f"{RULE_PAST_END}::{f.rel}::{whole}"))
    return out


def _prose_blocks(f: ParsedFile) -> "Iterable[tuple[int, str]]":
    """``(first_line, text)`` for every docstring and every run of comment lines, so an example quoted across two lines is still one quote."""
    import ast

    for node in [f.tree, *nodes_of(f.tree, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)]:
        if ast.get_docstring(node, clean=False) is not None:
            first = node.body[0].value  # type: ignore[attr-defined]
            yield first.lineno, first.value
    block: list[str] = []
    start = last = 0
    for line, text in comment_tokens(f.source, parses=True):
        if block and line != last + 1:
            yield start, "\n".join(block)
            block = []
        start, last = (start if block else line), line
        block.append(text)
    if block:
        yield start, "\n".join(block)


def _bare_line_findings(f: ParsedFile) -> list[Finding]:
    if " line " not in f.source:
        return []
    out: list[Finding] = []
    for start, text in _prose_blocks(f):
        unquoted = _QUOTED.sub(lambda m: "\n" * m.group(0).count("\n"), text)
        for offset, line in enumerate(unquoted.split("\n")):
            for m in _BARE_LINE.finditer(line):
                message = f"sends the reader to `{m.group(0)}`, which nothing can check; cite a name or a section"
                out.append(Finding(f.rel, start + offset, RULE_BARE_LINE, message, key=f"{RULE_BARE_LINE}::{f.rel}::{m.group(0)}"))
    return out


def _roots(root: Union[str, Path, Iterable[Union[str, Path]]]) -> list[Path]:
    if isinstance(root, (str, os.PathLike)):
        return [Path(root)]
    return [Path(entry) for entry in root]


def _extra_past_end_findings(rel: str, lines: "list[tuple[int, str]]", index: _Index) -> list[Finding]:
    out: list[Finding] = []
    for lineno, line in lines:
        for m in _ANY_CITATION.finditer(line):
            target = index.resolve(m.group("path"))
            if target is None:
                continue
            n_lines = len(target.lines)
            if int(m.group("line")) > n_lines:
                message = f"cites {m.group(0)}, but {target.rel} has {n_lines} lines; cite the symbol, not the line"
                out.append(Finding(rel, lineno, RULE_PAST_END, message, key=f"{RULE_PAST_END}::{rel}::{m.group(0)}"))
    return out


def _extra_symbol_findings(rel: str, lines: "list[tuple[int, str]]", index: _Index) -> list[Finding]:
    out: list[Finding] = []
    for lineno, line in lines:
        for pattern in _CITATIONS:
            for m in pattern.finditer(line):
                target = index.resolve(m.group("path"))
                if target is None:
                    continue
                cite_line = int(m.group("line"))
                target_lines = target.lines
                leaf = m.group("sym").rsplit(".", 1)[-1]
                window = target_lines[max(0, cite_line - 1 - WINDOW) : cite_line + WINDOW]
                if cite_line <= len(target_lines) and any(re.search(r"\b" + re.escape(leaf) + r"\b", ln) for ln in window):
                    continue
                where = "past the end of the file" if cite_line > len(target_lines) else f"not within {WINDOW} lines of it"
                message = f"cites `{m.group('sym')}` at {m.group('path')}:{cite_line}, but it is {where}; cite the symbol, not the line"
                out.append(Finding(rel, lineno, RULE_SYMBOL, message, key=f"{RULE_SYMBOL}::{rel}::{m.group('sym')}@{m.group('path')}:{cite_line}"))
    return out


def _extra_findings(
    root: Union[str, Path, Iterable[Union[str, Path]]], exclude_parts: Iterable[str], extra_globs: Iterable[str], wanted: set[str], index: _Index
) -> list[Finding]:
    """Findings from non-Python files (``*.md``, ``*.sql``, ...) that cite a ``.py`` source in the same corpus.

    A file that cannot be read is not scanned, and that is reported as a finding naming it, not dropped silently (40-F4):
    the Python corpus is strict; an extra glob is opt-in, but a citation in an unread file is still unchecked.
    """
    globs = tuple(extra_globs)
    if not globs:
        return []
    out: list[Finding] = []
    exclude = DEFAULT_EXCLUDE | frozenset(exclude_parts)
    for base in _roots(root):
        files = iter_files(base, globs, exclude=exclude)
        for path, lines in zip(files, facts_of_files(files, _citing_lines, base)):
            rel = relative_posix(path, base)
            if isinstance(lines, str):
                out.append(Finding(rel, 1, RULE_UNREADABLE, f"not scanned for stale citations: {lines}"))
                continue
            if RULE_PAST_END in wanted:
                out.extend(_extra_past_end_findings(rel, lines, index))
            if RULE_SYMBOL in wanted:
                out.extend(_extra_symbol_findings(rel, lines, index))
    return out


def _citing_lines(path: Path) -> "Union[list[tuple[int, str]], str]":
    """``(number, line)`` of every line that cites a place in a source file, or why the file cannot be read."""
    try:
        source = read_source(path)
    except SourceError as exc:
        return str(exc)
    return [(lineno, line) for lineno, line in enumerate(text_lines(source), start=1) if any(p.search(line) for p in (_ANY_CITATION, *_CITATIONS))]


def _find_check(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    exclude_parts: Iterable[str] = (),
    rules: Iterable[str] = (RULE_SELF, RULE_PAST_END, RULE_SYMBOL),
    use_git: Optional[bool] = None,
    extra_globs: Iterable[str] = (),
) -> FileCheck:
    wanted = set(rules)
    # per file: (what is kept of it, its self citations, citations by line, citations by symbol, bare-line findings)
    files: "list[tuple[_Target, list[Finding], list[tuple[int, str, str, int]], list[tuple[int, str, str, int]], list[Finding]]]" = []

    def visit(f: ParsedFile) -> None:
        files.append(
            (
                _Target(f.path, f.rel),
                _self_citations(f) if RULE_SELF in wanted else [],
                _line_citations(f) if RULE_PAST_END in wanted else [],
                _symbol_citations(f) if RULE_SYMBOL in wanted else [],
                _bare_line_findings(f) if RULE_BARE_LINE in wanted else [],
            )
        )

    def finish(scan: ScanResult) -> "tuple[list[Finding], ScanResult]":
        _lines_of.cache_clear()  # a file may have changed since an earlier run in this process
        index = _Index(target for target, *_ in files)
        findings: list[Finding] = []
        for target, self_cited, by_line_number, by_symbol, bare in files:
            findings.extend(self_cited)
            findings.extend(_past_end_findings(target, by_line_number, index))
            findings.extend(_symbol_findings(target, by_symbol, index))
            findings.extend(bare)
        findings.extend(_extra_findings(root, exclude_parts, extra_globs, wanted, index))
        unique = {(x.path, x.line, x.key): x for x in findings}
        return sorted(unique.values(), key=lambda x: (x.path, x.line, x.rule)), scan

    return FileCheck(root, visit, finish, keep_files=True, exclude=DEFAULT_EXCLUDE | frozenset(exclude_parts), use_git=use_git)


def find_stale_source_citations(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    exclude_parts: Iterable[str] = (),
    rules: Iterable[str] = (RULE_SELF, RULE_PAST_END, RULE_SYMBOL),
    use_git: Optional[bool] = None,
    extra_globs: Iterable[str] = (),
) -> tuple[list[Finding], ScanResult]:
    """``(findings, scan)``; cited paths are resolved against the same corpus.

    *extra_globs* (e.g. ``("*.md", "*.sql", "*.toml", "*.yaml")``) also scans matching non-Python files for a
    ``.py`` citation gone stale; see the module docstring for what that widens and what it still leaves out.
    """
    return run_check(_find_check(root, exclude_parts=exclude_parts, rules=rules, use_git=use_git, extra_globs=extra_globs))


def _assert_check(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    exclude_parts: Iterable[str] = (),
    rules: Iterable[str] = (RULE_SELF, RULE_PAST_END, RULE_SYMBOL),
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
    extra_globs: Iterable[str] = (),
) -> FileCheck:
    def report(result: "tuple[list[Finding], ScanResult]") -> None:
        findings, scan = result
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
            guidance="cite the symbol (`module.function`) instead of a line number, or delete a self-citation from a log message",
        )

    return _find_check(root, exclude_parts=exclude_parts, rules=rules, use_git=use_git, extra_globs=extra_globs).then(report)


@checked_per_file(_assert_check)
def assert_no_stale_source_citations(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    exclude_parts: Iterable[str] = (),
    rules: Iterable[str] = (RULE_SELF, RULE_PAST_END, RULE_SYMBOL),
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
    extra_globs: Iterable[str] = (),
) -> None:
    """Fail on a stale citation not accepted by *baseline_path*. Missing baseline fails; refresh with ``REFRESH_FLAG``
    or ``PY_CI_SHARED_REFRESH=stale-source-citations``."""
    run_check(
        _assert_check(
            root,
            baseline_path=baseline_path,
            exclude_parts=exclude_parts,
            rules=rules,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            refresh=refresh,
            request=request,
            use_git=use_git,
            extra_globs=extra_globs,
        )
    )
