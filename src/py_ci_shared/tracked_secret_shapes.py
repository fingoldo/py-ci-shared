"""Tracked files holding a string of a secret shape the consumer configured, and never the matched text itself.

87 live Upwork bearer tokens (``oauth2v2_`` plus hex) sat committed in 30 tracked files (exploratory scripts, a browser test)
and went unnoticed: ``detect-secrets`` ships no plugin for that shape and its hooks covered three packages of a monorepo.
A secret scanner with a fixed shape list cannot know a vendor's token format, so the shapes are the CONSUMER's data:

    [tool.py_ci_shared.secret_shapes]
    upwork_bearer = "oauth2v2_[0-9a-f]{20,}"
    internal_key = { pattern = "int_key_[A-Za-z0-9]{32}", min_length = 40, note = "rotate in the vault, then purge" }

``name = regex`` or ``name = { pattern, min_length, note }``. The built-in set (:data:`BUILTIN_SHAPES`) is EMPTY on purpose: the
generic shapes (AWS, GitHub, Slack, private-key headers, JWT) are already ``detect-secrets`` plugins, and a built-in that
duplicates them only adds a second source of false positives. A shape is added here only when detect-secrets lacks it and it
is not vendor-specific.

What it reads: the INDEX blobs of ``git ls-files`` (what a commit would contain), not the work tree. A binary blob (a NUL in
the first 8000 bytes, git's own test) and a blob over ``max_bytes`` are skipped and COUNTED (:class:`ScanReport`); a blob that
cannot be read is an error unless ``allow_unparsed``. A line carrying ``allow_marker`` is exempt (a test fake must say so).
There is no baseline on purpose: a committed secret is a finding however old, and the fix is a rotation. This gate does not
rewrite history: a token already pushed stays in every clone and in the reflog until the credential is revoked.

Nothing the gate prints contains the matched text: a finding is ``path:line: [rule] <shape> shape matched (N chars)``. Config
errors (no shapes, an uncompilable regex, a regex that matches the empty string, an unknown key) raise ``ConfigError``: a gate
with nothing to look for must not pass.

Usage in a consumer's meta test::

    from py_ci_shared.tracked_secret_shapes import assert_no_tracked_secret_shapes

    def test_no_secret_shaped_string_is_tracked():
        assert_no_tracked_secret_shapes(REPO_ROOT, exclude_paths=["vendor/"], min_files=50)

and as a pre-commit hook (``language: system`` receives the staged file names; the shapes come from ``pyproject.toml``)::

    - id: tracked-secret-shapes
      name: tracked secret shapes
      entry: python -m py_ci_shared.tracked_secret_shapes --config pyproject.toml
      language: system
"""

from __future__ import annotations

import argparse
import fnmatch
import re
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from ._core.paths import display_root
from ._core.source import wide_text
from ._core.console import capped
from ._core.outcome import unevaluated_skip
from ._core import CorpusError, EmptyScanError, Finding
from ._core.config import ConfigError
import logging

from ._toml_compat import tomllib
from .committed_line_endings import _are_few, _blobs, _CleanBlobs, _each_blob, _git, _grep_blobs  # one reader of index blobs; a second copy would drift
from ._core.git import GitError, run_git
from ._core.documents import toml_of

logger = logging.getLogger(__name__)

__all__ = [
    "ALLOW_MARKER",
    "BUILTIN_SHAPES",
    "RULE",
    "ScanReport",
    "Shape",
    "assert_no_tracked_secret_shapes",
    "compile_shapes",
    "find_tracked_secret_shapes",
    "load_shapes",
    "main",
    "scan_tracked_secret_shapes",
]

RULE = "tracked-secret-shape"
ALLOW_MARKER = "pragma: allowlist secret"
CONFIG_TABLE = ("tool", "py_ci_shared", "secret_shapes")
DEFAULT_MAX_BYTES = 1_000_000
_BINARY_PROBE = 8000
_SPEC_KEYS = frozenset({"pattern", "min_length", "note"})

#: Deliberately empty, see the module docstring.
BUILTIN_SHAPES: dict[str, str] = {}

PathLike = Union[str, Path]


@dataclass(frozen=True)
class Shape:
    """One compiled secret shape."""

    name: str
    regex: "re.Pattern[str]"
    min_length: int = 0
    note: str = ""


