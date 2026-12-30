"""A comment that names a repo path under a tooling root (``tool/``, ``scripts/``, ``.githooks/``...) names one that exists.

A Flutter app's ``pubspec.yaml`` said ``# bumped by tool/check-core-pin.sh``; the script had never been committed under
that name, so a reader looking for the guard found nothing and nobody noticed for months. A path in a comment is a claim
a machine can check: does ``<repo root>/<path>`` exist?

What is read as a comment:

* ``#`` lines (whole-line, after indentation; a ``#!`` shebang is skipped) in ``.sh``/``.bash``/``.yaml``/``.yml``/
  ``.toml``/``.cfg``/``.ini`` files, ``Dockerfile*`` and extensionless files under a tooling root that start with ``#!``;
* ``//`` and ``///`` lines in ``.dart``/``.js``/``.ts`` files;
* Python comment tokens and bare string statements (docstrings), read through the tokenizer and ``ast``, so a ``#``
  inside a string is not a comment. A ``.py`` file that does not parse is reported, never skipped.

A path token starts at a tooling root (:data:`DEFAULT_ROOTS`) not preceded by a path character, e.g. ``tool/x.sh`` but
not ``lib/tool/x.sh``; trailing ``.``, ``,``, ``:``, ``-`` are stripped. A token followed by a glob or template character
(``*``, ``<``, ``{``, ``$``) is a pattern, not a path, and is skipped, and so is a line in the past tense about a file
("was", "used to", "renamed", "removed", "formerly", "deleted", "retired", "no longer"): history may name what is gone.

A document of a sibling repository is named with that repository in front, ``backend: docs/plan.md``, and the path exists there:
*siblings* maps such a name to its checkout, and *sibling_ref* says at which commit (``origin/master``, without a fetch). Give *roots*
``("docs", "design", "audits")`` besides, and a silent reference to a document next door is a finding like any other missing path.
Without the checkout the reference is counted in the note of the passing gate.

Usage in a consumer's meta test::

    from py_ci_shared.comment_repo_paths import assert_comment_repo_paths

    def test_comment_repo_paths():
        assert_comment_repo_paths(REPO_ROOT)
"""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from ._core.folders import Listing, files_there
from ._core.corpus import one_path
from ._core.source import text_lines
from ._core import (
    DEFAULT_EXCLUDE,
    Finding,
    exists_exact_case,
    ParsedFile,
    ScanResult,
    SourceError,
    SourceProblem,
    iter_files,
    parse_source,
    read_text_if_not_binary,
    relative_posix,
    shown_path,
)
from ._core.visit_cache import facts_of_files
from ._core.git import git_text, run_git
from ._core.outcome import add_note
from ._gate_run import enforce_findings
from ._core.vocabulary import HASH_COMMENT_SUFFIXES
from ._core.perfile import FileCheck, checked_per_file, run_check
from .phantom_code_references import python_comment_lines

__all__ = ["DEFAULT_ROOTS", "REFRESH_FLAG", "RULE", "assert_comment_repo_paths", "find_comment_repo_path_problems"]

RULE = "comment-repo-path"
GATE = "comment_repo_paths"
REFRESH_FLAG = "--refresh-comment-repo-paths-baseline"
DEFAULT_ROOTS: tuple[str, ...] = ("tool", "tools", "scripts", ".githooks", ".github/scripts")
_HASH_SUFFIXES = HASH_COMMENT_SUFFIXES | {".bash", ".toml", ".cfg", ".ini"}
_SLASH_SUFFIXES = frozenset({".dart", ".js", ".ts"})
_PATTERNS = ("*.py", "*.sh", "*.bash", "*.yaml", "*.yml", "*.toml", "*.cfg", "*.ini", "Dockerfile*", "*.dart", "*.js", "*.ts")
#: Directories a Flutter/Node/Python checkout generates; never a source of claims.
_EXCLUDE = DEFAULT_EXCLUDE | frozenset({".dart_tool", ".pub-cache", "env", ".env"})
_HISTORICAL = re.compile(r"\b(?:was|used\s+to|renamed|removed|formerly|deleted|retired|no\s+longer)\b", re.IGNORECASE)
_PATTERN_NEXT = frozenset("*<{$")
_STRIP = ".,:;-"
_EMPTY_TREE = ast.Module(body=[], type_ignores=[])


