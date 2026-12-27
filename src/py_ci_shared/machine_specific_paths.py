"""Paths and connection strings that only exist on the machine that wrote them.

A path baked in from whoever's machine wrote the file breaks for everyone else, and usually not loudly: a model cache
pinned to ``D:\\.cache\\stanza`` makes every other machine silently re-download gigabytes into a different directory;
a script defaulting to another user's ``C:\\Users\\<name>\\...`` fails on the first open; a DSN with credentials
pasted into twenty scripts drifts the moment the canonical one changes (two of them already disagreed on the port).

Four rules, over string literals in ``.py`` files (docstrings and comments excluded) and over the non-comment text of
config files (``.yml``/``.yaml``/``.toml``/``.cfg``/``.ini``):

* ``user-home-path``: ``C:\\Users\\<name>``, ``/home/<name>/``, ``/Users/<name>/`` for a real-looking name
  (placeholders such as ``<user>``, ``{user}``, ``$USER``, ``runner``, ``runneradmin`` are not names);
* ``drive-path``: an absolute path on a non-system drive, ``D:\\...`` through ``Z:\\...``;
* ``model-cache-path``: a hardcoded ``.cache/huggingface|torch|stanza`` or ``stanza_resources`` directory, which
  bypasses ``HF_HOME``/``TORCH_HOME``/the project's resolver;
* ``db-url``: a database URL carrying inline credentials (``postgresql://user:pass@host``).

Markdown and test directories are not scanned by default (examples there are prose or subjects of a test). A line
carrying ``# machine-path-ok`` is an explicit opt-out, and *allow* takes regexes matched against the flagged text.

Usage::

    from py_ci_shared.machine_specific_paths import assert_no_machine_specific_paths

    def test_no_machine_specific_paths():
        assert_no_machine_specific_paths(REPO, baseline_path=HERE / "_machine_paths_baseline.json")
"""

from __future__ import annotations

import ast
import re
from bisect import bisect_right
from itertools import accumulate
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Optional, Union

from ._core.node_index import docstring_ids
from ._core import Finding, ParsedFile, SourceProblem
from ._core.node_index import walk as _fast_walk
from ._core.source import source_lines, text_lines
from ._core.markers import has_marker, own_lines
from ._gate_report import TextFile, read_text_corpus, report, skip_set
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ScanResult
from ._gate_report import tree_check

__all__ = ["DEFAULT_CONFIG_PATTERNS", "REFRESH_FLAG", "RULES", "find_machine_specific_paths", "assert_no_machine_specific_paths"]

REFRESH_FLAG = "--refresh-machine-paths-baseline"
MARKER = "machine-path-ok"
DEFAULT_CONFIG_PATTERNS: tuple[str, ...] = ("*.yml", "*.yaml", "*.toml", "*.cfg", "*.ini", "*.env", "*.json", "*.sh", "*.ps1")
PLACEHOLDER_USERS = frozenset(
    {"user", "username", "users", "you", "me", "name", "runner", "runneradmin", "public", "default", "all users", "someone", "example", "xxx", "foo", "shared"}
)
_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"
RULES: dict[str, re.Pattern[str]] = {
    "user-home-path": re.compile(rf"(?i)(?:\b[a-z]:[\\/]+users[\\/]+({_NAME}))|(?:(?<![\w.~-])/(?:home|Users)/({_NAME})(?=/))"),
    "model-cache-path": re.compile(r"(?i:\.cache[\\/]+(?:huggingface|torch|stanza)\b)|(?:^|[\\/])stanza_resources(?![\w])"),
    "db-url": re.compile(
        r"(?i)\b[a-z][a-z0-9]*(?:\+[a-z0-9]+)*://([^\s'\"/@:*\\^$()\[\]{}|?]+):([^\s'\"/@*\\]+)@"
    ),  # any scheme: a pasted DSN of any service leaks
    "drive-path": re.compile(r"(?<![A-Za-z0-9])[D-Zd-z]:[\\/]+[\w.$~-]"),
}
_PLACEHOLDER_SECRET = re.compile(r"[<>{}$%*]|^\.\.\.$")
_MAX_SHOWN = 100


