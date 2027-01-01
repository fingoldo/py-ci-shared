"""Shared check: a TODO or a commented-out call does not quietly become permanent.

A ``TODO`` is a promise with no due date, and commented-out code is a decision nobody finished
making. Both read as "in progress" forever. Two real examples from the 2026-09-02 glossum round:

* ``landing_renderer.dart:285`` carried ``// buildCta(context, onLaunchSurvey),`` for 37 days while
  the CTA it belonged to was already gone from the product (P05-17 / P07-3). Every renderer author
  after that read a hook that was not a hook.
* ``fcm_service.dart:112`` carried ``TODO: Call this AFTER user completes their first lesson`` for
  37 days while the service kept asking for the notification permission at app start -- the exact
  thing the TODO warned against (P07-14), and the reason the grant rate was what it was.

The rule is age, not existence: a TODO written this week is a note; one that has survived a release
cycle is a decision made by default. ``git blame`` gives the age, so the check needs no annotations
and cannot be gamed by re-indenting. An issue reference right after the marker (``TODO(#123)``,
``TODO(sourcemaps)``, ``TODO: #123``, a URL) exempts the comment -- that is a tracked promise, which is
the outcome this check wants. A gate that cannot date a line (shallow clone, blame failure, missing
scan directory) fails instead of passing on nothing.

Deliberately dependency-free (``git blame --line-porcelain`` via subprocess), language-agnostic:
``//``, ``#``, ``--`` and ``/*`` comment markers are all recognised, whole-line or trailing.

Usage::

    from py_ci_shared.stale_comment_age import assert_no_stale_todos

    def test_no_todo_older_than_a_release():
        assert_no_stale_todos(REPO, ["lib", "tool"], max_age_days=30)

Early warning (on by default since 1.20.0, audit 2026-10-03 G-12): ``warn_days=7`` names every comment that will cross ``max_age_days`` within the next
7 days, as advisory output that never fails the test. :func:`assert_no_stale_todos` emits one
:class:`StaleCommentAdvisory` (a ``UserWarning``) per such comment (pytest lists them in its warnings summary) and
returns those lines. It is emitted with its own ``always`` filter, so ``-W error`` / ``filterwarnings = ["error"]`` does
not turn an advisory into a failure; :func:`find_comments_going_stale`
returns them without the gate. Each line names ``file:line`` and the UTC date the comment goes stale, so the TODO can
be done or tracked before it turns the build red. ``warn_days=0`` turns the warning off.
Both accept ``now`` (epoch seconds) to freeze the clock.
"""

from __future__ import annotations
from ._core.node_index import nodes_of
from ._core.paths import display_root
from ._core.console import write_text

import ast
import logging
import re
import subprocess
import tokenize
import warnings
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ._core.inputs import utc_now
from ._core.source import comment_tokens, text_lines
from ._core import DEFAULT_EXCLUDE, CorpusError, SourceReadError, iter_files, parse_text, read_source
from ._core import walk as shared_walk
from ._core.visit_cache import facts_of_files
from ._core.vocabulary import HASH_COMMENT_SUFFIXES
from ._core.documents import toml_of

__all__ = [
    "BlameError",
    "DEFAULT_SKIP_DIRS",
    "StaleCommentAdvisory",
    "assert_no_stale_todos",
    "find_comments_going_stale",
    "find_stale_comments",
    "main",
    "stale_warning_summary",
]

logger = logging.getLogger(__name__)


class StaleCommentAdvisory(UserWarning):
    """A comment that goes stale within ``warn_days``: advisory, never an error, whatever the warning filters say."""