@dataclass
class ScanReport:
    """Findings plus what was NOT read, so a green result says how much it covered."""

    findings: list[Finding] = field(default_factory=list)
    scanned: int = 0
    skipped_binary: int = 0
    skipped_large: int = 0
    skipped_excluded: int = 0
    unreadable: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"{self.scanned} file(s) scanned, {self.skipped_binary} binary, {self.skipped_large} over the size cap, "
            f"{self.skipped_excluded} excluded, {len(self.unreadable)} unreadable"
        )


def compile_shapes(shapes: Mapping[str, Any]) -> list[Shape]:
    """Validate and compile ``name -> regex | {pattern, min_length, note}``, merged over :data:`BUILTIN_SHAPES`."""
    merged: dict[str, Any] = {**BUILTIN_SHAPES, **dict(shapes)}
    if not merged:
        raise ConfigError("no secret shapes configured: add a [tool.py_ci_shared.secret_shapes] table (name = regex) or pass shapes=")
    out = []
    for name, spec in sorted(merged.items()):
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"secret shape name must be a non-empty string, got {name!r}")
        table = {"pattern": spec} if isinstance(spec, str) else spec
        if not isinstance(table, Mapping) or not isinstance(table.get("pattern"), str) or not table["pattern"]:
            raise ConfigError(f"secret shape {name!r}: expected a regex string or a table with a 'pattern' string")
        unknown = sorted(set(table) - _SPEC_KEYS)
        if unknown:
            raise ConfigError(f"secret shape {name!r}: unknown key(s) {unknown}; allowed: {sorted(_SPEC_KEYS)}")
        min_length = table.get("min_length", 0)
        if isinstance(min_length, bool) or not isinstance(min_length, int) or min_length < 0:
            raise ConfigError(f"secret shape {name!r}: min_length must be a non-negative integer")
        try:
            regex = re.compile(table["pattern"])
        except re.error as exc:
            raise ConfigError(f"secret shape {name!r}: the regex does not compile ({exc})") from exc
        if regex.match("") is not None:
            raise ConfigError(f"secret shape {name!r}: the regex matches the empty string, so it would flag every line")
        out.append(Shape(name, regex, min_length, str(table.get("note", ""))))
    return out