def _finding(rel: str, line: int, rule: str, shown: str) -> Finding:
    """A finding whose baseline key names the file and a digest of the matched text, never the text: the text IS a
    machine-specific path, and a baseline carrying one fails baseline_hygiene's absolute-path rule by design."""
    import hashlib

    digest = hashlib.sha256(shown.encode("utf-8")).hexdigest()[:16]
    return Finding(rel, line, rule, shown, key=f"{rule}::{rel}::{digest}")


#: A regular expression's source (``r"\d:\d\d|\Z"``) can look like a drive path; such strings are not paths.
_REGEX_SOURCE = re.compile(r"\(\?[:P!=<]|\[\^|\\[dswDSW][+*?{\\]|\|\\Z")
_WORKFLOW_DIR = ".github/"
#: Every rule needs one of these in the text (a drive letter and a slash, a scheme separator, a home directory, a cache or resources directory), so a
#: text with none of them has no hit and skips the five rule scans: most lines of a large config corpus.
_CANDIDATE = re.compile(r"(?i)[a-z]:[\\/]|://|/(?:home|users)/|\.cache|stanza_resources")


def _hits(text: str, allow: Sequence[re.Pattern[str]], *, workflow: bool = False) -> Iterator[tuple[int, str, str]]:
    """``(offset, rule, matched text)`` for every rule match in *text* that is not a placeholder or allowed.

    A drive-path match inside a more specific match (a user home or a model cache on that drive) is not repeated."""
    if not _CANDIDATE.search(text) or _REGEX_SOURCE.search(text):
        return
    spans: list[tuple[int, int]] = []
    for rule, pattern in RULES.items():
        if rule == "db-url" and workflow:
            continue  # CI service containers are created by the workflow itself, with credentials it chose
        for m in pattern.finditer(text):
            if rule == "user-home-path":
                name = (m.group(1) or m.group(2) or "").lower()
                if name in PLACEHOLDER_USERS:
                    continue
            if rule == "db-url" and (_PLACEHOLDER_SECRET.search(m.group(2)) or m.group(2).lower() in ("password", "pass", "secret", "pwd")):
                continue
            if rule == "drive-path" and any(a <= m.start() < b + 4 for a, b in spans):
                continue
            end = text.find("\n", m.end())
            shown = text[m.start() : end if end != -1 else len(text)].strip()
            shown = re.split(r"['\"\s]", shown, maxsplit=1)[0] if rule != "db-url" else m.group(0)
            if any(a.search(shown) for a in allow):
                continue
            spans.append((m.start() - 3, m.start() + len(shown)))
            yield m.start(), rule, shown[:_MAX_SHOWN]


def _literal_texts(tree: ast.AST) -> dict[int, str]:
    """``{id(node): text}`` for each str or bytes constant and each ``+`` chain of them (``"D:" + "\\data"``), from one pass.

    Children are read before their parent (the breadth-first walk reversed), so a ``+`` chain costs one step per operator; reading each node on
    its own instead goes over every subtree again and is quadratic on a long chain.
    """
    out: dict[int, str] = {}
    for node in reversed(list(_fast_walk(tree))):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                out[id(node)] = node.value
            elif isinstance(node.value, bytes):
                out[id(node)] = node.value.decode("latin-1")
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = out.get(id(node.left)), out.get(id(node.right))
            if left is not None and right is not None:
                out[id(node)] = left + right
    return out


def _python_findings(parsed: ParsedFile, allow: Sequence[re.Pattern[str]]) -> list[Finding]:
    docstrings = docstring_ids(parsed.tree)
    lines = parsed.lines
    out: list[Finding] = []
    seen: set[tuple[int, str, str]] = set()
    texts = _literal_texts(parsed.tree)
    for node in _fast_walk(parsed.tree):
        text = texts.get(id(node))
        if text is None or id(node) in docstrings or not isinstance(node, (ast.Constant, ast.BinOp)):
            continue
        for offset, rule, shown in _hits(text, allow):
            line = node.lineno + text.count("\n", 0, offset)
            if has_marker(lines, MARKER, *own_lines(node), bare=True) or (line, rule, shown) in seen:
                continue
            seen.add((line, rule, shown))
            out.append(_finding(parsed.rel, line, rule, shown))
    return out