_MARKERS = r"(?:TODO|FIXME|HACK|XXX)"
# Applied to a comment's TEXT (marker stripped), so a trailing `x = 1  # TODO fix` is seen as well as a whole-line one.
_TODO_TEXT_RE = re.compile(rf"^\s*(?P<kw>{_MARKERS})\b(?P<ref>\([^)]*\))?(?P<after>.*)$", re.IGNORECASE | re.DOTALL)
# A tracked reference written right after the marker: `TODO: #12`, `TODO - https://...`, `FIXME ABC-12:`.
_LEADING_REF_RE = re.compile(r"^\s*[:\-]?\s*(?:#\d+\b|https?://\S+|(?P<key>[A-Z][A-Z0-9]+)-\d+\b)")
# Upper-case prefixes that form `WORD-123` without being an issue tracker key.
_NOT_ISSUE_KEYS = frozenset({"UTF", "UCS", "ISO", "SHA", "MD", "CP", "RFC", "PEP", "ECMA", "IEEE", "TLS", "SSL", "HTTP", "IPV", "CVE"})
# A commented-out statement: a call ending in `;` or `,`. In `#`-comment languages (Python, shell, YAML) a
# statement has no terminator, so a bare call is enough there.
_COMMENTED_CODE_RE = re.compile(rf"^\s*(?://+|#)\s*(?!{_MARKERS})[\w.]+\s*\([^;]*\)\s*[;,]\s*$", re.IGNORECASE)
_COMMENTED_HASH_CALL_RE = re.compile(rf"^\s*#\s*(?!{_MARKERS})[\w.]+\s*\([^;]*\)\s*[;,]?\s*$", re.IGNORECASE)
_HASH_SUFFIXES = HASH_COMMENT_SUFFIXES | {".py"}
_DEFAULT_SUFFIXES = (".dart", ".py", ".ts", ".tsx", ".js", ".mjs", ".sh", ".sql", ".yaml", ".yml")
#: Directory names never scanned, on top of the shared default set.
DEFAULT_SKIP_DIRS: frozenset[str] = DEFAULT_EXCLUDE | frozenset({".dart_tool"})
#: Where a TODO can be: a file without it needs no reader that tells a comment from a string.
_TODO_AFTER_A_HASH_RE = re.compile(rf"#\s*{_MARKERS}\b", re.IGNORECASE)
_BLAME_HEADER_RE = re.compile(r"^[0-9a-f]{7,64}\s+\d+\s+(\d+)")
#: Line ranges per `git blame` call: keeps the command line far below the Windows 32k limit.
_BLAME_BATCH = 200
#: `git blame` processes at a time: each waits for the disk more than it works.
_BLAMES_AT_ONCE = 4

# Words that carry an English sentence but essentially never stand alone as a token in code.
# Deliberately conservative: keywords and plausible identifiers (`is`, `in`, `and`, `or`, `for`,
# `as`, `from`, `to`, `not`, `if`, `with`, `this`) are absent, because dropping a real
# commented-out statement is the expensive mistake and keeping one prose line is the cheap one.
_PROSE_WORDS = (
    "the an but which because however rather instead whether than its their there " "would should does was were been we you they our your etc"
).split()
_PROSE_WORD_RE = re.compile(r"(?<![\w.])(?:" + "|".join(_PROSE_WORDS) + r"|e\.g\.|i\.e\.)(?![\w])", re.IGNORECASE)
# A lone "a" needs its own pattern: as a word it is prose, but `a` is also an ordinary variable
# name, so require an article's shape - "a" followed by a word.
_PROSE_ARTICLE_RE = re.compile(r"(?<![\w.])a\s+[a-z]{2,}", re.IGNORECASE)
_COMMENT_LINE_RE = re.compile(r"^\s*(?://+|#)\s?(?P<body>.*)$")
# A sentence-ending period, anchored so that `...`, a decimal and a dotted identifier do not count.
_SENTENCE_END_RE = re.compile(r"[\w)\"'\]]\.$")
_STRING_LITERAL_RE = re.compile(r"\"[^\"]*\"|'[^']*'|`[^`]*`")
# A heading with a parenthesised gloss: `# Upsert (handles race conditions)`, `# Cost (USD)`, `# mover (stem-changing)`.
# Code is written `name(args)`; a bare word, a space, then `(` is how English glosses a term. Only a single bare
# word counts, so a dotted `obj.method (x)` or a chained `.agg (...)` is still judged as code.
_GLOSSED_WORD_RE = re.compile(r"^\s*[^\W\d]\w*\s+\(", re.UNICODE)


class BlameError(RuntimeError):
    """``git blame`` could not date a line, so the gate cannot tell a fresh TODO from a stale one."""


def _comment_body(line: str) -> "str | None":
    """The text of ``line`` with its comment marker stripped, or None if it is not a comment."""
    m = _COMMENT_LINE_RE.match(line)
    return m.group("body") if m else None