def load_shapes(config_path: PathLike) -> dict[str, Any]:
    """The ``[tool.py_ci_shared.secret_shapes]`` table of *config_path* (``ConfigError`` when the file or table is missing)."""
    path = Path(config_path)
    try:
        data = toml_of(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read the secret shape config {path}: {type(exc).__name__}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from exc
    node: Any = data
    for key in CONFIG_TABLE:
        node = node.get(key) if isinstance(node, dict) else None
    if not isinstance(node, dict) or not node:
        raise ConfigError(f"{path} has no [{'.'.join(CONFIG_TABLE)}] table with at least one shape")
    return node


def _no_shape_table(path: PathLike) -> bool:
    """True when *path* is missing or has no shape table; a file that exists but does not parse is not "no table"."""
    file = Path(path)
    if not file.is_file():
        return True
    try:
        node: Any = toml_of(file.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        logger.warning("%s is unreadable (%s): treated as having a shape table, so the gate runs", file, type(exc).__name__)
        return False
    for key in CONFIG_TABLE:
        node = node.get(key) if isinstance(node, dict) else None
    return not isinstance(node, dict) or not node


def _excluded(path: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, p) or path.startswith(p.rstrip("/") + "/") for p in patterns)


def _scan_text(path: str, text: str, shapes: Sequence[Shape], allow_marker: str) -> list[Finding]:
    out: list[Finding] = []
    for number, line in enumerate(text.split("\n"), 1):
        if allow_marker in line:
            continue
        for shape in shapes:
            for match in shape.regex.finditer(line):
                length = match.end() - match.start()
                if length < shape.min_length:
                    continue
                note = f"; {shape.note}" if shape.note else ""
                message = f"{shape.name} shape matched ({length} chars, column {match.start() + 1}); text withheld{note}"
                out.append(Finding(path, number, RULE, message, key=f"{RULE}::{shape.name}::{path}::{number}::{match.start()}"))
    return out


_ATOM_QUANTIFIER = re.compile(r"(?:[?*+]|\{(\d+)(?:,(\d*))?\})[?+]?")
_MIN_PREFILTER_LITERAL = 3


def _class_end(pattern: str, start: int) -> Optional[int]:
    """The index just past the ``[...]`` class that opens at *start*, or None when it never closes."""
    n = len(pattern)
    j = start + 1
    if j < n and pattern[j] == "^":
        j += 1
    if j < n and pattern[j] == "]":
        j += 1
    while j < n and pattern[j] != "]":
        j += 2 if pattern[j] == "\\" else 1
    return j + 1 if j < n else None


def _atom(pattern: str, i: int) -> Optional[tuple[int, Optional[str]]]:
    """``(index after the atom, its literal character or None)`` for the atom at *i*; None when the pattern is not a plain sequence there."""
    ch = pattern[i]
    if ch in "()|?*+{":
        return None  # a group or alternation, or a quantifier with no atom / a brace that is no quantifier
    if ch == "[":
        end = _class_end(pattern, i)
        return None if end is None else (end, None)
    if ch == "\\":
        if i + 1 >= len(pattern):
            return None
        nxt = pattern[i + 1]
        if nxt in "xuUN" or nxt.isdigit():
            return None  # \x41, \u0041, \101: the characters after the letter belong to the escape and are not text
        return i + 2, (nxt if (not nxt.isalnum() and nxt.isascii()) else None)
    if ch in "^$.":
        return i + 1, None
    return i + 1, (ch if ch.isascii() else None)


def _minimum_repeats(quantifier: "re.Match[str]") -> int:
    """How many times the quantified atom must occur at least."""
    if quantifier.group(1) is not None:
        return int(quantifier.group(1))
    return 1 if quantifier.group(0)[0] == "+" else 0


def required_literal(pattern: str) -> Optional[str]:
    """The longest ASCII text every match of *pattern* must contain, or None when it is not a plain sequence (a group, an alternation, an inline flag).

    Walks atoms (a literal character, an escaped punctuation mark, a class, ``.``, an escape such as ``\\d``), each with an
    optional quantifier; an atom that may repeat zero times ends a run and is not part of it, a literal that may repeat joins
    the run once and ends it. ``git grep -F`` for this text finds a superset of the blobs the regex can match in."""
    best = run = ""
    i = 0
    n = len(pattern)
    while i < n:
        atom = _atom(pattern, i)
        if atom is None:
            return None
        i, literal = atom
        quantifier = _ATOM_QUANTIFIER.match(pattern, i)
        if quantifier is None and i < n and pattern[i] == "{":
            return None
        minimum = 1
        if quantifier is not None:
            i = quantifier.end()
            minimum = _minimum_repeats(quantifier)
        if literal is not None and minimum >= 1:
            run += literal
            if quantifier is None:
                continue
        best, run = max(best, run, key=len), ""
    best = max(best, run, key=len)
    return best if len(best) >= _MIN_PREFILTER_LITERAL else None


def _prefilter_literals(shapes: Sequence[Shape]) -> Optional[list[str]]:
    """One required literal per shape, or None when any shape has none (then every blob must be read)."""
    found = [required_literal(shape.regex.pattern) for shape in shapes]
    return None if any(f is None for f in found) else [f for f in found if f is not None]


def _blob_sizes(root: Path, shas: Sequence[str]) -> Optional[dict[str, int]]:
    """Blob id -> size for every blob that exists (``git cat-file --batch-check``: the header only, no content)."""
    proc = run_git(root, "cat-file", "--batch-check", stdin=("\n".join(shas) + "\n").encode("ascii") if shas else b"")
    if proc.returncode != 0:
        return None
    out: dict[str, int] = {}
    for line in proc.stdout.decode("ascii", "replace").split("\n"):
        fields = line.split()
        if len(fields) == 3 and fields[1] != "missing":
            out[fields[0]] = int(fields[2])
    return out


def _git_prefilter(root: Path, blobs: Mapping[str, str], literals: Sequence[str]) -> Optional[tuple[dict[str, int], set[str], set[str]]]:
    """``(blob sizes, paths holding a NUL, paths holding a required literal)`` from git, or None when git cannot say (or a path is conflicted)."""
    try:
        if _git(root, "ls-files", "-u", "-z"):
            return None  # a conflicted path has several blobs: let the reading route pick one
        sizes = _blob_sizes(root, sorted(set(blobs.values())))
        nul_paths = _grep_blobs(root, "-P", "-e", r"\x00")
        hit_paths = _grep_blobs(root, "-F", *[arg for literal in literals for arg in ("-e", literal)])
    except (GitError, CorpusError) as exc:
        logger.debug("git prefilter unavailable, reading every blob: %s", exc)
        return None
    if sizes is None or nul_paths is None or hit_paths is None:
        return None
    return sizes, nul_paths, hit_paths


_BINARY, _LARGE, _CLEAN, _TO_READ = "bin:", "large:", "clean:", ""  # what is known of a blob; the first three are remembered in front of its id


def _kinds_by_reading(root: Path, blobs: Mapping[str, str], literals: Sequence[str], max_bytes: int) -> dict[str, str]:
    """Path -> kind of each of *blobs*, from their content."""
    texts = [literal.encode("ascii") for literal in literals]
    out: dict[str, str] = {}
    for path, data in _each_blob(root, blobs):
        if data is None:
            out[path] = _TO_READ
        elif _is_binary(data):
            out[path] = _BINARY
        elif len(data) > max_bytes:
            out[path] = _LARGE
        else:  # the literals are not spelled in one-byte characters in UTF-16 text
            out[path] = _TO_READ if b"\0" in data[:_BINARY_PROBE] or any(text in data for text in texts) else _CLEAN
    return out


def _kinds_by_git(root: Path, blobs: Mapping[str, str], literals: Sequence[str], max_bytes: int) -> Optional[dict[str, str]]:
    """Path -> kind of each of *blobs* from ``git grep``, None when git cannot say. The NUL test reads only the blobs git finds a NUL in (a few dozen of 37,000)."""
    facts = _git_prefilter(root, blobs, literals)
    if facts is None:
        return None
    sizes, nul_paths, hit_paths = facts
    early_nul: dict[str, bool] = {}  # path of a blob with a NUL in its first bytes -> whether that makes it binary
    for path, data in _each_blob(root, {p: blobs[p] for p in nul_paths if p in blobs and blobs[p] in sizes}):
        if data is not None and b"\0" in data[:_BINARY_PROBE]:
            early_nul[path] = _is_binary(data)
    out: dict[str, str] = {}
    for path, sha in blobs.items():
        if sha not in sizes:
            out[path] = _TO_READ
        elif early_nul.get(path):
            out[path] = _BINARY
        elif sizes[sha] > max_bytes:
            out[path] = _LARGE
        else:  # ``git grep`` finds no literal in UTF-16 text
            out[path] = _TO_READ if path in hit_paths or path in early_nul else _CLEAN
    return out


def _prefiltered_blobs(root: Path, blobs: Mapping[str, str], shapes: Sequence[Shape], max_bytes: int) -> Optional[tuple[dict[str, str], int, int, int]]:
    """``(path -> id of the blobs to read: those that can hold a match and those git does not have, skipped_binary, skipped_large, scanned without being read)``; None when git cannot prefilter.

    A blob that holds none of the shapes' required literals has no finding, so it is only COUNTED the way the reading route
    counts it: a blob with a NUL in its first 8000 bytes is binary, one over *max_bytes* is large. What an earlier run learned of a blob still holds, so
    only new blobs are looked at. A blob with a literal in it is never remembered: it is read and judged by the shapes every time."""
    literals = _prefilter_literals(shapes)
    if literals is None:
        return None
    memory = _CleanBlobs(root, f"\0secret shapes\0{max_bytes}\0" + "\0".join(sorted(set(literals))))
    of_id = {entry[len(kind) :]: kind for entry in memory.known for kind in (_BINARY, _LARGE, _CLEAN) if entry.startswith(kind)}
    new = {path: sha for path, sha in blobs.items() if sha not in of_id}
    kinds = _kinds_by_reading(root, new, literals, max_bytes) if _are_few(new) else _kinds_by_git(root, new, literals, max_bytes)
    if kinds is None:
        return None
    of_id.update((new[path], kind) for path, kind in kinds.items())
    memory.keep({of_id[sha] + sha for sha in blobs.values() if of_id[sha] != _TO_READ})
    count = Counter(of_id[sha] for sha in blobs.values())
    return {path: sha for path, sha in blobs.items() if of_id[sha] == _TO_READ}, count[_BINARY], count[_LARGE], count[_CLEAN]


def _is_binary(data: bytes) -> bool:
    """A NUL in the first bytes, unless the bytes are UTF-16 or UTF-32 text with a byte-order mark."""
    return b"\0" in data[:_BINARY_PROBE] and wide_text(data) is None


def _check_blob(path: str, data: Optional[bytes], shapes: Sequence[Shape], report: ScanReport, allow_marker: str, max_bytes: int) -> None:
    if data is None:
        report.unreadable.append(path)
    elif _is_binary(data):
        report.skipped_binary += 1
    elif len(data) > max_bytes:
        report.skipped_large += 1
    else:
        report.scanned += 1
        text = wide_text(data) if b"\0" in data[:_BINARY_PROBE] else None
        report.findings.extend(_scan_text(path, data.decode("utf-8-sig", "replace") if text is None else text, shapes, allow_marker))


def _scan_index(root: Path, patterns: Sequence[str], compiled: Sequence[Shape], report: ScanReport, allow_marker: str, max_bytes: int) -> None:
    """Judge the index blobs of the repository at *root* (git prefilter when the shapes allow it, else every blob read)."""
    everything = _blobs(root)
    blobs = {p: s for p, s in everything.items() if not _excluded(p, patterns)}
    report.skipped_excluded = len(everything) - len(blobs)
    pre = _prefiltered_blobs(root, blobs, compiled, max_bytes)
    if pre is not None:
        blobs, report.skipped_binary, report.skipped_large, report.scanned = pre
    for path, data in _each_blob(root, blobs):
        _check_blob(path, data, compiled, report, allow_marker, max_bytes)


def _scan_files(
    root: Path, files: Sequence[PathLike], patterns: Sequence[str], compiled: Sequence[Shape], report: ScanReport, allow_marker: str, max_bytes: int
) -> None:
    """Judge the named work-tree files (the pre-commit route)."""
    for item in sorted({Path(f) for f in files}):
        rel = item.as_posix()
        file = item if item.is_absolute() else root / item
        if _excluded(rel, patterns) or file.is_symlink():  # the index route reads no symlink either: git stores the name it points to, not that file
            report.skipped_excluded += 1
            continue
        try:
            data: Optional[bytes] = file.read_bytes()
        except OSError:
            data = None
        _check_blob(rel, data, compiled, report, allow_marker, max_bytes)


def _enforce(report: ScanReport, root: Path, min_files: int, allow_unparsed: bool) -> None:
    """Raise for unreadable files (unless *allow_unparsed*) and for a scan below the *min_files* floor."""
    if report.unreadable and not allow_unparsed:
        listed = ", ".join(capped(sorted(report.unreadable), 20))
        raise CorpusError(
            f"{len(report.unreadable)} tracked file(s) could not be read, so they were not checked: {listed}. "
            "Fix or remove them, or pass allow_unparsed to skip them on purpose."
        )
    if report.scanned < min_files:
        raise EmptyScanError(f"only {report.scanned} file(s) scanned under {display_root(root)} ({report.summary()}); expected at least {min_files}")


def scan_tracked_secret_shapes(
    repo_root: PathLike,
    *,
    shapes: Optional[Mapping[str, Any]] = None,
    config_path: Optional[PathLike] = None,
    exclude_paths: Iterable[str] = (),
    allow_marker: str = ALLOW_MARKER,
    max_bytes: int = DEFAULT_MAX_BYTES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    files: Optional[Sequence[PathLike]] = None,
) -> ScanReport:
    """Scan the index blobs of the git repo at *repo_root* (or, with *files*, those work-tree files) for the shapes.

    *shapes* wins over the config table; without it the table of *config_path* (default ``<repo_root>/pyproject.toml``) is read.
    Raises ``ConfigError`` for bad or missing shapes, ``CorpusError`` outside git or for an unreadable blob (unless
    *allow_unparsed*), ``EmptyScanError`` when fewer than *min_files* files were scanned."""
    root = Path(repo_root)
    if not root.is_dir():
        raise CorpusError(f"repository root does not exist: {root}")
    if not allow_marker:
        raise ConfigError("allow_marker must be a non-empty string, or every line would be exempt")
    compiled = compile_shapes(shapes if shapes is not None else load_shapes(config_path or root / "pyproject.toml"))
    patterns = [p.replace("\\", "/") for p in exclude_paths]
    report = ScanReport()
    if files is None:
        _scan_index(root, patterns, compiled, report, allow_marker, max_bytes)
    else:
        _scan_files(root, files, patterns, compiled, report, allow_marker, max_bytes)
    _enforce(report, root, min_files, allow_unparsed)
    report.findings.sort(key=lambda f: (f.path, f.line, f.key))
    return report


def find_tracked_secret_shapes(repo_root: PathLike, shapes: Mapping[str, Any], **kwargs: Any) -> list[Finding]:
    """The findings of :func:`scan_tracked_secret_shapes` for explicit *shapes* (a repo checkout alone cannot supply them)."""
    return scan_tracked_secret_shapes(repo_root, shapes=shapes, **kwargs).findings


def assert_no_tracked_secret_shapes(
    repo_root: PathLike,
    *,
    shapes: Optional[Mapping[str, Any]] = None,
    config_path: Optional[PathLike] = None,
    exclude_paths: Iterable[str] = (),
    allow_marker: str = ALLOW_MARKER,
    max_bytes: int = DEFAULT_MAX_BYTES,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on any tracked secret-shaped string. No baseline exists: rotate the credential, then remove or mark the line.

    Skips with a reason when no shapes are configured (no pyproject.toml, or none with the shape table): the repo has no
    subject for this gate. A malformed config or an unreadable file still fails.
    """

    if shapes is None and _no_shape_table(config_path or Path(repo_root) / "pyproject.toml"):
        unevaluated_skip(f"no [{'.'.join(CONFIG_TABLE)}] table in {config_path or Path(repo_root) / 'pyproject.toml'}: no secret shapes configured")
    report = scan_tracked_secret_shapes(
        repo_root,
        shapes=shapes,
        config_path=config_path,
        exclude_paths=exclude_paths,
        allow_marker=allow_marker,
        max_bytes=max_bytes,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
    )
    if report.findings:
        guidance = f"revoke the credential first (history is not rewritten), then delete the line or mark a test fake with '{allow_marker}'"
        raise AssertionError(
            f"{len(report.findings)} tracked secret-shaped string(s) ({report.summary()}); {guidance}:\n  " + "\n  ".join(f.render() for f in report.findings)
        )


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Pre-commit entry. Exit 0 clean, 1 findings, 2 a config or read error. Prints ``path:line: [rule] message``, never the text."""
    parser = argparse.ArgumentParser(prog="tracked_secret_shapes", description="Tracked files holding a configured secret shape.")
    parser.add_argument("files", nargs="*", help="files to check (pre-commit passes the staged ones); none means the whole index")
    parser.add_argument("--config", default="pyproject.toml")
    parser.add_argument("--root", default=".")
    parser.add_argument("--exclude", action="append", default=[], help="glob or directory prefix to skip (repeatable)")
    parser.add_argument("--allow-marker", default=ALLOW_MARKER)
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    parser.add_argument("--min-files", type=int, default=None, help="default 1 for the whole index, 0 when files are given")
    parser.add_argument("--allow-unparsed", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root)
    config = Path(args.config)
    try:
        report = scan_tracked_secret_shapes(
            root,
            config_path=config if config.is_absolute() else root / config,
            exclude_paths=args.exclude,
            allow_marker=args.allow_marker,
            max_bytes=args.max_bytes,
            min_files=args.min_files if args.min_files is not None else (0 if args.files else 1),
            allow_unparsed=args.allow_unparsed,
            files=args.files or None,
        )
    except (ConfigError, CorpusError, EmptyScanError) as exc:
        print(f"tracked_secret_shapes: {type(exc).__name__}: {exc}", file=sys.stderr)  # noqa: T201
        return 2
    for finding in report.findings:
        print(finding.render())  # noqa: T201
    print(f"tracked_secret_shapes: {len(report.findings)} finding(s); {report.summary()}", file=sys.stderr)  # noqa: T201
    return 1 if report.findings else 0


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    sys.exit(main())