def _strip_config_comment(line: str) -> str:
    stripped = line.lstrip()
    if stripped.startswith(("#", ";")):
        return ""
    cut = line.find(" #")
    return line if cut == -1 else line[:cut]


#: Characters ``re.IGNORECASE`` folds onto an ASCII letter (the Kelvin sign, the long s, the dotless and the dotted capital i), which a plain ``lower()`` does not: a text holding one is searched with the regular expression itself.
_FOLDS_ONTO_ASCII = ("\u212a", "\u017f", "\u0131", "\u0130")
#: Lowercase spellings that start a :data:`_CANDIDATE` match, each found with ``str.find``: a colon followed by a slash or a backslash covers a drive letter and ``://``.
_CANDIDATE_NEEDLES = (":/", ":" + chr(92), "/home/", "/users/", ".cache", "stanza_resources")


#: UTF-8 spellings of :data:`_FOLDS_ONTO_ASCII`; each starts with a lead byte, so a match is always a whole character.
_FOLD_BYTES = tuple(char.encode("utf-8") for char in _FOLDS_ONTO_ASCII)


def _find_all(haystack: "Union[str, bytes]", needle: "Union[str, bytes]", into: "list[int]") -> None:
    at = haystack.find(needle)  # type: ignore[arg-type]
    while at != -1:
        into.append(at)
        at = haystack.find(needle, at + 1)  # type: ignore[arg-type]


def _candidate_offsets_of_bytes(text: str) -> "Optional[list[int]]":
    """:func:`_candidate_offsets` of a non-ASCII *text* from its UTF-8 bytes: ``bytes.lower`` folds ASCII letters only, which is all a needle is made of, and costs a quarter of ``str.lower`` on a text of 2-byte characters (``labels_ru.json``: 10 MB). None when the text has a character that folds onto an ASCII letter or cannot be encoded: the caller reads it the long way."""
    try:
        data = text.encode("utf-8")
    except (
        UnicodeEncodeError
    ):  # best-effort: a lone surrogate (an undecodable byte kept by an error handler) has no UTF-8 spelling; the caller reads the text through the str route, which finds the same candidates
        return None
    if any(fold in data for fold in _FOLD_BYTES):
        return None
    lowered = data.lower()
    found: list[int] = []
    for needle in _CANDIDATE_NEEDLES:
        _find_all(lowered, needle.encode("ascii"), found)
    if not found:
        return []
    found.sort()
    offsets: list[int] = []
    done_bytes = done_chars = 0
    for at in found:  # a needle starts with an ASCII character, so every byte offset is a character boundary
        done_chars += len(data[done_bytes:at].decode("utf-8"))
        done_bytes = at
        offsets.append(done_chars)
    return offsets


def _candidate_offsets(text: str) -> "list[int]":
    """Offsets inside every :data:`_CANDIDATE` match of *text*, and possibly inside a few more (a colon that no letter precedes): the lines to read, never fewer.

    The expression is the cost of this gate on a large corpus (17.6 s over the 176 MB of JSON, YAML and scripts of autopsia, 18,743 matches): a case-insensitive alternation is tried at every character. Six ``str.find`` loops over the
    lower-cased text find the same places at memory speed. The lower-cased text is used only when it is as long as the original and no character folds onto an ASCII letter, so every offset is the original's. A text of non-ASCII
    characters (158 of the 176 MB) is searched as UTF-8 bytes instead, where lowering and ``find`` run on bytes.
    """
    if not text.isascii():
        by_bytes = _candidate_offsets_of_bytes(text)
        if by_bytes is not None:
            return by_bytes
        if any(char in text for char in _FOLDS_ONTO_ASCII):
            return [m.start() for m in _CANDIDATE.finditer(text)]
    lowered = text.lower()
    if len(lowered) != len(text):
        return [m.start() for m in _CANDIDATE.finditer(text)]
    offsets: list[int] = []
    for needle in _CANDIDATE_NEEDLES:
        _find_all(lowered, needle, offsets)
    return offsets


def _line_numbers_at(offsets: "list[int]", lines_with_ends: "Sequence[str]") -> "list[int]":
    """1-based numbers of the lines that hold the character *offsets*, in order."""
    starts = [0, *accumulate(map(len, lines_with_ends))]  # one start per line (the last entry is the text's end, no line begins there)
    starts.pop()
    return sorted({bisect_right(starts, offset) for offset in offsets})