def _body_is_code(body: str, python: bool) -> bool:
    """True when a comment body that matched the call shape is really a statement, not a glossed heading.

    For Python the body must also parse: `# Upsert (handles race conditions at DB level too)` has
    the regex's shape but is not a statement. A leading `.` (a commented-out continuation of a
    method chain, `# .group_by(...).agg(...)`) is given a receiver before parsing.
    """
    if _GLOSSED_WORD_RE.match(body):
        return False
    if not python:
        return True
    text = body.strip().rstrip(";,").strip()
    if text.startswith("."):
        text = "_" + text
    try:
        tree = parse_text(text)
    except (SyntaxError, ValueError) as exc:
        logger.debug("could not parse comment body as code: %s", type(exc).__name__)
        return False
    if len(tree.body) != 1:
        return False
    stmt = tree.body[0]
    # A bare expression that is not a call computes nothing, so nobody commented it out:
    # `# rejected_invented(4) / rejected(7)` is a legend of status codes written in call syntax.
    # A tuple of calls (`# a(x), b(y),`) is a commented-out argument list and still counts.
    if not isinstance(stmt, ast.Expr):
        return True
    values = stmt.value.elts if isinstance(stmt.value, ast.Tuple) else [stmt.value]
    return bool(values) and all(isinstance(v, (ast.Call, ast.Await)) for v in values)


def _block_reads_as_prose(lines: Sequence[str], index: int) -> bool:
    """True when the contiguous comment block around ``lines[index]`` is English, not code.

    One line cannot answer this. ``# behavior_config.target_temporal_audit_unit ('s' / 'ms');``
    is indistinguishable from a call by structure alone, and so is
    ``# ErrorService.setUserId(null), AnalyticsService.setUserId(null),``. What separates them
    from real dead code is what surrounds them: commented-out code sits among more commented-out
    code, while a code-shaped sentence sits inside a paragraph.

    Measured across five repositories before this was added, the line-only rule matched 37
    comments, of which exactly one was actually commented-out code.
    """
    start = index
    while start > 0 and _comment_body(lines[start - 1]) is not None:
        start -= 1
    end = index
    while end + 1 < len(lines) and _comment_body(lines[end + 1]) is not None:
        end += 1
    for i in range(start, end + 1):
        body = (_comment_body(lines[i]) or "").strip()
        if not body:
            continue
        # Strip string literals first: `{ error: "email failed" }` is code whose payload happens
        # to be English, and that payload is not evidence about the line.
        stripped = _STRING_LITERAL_RE.sub("", body)
        if _SENTENCE_END_RE.search(stripped) or _PROSE_WORD_RE.search(stripped) or _PROSE_ARTICLE_RE.search(stripped):
            return True
    return False


def _markers_for(suffix: str) -> tuple[str, ...]:
    if suffix in _HASH_SUFFIXES:
        return ("#",)
    if suffix == ".sql":
        return ("--", "/*")
    return ("//", "/*")


def _line_comment(line: str, markers: Sequence[str]) -> Optional[str]:
    """The comment text on *line* (marker stripped), found outside quoted strings; a block-comment continuation
    line (leading ``*``) counts as a comment. ``None`` when the line carries no comment."""
    stripped = line.lstrip()
    if "/*" in markers and stripped.startswith("*") and not stripped.startswith("*/"):
        return stripped[1:]
    quote: Optional[str] = None
    i = 0
    while i < len(line):
        ch = line[i]
        if quote is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'`":
            quote = ch
        else:
            for marker in markers:
                if line.startswith(marker, i) and (marker != "#" or i == 0 or line[i - 1].isspace()):
                    text = line[i + len(marker) :]
                    return text.lstrip("/") if marker == "//" else text
        i += 1
    return None


def _python_comments(source: str) -> Optional[dict[int, str]]:
    """``{line: comment text}`` from the tokenizer (exact for Python), or ``None`` when it cannot tokenize."""
    out: dict[int, str] = {}
    if "#" not in source:  # no '#' means no comment: skip the tokenizer (it is the gate's hot loop); same result as the line scan
        return out
    try:
        for line, text in comment_tokens(source):
            out[line] = text[1:]
    except (tokenize.TokenError, IndentationError, SyntaxError) as exc:
        logger.debug("could not tokenize source for comments: %s", type(exc).__name__)
        return None
    return out


def _comments(path: Path, source: str, lines: Sequence[str]) -> dict[int, str]:
    if path.suffix == ".py":
        found = _python_comments(source)
        if found is not None:
            return found
    markers = _markers_for(path.suffix)
    out: dict[int, str] = {}
    for i, line in enumerate(lines, start=1):
        text = _line_comment(line, markers)
        if text is not None:
            out[i] = text
    return out