def _token_re(roots: Sequence[str]) -> "re.Pattern[str]":
    alts = "|".join(re.escape(r.strip("/")) for r in sorted(roots, key=len, reverse=True))
    return re.compile(r"(?<![\w/.$-])(?:" + alts + r")/[\w.-]+(?:/[\w.-]+)*")


def _text_comments(source: str, markers: tuple[str, ...]) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for lineno, line in enumerate(text_lines(source), start=1):
        stripped = line.lstrip()
        if stripped.startswith(markers) and not stripped.startswith("#!"):
            out.append((lineno, stripped))
    return out


def _markers(path: Path, rel: str, source: str, roots: Sequence[str]) -> Optional[tuple[str, ...]]:
    """The comment markers of *path*'s language, or None when it is not a file this gate reads."""
    if path.suffix in _HASH_SUFFIXES or path.name.startswith("Dockerfile"):
        return ("#",)
    if path.suffix in _SLASH_SUFFIXES:
        return ("//",)
    if not path.suffix and any(rel.startswith(r.strip("/") + "/") for r in roots) and source.startswith("#!"):
        return ("#",)
    return None


@dataclass
class _Siblings:
    """The other repositories that comments may name, and the files each one has at *ref*."""

    checkouts: Mapping[str, Path]
    ref: str
    files: dict[str, Optional[frozenset[str]]] = field(default_factory=dict)
    unread: list[str] = field(default_factory=list)

    def _has(self, name: str, token: str) -> Optional[bool]:
        if name not in self.files:
            listed = run_git(self.checkouts[name], "ls-tree", "-r", "-t", "--name-only", self.ref) if self.checkouts[name].is_dir() else None
            self.files[name] = frozenset(git_text(listed.stdout).splitlines()) if listed is not None and listed.returncode == 0 else None
        files = self.files[name]
        return None if files is None else token.rstrip("/") in files

    def fault(self, before: str, token: str, where: str) -> Optional[str]:
        """What is wrong with the missing path *token* after the words *before*; None when a sibling has it."""
        sentence = re.split(r"[.;]\s", before)[-1]
        named = [name for name in self.checkouts if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", sentence, re.IGNORECASE)]
        if not named:
            return f"names `{token}`, which does not exist under the repo root"
        has = self._has(named[-1], token)
        if has is None:
            self.unread.append(f"{where} ({named[-1]}: {token})")
        return f"names `{token}`, which {named[-1]} does not have at {self.ref}" if has is False else None


def _paths_in(text: str, pattern: "re.Pattern[str]") -> list[tuple[str, str]]:
    """``(what stands before it, path)`` for every path of the line."""
    if "/" not in text:  # every match of the pattern contains a '/': a text without one has no path, so the two regexes are skipped
        return []
    if _HISTORICAL.search(text):
        return []
    out: list[tuple[str, str]] = []
    for m in pattern.finditer(text):
        if m.end() < len(text) and text[m.end()] in _PATTERN_NEXT:
            continue
        token = m.group(0).rstrip(_STRIP)
        if "/" in token and token.split("/", 1)[1]:
            out.append((text[: m.start()], token))
    return out


def _candidates(repo_root: Path, roots: Sequence[str], use_git: Optional[bool]) -> list[Path]:
    patterns = _PATTERNS + tuple(f"{r.strip('/')}/*" for r in roots)
    return iter_files(repo_root, patterns, exclude=_EXCLUDE, use_git=use_git)


def _relative_roots(repo_root: Path, roots: Sequence[Union[str, Path]]) -> list[str]:
    """The roots as repo-relative strings: a config table's root arrives as a path under the repo root (see ``config.resolve_kwargs``)."""
    names = (shown_path(root, repo_root) if isinstance(root, Path) else root for root in roots)
    return ["" if name == "." else name for name in names]


def _path_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


#: The comments of a file by line, ``(line, kind, message)`` of the reason why it cannot be read, or None for a file whose format carries none.
_Comments = Union["list[tuple[int, str]]", "tuple[int, str, str]", None]


def _python_comments(path: Path, key: str, comments: "dict[str, list[tuple[int, str]]]") -> "list[tuple[int, str]]":
    """The comments of one Python file, called *key* in *comments*, which holds those of the files already walked."""
    if key not in comments:
        parse_source(path)  # not a file, so not in the walk: this raises the reason
    return comments[key]


def _text_file_comments(files: "list[Path]", folders: "tuple[str, ...]", pattern: "re.Pattern[str]", root: Path) -> "dict[Path, _Comments]":
    """The comments that name a path in each of *files*, which are not Python; the other values as :data:`_Comments` has them."""

    def of_file(path: Path) -> "_Comments":
        try:
            text = read_text_if_not_binary(path)
        except SourceError as exc:
            return (exc.line if exc.line is not None else 1), exc.kind, exc.message
        markers = None if text is None else _markers(path, relative_posix(path, root), text, folders)  # a binary file (image, archive, profile) carries no comments
        return None if text is None or markers is None else [(line, comment) for line, comment in _text_comments(text, markers) if _paths_in(comment, pattern)]

    return dict(zip(files, facts_of_files(files, of_file, root)))


def _missing_paths(lines: "list[tuple[int, str]]", rel: str, repo_root: Path, pattern: "re.Pattern[str]", siblings: _Siblings, there: Listing) -> "Iterator[Finding]":
    for lineno, text in lines:
        for before, token in _paths_in(text, pattern):
            message = None if exists_exact_case(repo_root / token, repo_root, there=there) else siblings.fault(before, token, f"{rel}:{lineno}")
            if message is not None:
                yield Finding(rel, lineno, RULE, message, key=f"{RULE}::{rel}::{token}")


def _scan_check(
    repo_root: Path, files: Optional[Iterable[Path]], roots: Sequence[Union[str, Path]], use_git: Optional[bool], siblings: Optional[_Siblings] = None
) -> FileCheck:
    """The check whose ``finish`` returns ``(findings, scan of the files read)``; only the Python files are parsed, the others are read as text at the end."""
    folders = _relative_roots(repo_root, roots)
    siblings = siblings or _Siblings({}, "")
    pattern = _token_re(folders)
    paths = [one_path(p) for p in files] if files is not None else _candidates(repo_root, folders, use_git)
    comments: "dict[str, list[tuple[int, str]]]" = {}  # only the comments that name a path

    def visit(parsed: ParsedFile) -> None:
        comments[_path_key(parsed.path)] = [(line, text) for line, text in python_comment_lines(parsed.source, parsed.tree) if _paths_in(text, pattern)]

    def finish(parsed_scan: ScanResult) -> "tuple[list[Finding], ScanResult]":
        broken = {_path_key(p.path): p for p in parsed_scan.unparsed}
        scan = ScanResult(root=repo_root, min_files=0)
        findings: list[Finding] = []
        there = Listing()
        keys = {path: _path_key(path) if path.suffix == ".py" else "" for path in paths}  # "" for one that is not Python
        texts = _text_file_comments([path for path, key in keys.items() if not key], tuple(folders), pattern, repo_root)
        for path in paths:
            key = keys[path]
            rel = relative_posix(path, repo_root)
            problem = broken.get(key)
            if problem is not None:
                scan.unparsed.append(SourceProblem(path, rel, problem.line, problem.kind, problem.message))
                continue
            try:
                lines = _python_comments(path, key, comments) if key else texts[path]
            except SourceError as exc:
                lines = ((exc.line if exc.line is not None else 1), exc.kind, exc.message)
            if isinstance(lines, tuple):
                scan.unparsed.append(SourceProblem(path, rel, *lines))
                continue
            if lines is None:
                continue
            scan.files.append(
                ParsedFile(path, rel, _EMPTY_TREE, "")
            )  # the gate counts files read; keeping every tree and text alive until the verdict cost 1.4 GB on mlframe
            findings.extend(_missing_paths(lines, rel, repo_root, pattern, siblings, there))
        return sorted(findings, key=lambda f: (f.path, f.line, f.message)), scan

    return FileCheck(files_there(path for path in paths if path.suffix == ".py"), visit, finish, min_files=0)


def _named(siblings: Optional[Mapping[str, Union[str, Path]]], ref: str) -> _Siblings:
    return _Siblings({name: Path(path) for name, path in (siblings or {}).items()}, ref)


def _find_check(
    repo_root: Union[str, Path],
    files: Optional[Iterable[Path]] = None,
    roots: Sequence[Union[str, Path]] = DEFAULT_ROOTS,
    *,
    siblings: Optional[Mapping[str, Union[str, Path]]] = None,
    sibling_ref: str = "origin/master",
    use_git: Optional[bool] = None,
) -> FileCheck:
    root = Path(repo_root)

    def with_unparsed(result: "tuple[list[Finding], ScanResult]") -> "list[Finding]":
        findings, scan = result
        return sorted(findings + scan.unparsed_findings(), key=lambda f: (f.path, f.line, f.message))

    return _scan_check(root, files, roots, use_git, _named(siblings, sibling_ref)).then(with_unparsed)


def find_comment_repo_path_problems(
    repo_root: Union[str, Path],
    files: Optional[Iterable[Path]] = None,
    roots: Sequence[Union[str, Path]] = DEFAULT_ROOTS,
    *,
    siblings: Optional[Mapping[str, Union[str, Path]]] = None,
    sibling_ref: str = "origin/master",
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every comment path under *roots* that names nothing under *repo_root*, plus one ``unparsed-file`` finding per file
    that could not be read or parsed. *files* defaults to every commentable file git lists under *repo_root* (a pruned
    walk outside git)."""
    return run_check(_find_check(repo_root, files, roots, siblings=siblings, sibling_ref=sibling_ref, use_git=use_git))


def _assert_check(
    repo_root: Union[str, Path],
    *,
    files: Optional[Iterable[Path]] = None,
    roots: Sequence[Union[str, Path]] = DEFAULT_ROOTS,
    siblings: Optional[Mapping[str, Union[str, Path]]] = None,
    sibling_ref: str = "origin/master",
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> FileCheck:
    named = _named(siblings, sibling_ref)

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
            guidance="point the comment at the file's real path, or drop the reference if the file is gone",
        )
        if named.unread:
            add_note(
                f"{len(named.unread)} path(s) of a sibling repository were not looked up, its checkout or {sibling_ref} is not here: "
                + "; ".join(named.unread[:5])
            )

    return _scan_check(Path(repo_root), files, roots, use_git, named).then(report)


@checked_per_file(_assert_check)
def assert_comment_repo_paths(
    repo_root: Union[str, Path],
    *,
    files: Optional[Iterable[Path]] = None,
    roots: Sequence[Union[str, Path]] = DEFAULT_ROOTS,
    siblings: Optional[Mapping[str, Union[str, Path]]] = None,
    sibling_ref: str = "origin/master",
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a comment naming a missing tooling path (or, with *baseline_path*, on one the baseline does not accept),
    on fewer than *min_files* files read, and on a file that could not be read or parsed unless *allow_unparsed*."""
    run_check(
        _assert_check(
            repo_root,
            files=files,
            roots=roots,
            siblings=siblings,
            sibling_ref=sibling_ref,
            baseline_path=baseline_path,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            refresh=refresh,
            request=request,
            use_git=use_git,
        )
    )