def _config_findings(tf: TextFile, allow: Sequence[re.Pattern[str]]) -> list[Finding]:
    out: list[Finding] = []
    offsets = _candidate_offsets(tf.text)
    if not offsets:
        return out  # nearly every file: the lines are cut only for a file that has a candidate
    candidates = _line_numbers_at(offsets, source_lines(tf.text))
    lines = text_lines(tf.text)
    for number in candidates:
        raw = lines[number - 1]
        if has_marker(lines, MARKER, number, bare=True):
            continue
        for _, rule, shown in _hits(_strip_config_comment(raw), allow, workflow=tf.rel.startswith(_WORKFLOW_DIR)):
            out.append(_finding(tf.rel, number, rule, shown))
    return out


def _collect_check(
    root: Union[str, Path],
    *,
    config_patterns: Sequence[str],
    allow: Iterable[str],
    skip_dir_names: Iterable[str],
    include_tests: bool,
    use_git: Optional[bool],
) -> FileCheck:
    skip = skip_set(skip_dir_names, include_tests=include_tests)
    allowed = [re.compile(a) for a in allow]
    findings: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        findings.extend(_python_findings(parsed, allowed))

    def finish(scan: ScanResult) -> "tuple[list[Finding], int, list[SourceProblem]]":
        nonlocal findings
        problems = list(scan.unparsed)
        count = scan.parsed_count
        if config_patterns:
            corpus = read_text_corpus(root, patterns=config_patterns, skip=skip, use_git=use_git)
            findings += [f for tf in corpus.files for f in _config_findings(tf, allowed)]
            problems += corpus.unreadable
            count += len(corpus.files)
        return sorted(findings, key=lambda f: (f.path, f.line, f.rule)), count, problems

    return tree_check(root, visit, finish, skip=skip, use_git=use_git)


def _find_check(
    root: Union[str, Path],
    *,
    config_patterns: Sequence[str] = DEFAULT_CONFIG_PATTERNS,
    allow: Iterable[str] = (),
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def verdict(result: "tuple[list[Finding], Any, list[SourceProblem]]") -> "list[Finding]":
        findings, _, problems = result
        return findings + [p.to_finding() for p in problems]

    return _collect_check(root, config_patterns=config_patterns, allow=allow, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git).then(
        verdict
    )


def find_machine_specific_paths(
    root: Union[str, Path],
    *,
    config_patterns: Sequence[str] = DEFAULT_CONFIG_PATTERNS,
    allow: Iterable[str] = (),
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every machine-specific path or credentialed DB URL under *root*, plus one ``unparsed-file`` finding per file
    that could not be read or parsed."""
    return run_check(
        _find_check(root, config_patterns=config_patterns, allow=allow, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git)
    )


def _assert_check(
    root: Union[str, Path],
    *,
    config_patterns: Sequence[str] = DEFAULT_CONFIG_PATTERNS,
    allow: Iterable[str] = (),
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def verdict(result: Any) -> "None":
        findings, count, problems = result
        report(
            findings,
            gate="machine-specific-paths",
            flag=REFRESH_FLAG,
            guidance="resolve the location at runtime (env var, settings object, Path.home(), platformdirs) instead of pasting it; accept one with `# machine-path-ok: <reason>`",
            parsed_count=count,
            problems=[] if allow_unparsed else problems,
            min_files=min_files,
            root=root,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
        )

    return _collect_check(root, config_patterns=config_patterns, allow=allow, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git).then(
        verdict
    )


@checked_per_file(_assert_check)
def assert_no_machine_specific_paths(
    root: Union[str, Path],
    *,
    config_patterns: Sequence[str] = DEFAULT_CONFIG_PATTERNS,
    allow: Iterable[str] = (),
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a finding (new against *baseline_path* when given), on fewer than *min_files* files read, and on any
    unreadable or unparsable file. Refresh with ``--refresh-machine-paths-baseline``."""
    run_check(
        _assert_check(
            root,
            config_patterns=config_patterns,
            allow=allow,
            skip_dir_names=skip_dir_names,
            include_tests=include_tests,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
            use_git=use_git,
        )
    )