def _has_issue_ref(match: "re.Match[str]") -> bool:
    if match.group("ref"):
        return True
    lead = _LEADING_REF_RE.match(match.group("after"))
    if lead is None:
        return False
    return lead.group("key") is None or lead.group("key") not in _NOT_ISSUE_KEYS


# A sentence that puts something off: "not shown yet", "is a later change". `later` and `future` alone are mostly history.
_POSTPONED_RE = re.compile(
    r"\b(?:is|are|does|do)?\s*not (?:decoded|shown|rendered|displayed|sent|wired)(?: it)? yet\b|\bis a later change\b|\bcomes back the day\b"
    r"|\bwill be (?:shown|rendered|decoded|wired)\b|\bonce [^.]{1,60} is built\b|\bno (?:panel|screen) shows [^.]{1,60} yet\b",
    re.IGNORECASE,
)
#: Each alternative of the pattern above holds one of these; looking for five words is ten times as quick as the pattern over a whole file.
_POSTPONED_WORDS = (" yet", "a later change", "comes back the day", "will be ", "is built")


def _todo(comment: str) -> Optional["re.Match[str]"]:
    return _TODO_TEXT_RE.match(comment)


def _ranges(lines: Sequence[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for n in sorted(set(lines)):
        if out and n == out[-1][1] + 1:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out


def _git(repo_root: Path, *args: str) -> "subprocess.CompletedProcess[str]":
    """git through the ``_core`` runner; a missing git or a timeout surfaces as the ``OSError`` its callers report."""
    from ._core.errors import CoreError
    from ._core.git import git_text, run_git

    try:
        proc = run_git(repo_root, *args)
    except CoreError as exc:
        raise OSError(str(exc)) from exc
    return subprocess.CompletedProcess(proc.args, proc.returncode, git_text(proc.stdout), git_text(proc.stderr))


def _blame_times(repo_root: Path, rel_path: str, lines: Sequence[int]) -> dict[int, int]:
    """Return ``{line_number: author_time_epoch}`` for ``lines`` of ``rel_path``. Raises :class:`BlameError` when git fails."""
    if not lines:
        return {}
    times: dict[int, int] = {}
    spans = _ranges(lines)
    for start in range(0, len(spans), _BLAME_BATCH):
        args = ["blame", "--line-porcelain"]
        for a, b in spans[start : start + _BLAME_BATCH]:
            args += ["-L", f"{a},{b}"]
        args += ["--", rel_path]
        try:
            proc = _git(repo_root, *args)
        except OSError as exc:
            raise BlameError(f"{rel_path}: cannot run git blame: {exc}") from exc
        if proc.returncode != 0:
            raise BlameError(f"{rel_path}: git blame failed: {proc.stderr.strip()[:300]}")
        current_line: "int | None" = None
        for line in proc.stdout.splitlines():
            m = _BLAME_HEADER_RE.match(line)
            if m:
                current_line = int(m.group(1))
                continue
            if line.startswith("author-time ") and current_line is not None:
                times[current_line] = int(line.split()[1])
                current_line = None
    return times


def _times_or_error(repo_root: Path, wanted: "Mapping[str, Sequence[int]]") -> "dict[str, dict[int, int] | BlameError]":
    """What :func:`_blame_times` says about the lines of each file, or the error it raised; a few files at a time."""

    def ask(rel: str) -> "dict[int, int] | BlameError":
        try:
            return _blame_times(repo_root, rel, wanted[rel])
        except BlameError as exc:
            return exc

    if len(wanted) < 2:
        return {rel: ask(rel) for rel in wanted}
    with ThreadPoolExecutor(max_workers=min(_BLAMES_AT_ONCE, len(wanted))) as pool:
        return dict(zip(wanted, pool.map(ask, wanted)))


def _history_problem(repo_root: Path) -> Optional[str]:
    """Why ``git blame`` cannot give real ages here, or ``None``. A shallow clone attributes every line older than
    its boundary to the boundary commit, so every TODO looks as young as the newest commit and the gate passes."""
    try:
        proc = _git(repo_root, "rev-parse", "--is-shallow-repository")
    except OSError as exc:
        logger.debug("git history query failed, comment ages unknown: %s", type(exc).__name__)
        return f"{repo_root}: cannot run git ({exc}); comment ages are unknown, so nothing was checked."
    if proc.returncode != 0:
        return f"{repo_root}: not a git work tree ({proc.stderr.strip()[:200]}); comment ages are unknown, so nothing was checked."
    if proc.stdout.strip() == "true":
        return (
            f"{repo_root}: shallow clone. git blame dates every older line to the shallow boundary, so no TODO can "
            "look stale and this check would pass having checked nothing. Fetch full history (actions/checkout "
            "`fetch-depth: 0`, or `git fetch --unshallow`)."
        )
    return None


def _called_names(body: str) -> set[str]:
    """The names a code-shaped comment body calls (``self.stats.setdefault("k", 0)`` -> ``{"setdefault"}``)."""
    text = body.strip().rstrip(";,").strip()
    try:
        tree = parse_text("_" + text if text.startswith(".") else text)
    except (SyntaxError, ValueError) as exc:
        logger.debug("could not parse text for call names: %s", type(exc).__name__)
        return set()
    out: set[str] = set()
    for node in nodes_of(tree, ast.Call):
        if isinstance(node, ast.Call):
            func = node.func
            out.add(func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else "")
    return out - {""}


def _shapes_this_file_matches(source: str) -> frozenset[str]:
    """String literals naming a call this file looks for, when it is an AST analyser (imports ``ast``), else empty.

    Such a file labels each branch with the call shape it matches: ``# self.stats.setdefault("k", 0)`` above
    ``if node.func.attr == "setdefault"``, ``# Path.open(mode, buffering, ...)`` inside ``func.attr == "open"``. Those
    labels have exactly the shape of dead code, and the literal beside them is what tells them apart (pyutilz 635d0c5
    had to reword one to get past the gate). A file that only USES the name (``print``) has no such literal."""
    try:
        tree = parse_text(source)
    except (SyntaxError, ValueError) as exc:
        logger.debug("could not parse source for shapes: %s", type(exc).__name__)
        return frozenset()
    imports_ast = any(
        (isinstance(n, ast.Import) and any(a.name == "ast" for a in n.names)) or (isinstance(n, ast.ImportFrom) and n.module == "ast")
        for n in shared_walk(tree)
    )
    if not imports_ast:
        return frozenset()
    found: set[str] = set()
    for node in nodes_of(tree, ast.Constant):
        if isinstance(node.value, str) and node.value.isidentifier():
            found.add(node.value)
    return frozenset(found)


def _is_disabled_code(path: Path, file_lines: Sequence[str], index: int) -> bool:
    line = file_lines[index]
    if not (_COMMENTED_HASH_CALL_RE if path.suffix in _HASH_SUFFIXES else _COMMENTED_CODE_RE).match(line):
        return False
    return _body_is_code(_comment_body(line) or "", python=path.suffix == ".py") and not _block_reads_as_prose(file_lines, index)


def _may_hold_a_candidate(path: Path, source: str, file_lines: Sequence[str], postponed: bool) -> bool:
    """Whether the text of a Python file holds anything that is a candidate once it proves to be a comment; only then is the slow tokenizer needed."""
    if _TODO_AFTER_A_HASH_RE.search(source):
        return True
    if postponed:
        small = source.lower()
        if any(words in small for words in _POSTPONED_WORDS) and _POSTPONED_RE.search(source):
            return True
    return any(line.lstrip().startswith("#") and _is_disabled_code(path, file_lines, index) for index, line in enumerate(file_lines))


def _text_of(path: Path, unreadable: Optional[list[str]]) -> Optional[str]:
    """The text of *path*; ``None`` for a file that is no text and that *unreadable* now names."""
    try:
        return read_source(path)
    except SourceReadError as exc:
        if unreadable is not None:
            unreadable.append(f"{path}: cannot be read as text, so its comments were not checked: {exc}")
            return None
        return path.read_bytes().decode("utf-8", errors="replace")  # comment text only; a lossy decode cannot hide a marker


def _candidates(path: Path, require_issue_ref: bool, unreadable: Optional[list[str]] = None, postponed: bool = False) -> dict[int, tuple[str, str]]:
    source = _text_of(path, unreadable)
    if source is None:
        return {}
    file_lines = text_lines(source)
    out: dict[int, tuple[str, str]] = {}
    if path.suffix == ".py" and not _may_hold_a_candidate(path, source, file_lines, postponed):
        return out
    matched_shapes: Optional[frozenset[str]] = None
    for lineno, comment in sorted(_comments(path, source, file_lines).items()):
        line = file_lines[lineno - 1] if lineno - 1 < len(file_lines) else comment
        todo = _todo(comment)
        if todo or (postponed and _POSTPONED_RE.search(comment)):
            if not (todo and require_issue_ref and _has_issue_ref(todo)):
                out[lineno] = ("TODO" if todo else "postponed", line.strip()[:100])
            continue
        if lineno <= len(file_lines) and _is_disabled_code(path, file_lines, lineno - 1):
            if path.suffix == ".py":
                if matched_shapes is None:
                    matched_shapes = _shapes_this_file_matches(source)
                if _called_names(_comment_body(line) or "") & matched_shapes:
                    continue  # a label naming the call shape the code beside it matches, not a call somebody disabled
            out[lineno] = ("commented-out code", line.strip()[:100])
    return out


def _judged(path: Path, require_issue_ref: bool, allow_unparsed: bool, postponed: bool) -> "tuple[dict[int, tuple[str, str]], list[str]]":
    """The candidates of one file, and why it could not be read when that is a problem."""
    unreadable: "list[str]" = []
    return _candidates(path, require_issue_ref, None if allow_unparsed else unreadable, postponed), unreadable


# (rel path, line, kind, text, author time epoch)
_Dated = tuple[str, int, str, str, int]


def _scan(
    repo_root: Path,
    scan_dirs: Iterable[str],
    *,
    suffixes: Sequence[str],
    require_issue_ref: bool,
    skip_dirs: Iterable[str],
    allow_unparsed: bool = True,
    min_files: int = 0,
    postponed: bool = False,
) -> tuple[list[str], list[_Dated]]:
    """Every candidate comment with its ``git blame`` author time, plus the problems that kept a line from being dated."""
    skip_dirs = list(skip_dirs)  # consumed on more than one path below; a generator would be empty the second time
    problems: list[str] = []
    dated: list[_Dated] = []
    root = Path(repo_root)
    history = _history_problem(root)
    if history is not None:
        return [history], []
    patterns = tuple(f"*{s}" for s in suffixes)
    scanned = 0
    for d in scan_dirs:
        base = root / d
        if not base.is_dir():
            problems.append(f"{d}: scan directory does not exist under {display_root(root)}; nothing in it was checked. Fix scan_dirs.")
            continue
        try:
            files = list(iter_files(base, patterns, exclude=frozenset(skip_dirs), include_untracked=False, use_git=True))
        except CorpusError as exc:
            problems.append(f"{d}: {exc}")
            continue
        scanned += len(files)
        judged = facts_of_files(files, lambda path: _judged(path, require_issue_ref, allow_unparsed, postponed), root)
        found = [(path.relative_to(root).as_posix() if candidates else "", candidates, unreadable) for path, (candidates, unreadable) in zip(files, judged)]
        answers = _times_or_error(root, {rel: sorted(candidates) for rel, candidates, _ in found if candidates})
        for rel, candidates, unreadable in found:
            problems += unreadable
            if candidates:
                _date(rel, candidates, answers[rel], problems, dated)
    problems += _floor_problems(root, scanned, min_files)
    return problems, dated


def _date(rel: str, candidates: "Mapping[int, tuple[str, str]]", times: "dict[int, int] | BlameError", problems: "list[str]", dated: "list[_Dated]") -> None:
    """Put the candidate comments of one file into *dated*, and into *problems* what has no date."""
    if isinstance(times, BlameError):
        problems.append(f"{times}; its {len(candidates)} candidate comment(s) could not be dated.")
        return
    for lineno, (kind, text) in sorted(candidates.items()):
        stamp = times.get(lineno)
        if stamp is None:
            problems.append(f"{rel}:{lineno}: git blame returned no date for this line - `{text}`.")
        else:
            dated.append((rel, lineno, kind, text, stamp))


def _floor_problems(root: Path, scanned: int, min_files: int) -> list[str]:
    """A scan that read fewer files than *min_files* checked nothing, so its silence proves nothing."""
    if scanned >= min_files:
        return []
    return [f"only {scanned} file(s) under {display_root(root)}; expected at least {min_files} -- the scan is reading nothing"]


def _stale(dated: Sequence[_Dated], max_age_days: int, now: float) -> list[str]:
    out = []
    for rel, lineno, kind, text, stamp in dated:
        age = (now - stamp) / 86400.0
        if age > max_age_days:
            out.append(f"{rel}:{lineno}: {kind} {int(age)} days old - `{text}`. Do it, delete it, or " f"reference the issue that tracks it.")
    return out


def _going_stale(dated: Sequence[_Dated], max_age_days: int, warn_days: int, now: float) -> list[str]:
    """Comments not older than ``max_age_days`` yet that will be within ``warn_days`` days from ``now``."""
    if warn_days <= 0:
        return []
    out = []
    for rel, lineno, kind, text, stamp in dated:
        age = (now - stamp) / 86400.0
        if max_age_days - warn_days < age <= max_age_days:
            due = datetime.fromtimestamp(stamp + max_age_days * 86400, tz=timezone.utc).date().isoformat()
            out.append(
                f"{rel}:{lineno}: {kind} goes stale on {due} ({int(age)} of {max_age_days} days) - `{text}`. "
                "Do it, delete it, or reference the issue that tracks it."
            )
    return out


def find_stale_comments(
    repo_root: Path,
    scan_dirs: Iterable[str],
    *,
    max_age_days: int = 30,
    suffixes: Sequence[str] = _DEFAULT_SUFFIXES,
    require_issue_ref: bool = True,
    skip_dirs: Iterable[str] = DEFAULT_SKIP_DIRS,
    now: Optional[float] = None,
) -> list[str]:
    """Return one problem string per TODO/commented-out call older than ``max_age_days``.

    A TODO carrying an issue reference right after its marker (``TODO(#12)``, ``TODO(topic)``, ``TODO: #12``,
    ``TODO ABC-12``, a URL) is exempt when ``require_issue_ref`` is true: it is a tracked promise rather than a
    note to nobody. Trailing comments count. Only tracked files are scanned (an untracked file has no age).

    The gate reports, rather than passes, whatever stops it from dating a line: a scan directory that does not
    exist, a root that is not a git work tree, a shallow clone, and a ``git blame`` that fails. ``now`` (epoch
    seconds) freezes the clock; the default is the real one.
    """
    problems, dated = _scan(repo_root, scan_dirs, suffixes=suffixes, require_issue_ref=require_issue_ref, skip_dirs=skip_dirs)
    return problems + _stale(dated, max_age_days, utc_now().timestamp() if now is None else now)


def find_comments_going_stale(
    repo_root: Path,
    scan_dirs: Iterable[str],
    *,
    max_age_days: int = 30,
    warn_days: int = 7,
    suffixes: Sequence[str] = _DEFAULT_SUFFIXES,
    require_issue_ref: bool = True,
    skip_dirs: Iterable[str] = DEFAULT_SKIP_DIRS,
    now: Optional[float] = None,
) -> list[str]:
    """Advisory: one line per TODO/commented-out call that is not stale yet but crosses ``max_age_days`` within
    ``warn_days`` days, naming ``file:line`` and the UTC date it goes stale. Never a failure; a line that cannot be
    dated is left to :func:`find_stale_comments`, which reports it."""
    _, dated = _scan(repo_root, scan_dirs, suffixes=suffixes, require_issue_ref=require_issue_ref, skip_dirs=skip_dirs)
    return _going_stale(dated, max_age_days, warn_days, utc_now().timestamp() if now is None else now)


def assert_no_stale_todos(
    repo_root: Path,
    scan_dirs: Iterable[str],
    *,
    max_age_days: int = 30,
    require_issue_ref: bool = True,
    suffixes: Sequence[str] = _DEFAULT_SUFFIXES,
    skip_dirs: Iterable[str] = DEFAULT_SKIP_DIRS,
    warn_days: int = 7,
    now: Optional[float] = None,
    allow_unparsed: bool = True,
    min_files: int = 0,
    postponed: bool = False,
) -> list[str]:
    """Fail on any TODO or commented-out call older than ``max_age_days``, and on anything that kept a line from
    being dated (see :func:`find_stale_comments`).

    ``allow_unparsed=True`` (the default, and the behaviour before this parameter existed) scans a file that cannot be
    read as text with a lossy decode, so its comments are still checked. ``False`` reports such a file as a problem.

    ``postponed=True`` also dates a sentence that puts something off without a marker ("is not shown yet", "is a later change").
    It is off by default: about one in three states a standing decision, which then has to be worded as one.

    With ``warn_days > 0``, comments that go stale within that many days are emitted as one
    :class:`StaleCommentAdvisory` each (shown even under ``-W error``, never raised) and returned (see :func:`find_comments_going_stale`); they never fail the test. ``warn_days=0`` returns ``[]``.
    """
    import pytest

    at = utc_now().timestamp() if now is None else now
    problems, dated = _scan(
        repo_root,
        scan_dirs,
        suffixes=suffixes,
        require_issue_ref=require_issue_ref,
        skip_dirs=skip_dirs,
        allow_unparsed=allow_unparsed,
        min_files=min_files,
        postponed=postponed,
    )
    problems += _stale(dated, max_age_days, at)
    advisories = _going_stale(dated, max_age_days, warn_days, at)
    with warnings.catch_warnings():
        warnings.simplefilter("always", StaleCommentAdvisory)  # ahead of a blanket "error" filter, for this block only
        for line in advisories:
            warnings.warn(f"stale-comment early warning: {line}", StaleCommentAdvisory, stacklevel=2)
    if problems:
        pytest.fail(f"{len(problems)} stale comment(s) older than {max_age_days} days:\n  " + "\n  ".join(problems))
    return advisories


def _configured(repo_root: Path) -> dict:
    """The repo's own ``[tool.py_ci_shared.gates.stale_comment_age]`` table (``scan_dirs``, ``max_age_days``, ``warn_days``),
    or ``{}``: the summary then judges the same scope and limits as the consumer's gate."""

    pyproject = repo_root / "pyproject.toml"
    if not pyproject.is_file():
        return {}
    data = toml_of(read_source(pyproject))
    table = data.get("tool", {}).get("py_ci_shared", {}).get("gates", {}).get("stale_comment_age", {})
    return table if isinstance(table, dict) else {}


def stale_warning_summary(
    repos: Sequence[Path],
    *,
    scan_dirs: Optional[Sequence[str]] = None,
    max_age_days: Optional[int] = None,
    warn_days: Optional[int] = None,
    now: Optional[float] = None,
) -> tuple[list[str], int]:
    """``(lines, repos that could not be checked)``: per checked-out repo, how many comments go stale within the warning
    window and how many already are, then a ``stale-comment early warnings: N`` total.

    The early warning is a pytest warning a consumer's CI prints and nobody reads; this counts the same thing from a
    checkout (consumer-pins-style jobs clone every consumer anyway), so the number is in one report. Scan dirs and limits
    come from the arguments, else the repo's own gate table, else ``["."]``, 30 and 7 days. A repo whose comments cannot be
    dated (shallow clone, not a git tree, missing scan dir) is listed as not checked and counted, never as zero.
    """
    at = utc_now().timestamp() if now is None else now
    lines: list[str] = []
    total = unchecked = 0
    for repo in repos:
        root = Path(repo)
        cfg = _configured(root)
        dirs = list(scan_dirs) if scan_dirs is not None else list(cfg.get("scan_dirs") or ["."])
        limit = int(max_age_days if max_age_days is not None else cfg.get("max_age_days", 30))
        window = int(warn_days if warn_days is not None else cfg.get("warn_days", 7))  # 0 is a legitimate window, not a request for the default
        problems, dated = _scan(root, dirs, suffixes=_DEFAULT_SUFFIXES, require_issue_ref=True, skip_dirs=DEFAULT_SKIP_DIRS)
        if problems and not dated:
            unchecked += 1
            lines.append(f"{root.name}: not checked - {problems[0]}")
            continue
        soon, stale = len(_going_stale(dated, limit, window, at)), len(_stale(dated, limit, at))
        total += soon
        note = f"; {len(problems)} line(s) could not be dated" if problems else ""
        lines.append(f"{root.name}: {soon} going stale within {window} days, {stale} already older than {limit} days{note}")
    lines.append(f"stale-comment early warnings: {total}" + (f" ({unchecked} repo(s) not checked)" if unchecked else ""))
    return lines, unchecked


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``python -m py_ci_shared.stale_comment_age --stale-warning-summary REPO [REPO ...]``: 0, or 1 when a repo could
    not be checked."""
    import argparse

    parser = argparse.ArgumentParser(prog="python -m py_ci_shared.stale_comment_age", description=main.__doc__)
    parser.add_argument("--stale-warning-summary", nargs="+", metavar="REPO", required=True, help="checked-out repos (full history) to count")
    parser.add_argument(
        "--scan-dir", action="append", default=None, help="directory to scan in every repo (repeatable; default: the repo's gate table, else .)"
    )
    parser.add_argument("--max-age-days", type=int, default=None)
    parser.add_argument("--warn-days", type=int, default=None)
    args = parser.parse_args(argv)
    lines, unchecked = stale_warning_summary(
        [Path(p) for p in args.stale_warning_summary], scan_dirs=args.scan_dir, max_age_days=args.max_age_days, warn_days=args.warn_days
    )
    write_text("".join(line + "\n" for line in lines))
    return 1 if unchecked else 0


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
