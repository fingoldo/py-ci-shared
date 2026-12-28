"""Scan a Python corpus once: parsed files, unparsed files as findings, and a floor on what PARSED.

Before this module a gate's floor (``min_files``) counted the files it was GIVEN, so a corpus where every file
failed to parse still met the floor and passed with zero checks run (audit 2026-09-24 systemic item 2). Here the
floor counts parsed files, and every unreadable/unparsable file is kept in ``ScanResult.unparsed`` for the gate
to report.
"""

from __future__ import annotations

import ast
import contextlib
import contextvars
import gc
import hashlib
import logging
import os
from array import array
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar, Union

from .corpus import DEFAULT_EXCLUDE, is_listed, iter_files, listings_shared, one_path, relative_posix
from .errors import CorpusError, EmptyScanError, SourceError, UnparsedFilesError
from .findings import UNPARSED_RULE, Finding
from .lockstep import in_step, paced, shared_path
from .memory import TREE_BYTES_PER_SOURCE_BYTE, parse_cache_budget_bytes
from .source import parse_source, read_named_text, resolve_cached, text_lines

logger = logging.getLogger(__name__)

PathLike = Union[str, "os.PathLike[str]"]


@dataclass(frozen=True)
class ParsedFile:
    path: Path
    rel: str
    tree: ast.Module
    source: str

    def __iter__(self) -> Iterator[object]:  # allows ``for path, tree, source in result``-style unpacking
        return iter((self.path, self.tree, self.source))

    @property
    def lines(self) -> list[str]:
        """The lines of the source as the tree numbers them (``lines[node.lineno - 1]``); ``source.splitlines()`` counts some files differently."""
        return text_lines(self.source)


class _LastRead:
    """The file of one scan whose tree was asked for last: its path, text and tree."""

    __slots__ = ("file",)

    def __init__(self) -> None:
        self.file: "Optional[tuple[Path, str, ast.Module]]" = None


class LazyParsedFile(ParsedFile):
    """A :class:`ParsedFile` that does not hold its tree and text: they are read back through the parse cache on access.

    A corpus whose trees do not fit the parse cache budget would otherwise be held whole by the scan result, every tree of it alive until the gate ends (mlframe: 5 million nodes, 3 GB).
    The files of a scan hold ONE tree between them, the one asked for last: a gate that works its way through the files sees the same nodes at every access,
    however much it parses beside them. Coming back to an earlier file costs a cache hit, or a parse when the cache has dropped the entry: the cost of a small
    budget is time, never a wrong answer. A gate that comes back with what it learned from the first tree (``id(node)``) has to hold that tree.
    """

    _last_read: _LastRead

    def __init__(self, path: Path, rel: str, last_read: _LastRead) -> None:
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "rel", rel)
        object.__setattr__(self, "_last_read", last_read)

    def __eq__(self, other: object) -> bool:
        """A file of a scan is equal to itself; comparing all fields, as the parent does, would parse both files."""
        return self is other

    def __hash__(self) -> int:
        return hash((self.path, self.rel))

    def _read(self) -> "tuple[Path, str, ast.Module]":
        read = self._last_read.file
        if read is None or read[0] is not self.path:
            read = self._last_read.file = (self.path, *parse_source(self.path))
        return read

    @property  # type: ignore[override]
    def tree(self) -> ast.Module:  # type: ignore[override]
        """The module's tree, from the parse cache."""
        return self._read()[2]

    @property  # type: ignore[override]
    def source(self) -> str:  # type: ignore[override]
        """The module's text, from the parse cache."""
        return self._read()[1]


@dataclass(frozen=True)
class SourceProblem:
    """A file that could not be read or parsed. ``kind`` is ``"unreadable"`` or ``"unparsable"``."""

    path: Path
    rel: str
    line: int
    kind: str
    message: str

    def to_finding(self, rule: str = UNPARSED_RULE) -> Finding:
        return Finding(self.rel, self.line, rule, f"{self.kind}: {self.message}")

    def render(self) -> str:
        return f"{self.rel}:{self.line}: {self.kind}: {self.message}"


@dataclass
class ScanResult:
    root: Optional[Path]
    files: list[ParsedFile] = field(default_factory=list)
    unparsed: list[SourceProblem] = field(default_factory=list)
    min_files: int = 1

    def __iter__(self) -> Iterator[ParsedFile]:
        return paced(self.files)

    @property
    def parsed_count(self) -> int:
        return len(self.files)

    def text_of(self, path: Path, rel: str) -> Optional[str]:
        """The text of a file that was chosen by its name; ``None`` when it could not be read, which :attr:`unparsed` then holds."""
        try:
            return read_named_text(path)
        except SourceError as exc:
            self.unparsed.append(_problem(exc, rel))
            return None

    def unparsed_findings(self, rule: str = UNPARSED_RULE) -> list[Finding]:
        return [p.to_finding(rule) for p in self.unparsed]

    def check_floor(self) -> None:
        """Raise :class:`EmptyScanError` when fewer than ``min_files`` files PARSED."""
        if self.parsed_count < self.min_files:
            where = f" under {self.root}" if self.root is not None else ""
            extra = f" ({len(self.unparsed)} more could not be parsed)" if self.unparsed else ""
            raise EmptyScanError(
                f"only {self.parsed_count} file(s) parsed{where}{extra}; expected at least {self.min_files}. "
                "The gate is not reaching the code (wrong root, over-broad exclude, or unparsable files; the gate's root=/files= and min_files= keys in [tool.py_ci_shared.gates.<name>] control this)."
            )

    def check_unparsed(self) -> None:
        """Raise :class:`UnparsedFilesError` listing every file the gate could not check."""
        if self.unparsed:
            raise UnparsedFilesError(
                f"{len(self.unparsed)} file(s) could not be read or parsed, so no gate can vouch for them. "
                "Fix the file (or the interpreter version running the gate), or set allow_unparsed = true for this gate to skip it on purpose:\n  "
                + "\n  ".join(p.render() for p in self.unparsed)
            )

    def assert_ok(self, *, allow_unparsed: bool = False) -> None:
        """The floor, then (unless *allow_unparsed*) the unparsed list."""
        self.check_floor()
        if not allow_unparsed:
            self.check_unparsed()


def _problem(exc: SourceError, rel: str) -> SourceProblem:
    return SourceProblem(exc.path, rel, (exc.line if exc.line is not None else 1), exc.kind, exc.message)


_LAST_FILES_READ: "contextvars.ContextVar[Optional[int]]" = contextvars.ContextVar("py_ci_shared_files_read", default=None)


def record_files_read(count: int) -> None:
    """Remember how many files the most recent scan read, for the PASS note of the gate that ran it (49-T5)."""
    _LAST_FILES_READ.set(count)


def take_files_read() -> Optional[int]:
    """The file count of the scan that just ran, cleared so the next gate does not inherit it (49-T5)."""
    count = _LAST_FILES_READ.get()
    _LAST_FILES_READ.set(None)
    return count


@contextlib.contextmanager
def _collection_paused() -> Iterator[None]:
    """Run the bulk parse with the cyclic garbage collector off, restoring it only if it was on.

    An AST is a large acyclic object graph, and every few hundred allocations the collector walks all the trees parsed so far: parsing
    mlframe's 3607 source files takes 12.8 s with it on and 6.9 s with it off (the ``ast.parse`` calls alone, measured). The trees are
    kept anyway, so nothing the pause skips would have been freed."""
    was_enabled = gc.isenabled() and not in_step()  # in step the gates switch inside the pause, which would then last the whole pass
    if was_enabled:
        gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


_Pairs = list[tuple[Path, Optional[Path]]]


class Listing:
    """What :func:`corpus_pairs` lists, kept as numbers into one table of paths that every corpus of a pass shares.

    A pass over a repository of 12,000 files has about ninety different corpora. As lists of ``(path, base)`` pairs with their own ``Path`` objects they took 4 to 10 MB each."""

    __slots__ = ("base", "numbers", "other_bases", "table")

    def __init__(self, pairs: "_Pairs", table: "list[Path]", number_of: "dict[str, int]") -> None:
        self.table = table
        self.base: Optional[Path] = pairs[0][1] if pairs else None
        self.numbers = array("I")
        self.other_bases: "dict[int, Optional[Path]]" = {}  # only the files whose base is not ``base``
        for path, base in pairs:
            number = number_of.setdefault(os.fspath(path), len(table))
            if number == len(table):
                table.append(one_path(path))
            self.numbers.append(number)
            if base is not self.base:
                self.other_bases[number] = base

    def base_of(self, number: int) -> Optional[Path]:
        """The folder that the name of file *number* is relative to."""
        return self.other_bases.get(number, self.base)

    def __len__(self) -> int:
        return len(self.numbers)

    def __iter__(self) -> "Iterator[tuple[Path, Optional[Path]]]":
        return ((self.table[number], self.base_of(number)) for number in self.numbers)


class _SharedCorpora:
    """The file lists built while a pass prepares its checks: one list per distinct corpus, however many checks read it."""

    def __init__(self) -> None:
        self.listed: "dict[bytes, tuple[Listing, Optional[Path]]]" = {}
        self.table: "list[Path]" = []
        self.number_of: "dict[str, int]" = {}


_shared_corpora: "contextvars.ContextVar[Optional[_SharedCorpora]]" = contextvars.ContextVar("py_ci_shared_corpora", default=None)


@contextlib.contextmanager
def corpora_shared() -> Iterator[None]:
    """Within the block :func:`corpus_pairs` returns the SAME list for the same corpus: the callers read it and must not change it."""
    token = _shared_corpora.set(_shared_corpora.get() or _SharedCorpora())
    try:
        with listings_shared():
            yield
    finally:
        _shared_corpora.reset(token)


def corpus_pairs(
    files_or_root: Union[PathLike, Iterable[PathLike]],
    *,
    rel_root: Optional[Path],
    patterns: Sequence[str],
    exclude: Iterable[str],
    include_untracked: bool,
    use_git: Optional[bool],
    include_stubs: bool,
) -> "tuple[Union[_Pairs, Listing], Optional[Path]]":
    """The files :func:`scan_python` reads, each with the root its relative name is taken from, and the root of the whole corpus."""
    options: "dict[str, Any]" = {
        "rel_root": rel_root,
        "patterns": tuple(patterns),
        "exclude": frozenset(exclude),
        "include_untracked": include_untracked,
        "use_git": use_git,
        "include_stubs": include_stubs,
    }
    shared = _shared_corpora.get()
    if shared is None:
        return _list_corpus(files_or_root, **options)
    single = isinstance(files_or_root, (str, os.PathLike))
    entries: Any = files_or_root if single else list(files_or_root)  # type: ignore[arg-type]
    # A digest: the names of a corpus that was handed over as a list of files would stay in memory as its key.
    names = [os.fspath(entries)] if single else [os.fspath(e) for e in entries]
    described = repr((single, names, {**options, "exclude": sorted(options["exclude"])}))
    key = hashlib.blake2b(described.encode("utf-8", "surrogatepass"), digest_size=16).digest()
    known = shared.listed.get(key)
    if known is None:
        pairs, base = _list_corpus(entries, **options)
        known = shared.listed[key] = (Listing(pairs, shared.table, shared.number_of), base)
    return known


def _list_corpus(
    files_or_root: Union[PathLike, Iterable[PathLike]],
    *,
    rel_root: Optional[Path],
    patterns: Sequence[str],
    exclude: Iterable[str],
    include_untracked: bool,
    use_git: Optional[bool],
    include_stubs: bool,
) -> "tuple[_Pairs, Optional[Path]]":
    """:func:`corpus_pairs` computed anew."""
    pairs: "list[tuple[Path, Optional[Path]]]" = []
    if isinstance(files_or_root, (str, os.PathLike)):
        base = Path(files_or_root)
        if rel_root is None:
            rel_root = base
        pairs = [
            (p, rel_root)
            for p in iter_files(base, patterns, exclude=exclude, include_untracked=include_untracked, use_git=use_git, include_stubs=include_stubs)
        ]
    else:
        # Deduped on the RESOLVED path: one file reached as "pkg" and as "/abs/pkg/m.py" is scanned once, under the
        # first spelling (audit 2026-10-03 K-8: twice before, so every finding counted double in a baseline).
        seen: set[str] = set()
        for entry in (e if isinstance(e, Path) else Path(e) for e in files_or_root):
            new_pairs: list[tuple[Path, Optional[Path]]]
            if is_listed(entry):  # a list of a few thousand files that a gate was handed: each one cost two stats per gate
                new_pairs = [(entry, rel_root)]
            elif entry.is_dir():
                entry_root = rel_root if rel_root is not None else entry
                found = iter_files(entry, patterns, exclude=exclude, include_untracked=include_untracked, use_git=use_git, include_stubs=include_stubs)
                new_pairs = [(p, entry_root) for p in found]
            elif entry.exists():
                new_pairs = [(entry, rel_root)]
            else:
                raise CorpusError(f"corpus entry does not exist: {entry}")
            for found_path, found_base in new_pairs:
                identity = os.path.normcase(os.fspath(_identity(found_path)))
                if identity not in seen:
                    seen.add(identity)
                    pairs.append((found_path, found_base))
        # The order of ``Path`` itself, whose comparison leaves a list of the lower-cased parts in every path: 1 KB for each file.
        pairs.sort(key=lambda pr: os.path.normcase(os.fspath(pr[0])).split(os.sep))
    return pairs, rel_root


def scan_python(
    files_or_root: Union[PathLike, Iterable[PathLike]],
    *,
    min_files: int = 1,
    root: Optional[PathLike] = None,
    patterns: Sequence[str] = ("*.py",),
    exclude: Iterable[str] = DEFAULT_EXCLUDE,
    include_untracked: bool = True,
    use_git: Optional[bool] = None,
    include_stubs: bool = False,
) -> ScanResult:
    """Parse every Python file in a corpus. ``include_stubs=True`` also takes ``.pyi``/``.pyw`` and any-case ``.py`` (see :func:`iter_files`).

    *files_or_root* is a directory (enumerated with :func:`iter_files`), or an iterable whose entries are files or
    directories; each directory entry is enumerated with :func:`iter_files` under the same *patterns* and *exclude*.
    A missing entry raises :class:`CorpusError`. *root* is what ``rel`` paths are relative to: defaults to the
    directory (for a directory entry of an iterable, to that entry, so a list of directories reports the same paths
    as one call per directory); an explicit file with no *root* gets its absolute POSIX path. This function does
    NOT raise on the floor; call ``result.check_floor()``/``assert_ok()`` (a gate usually wants to report its
    findings and the floor together).
    """
    rel_root: Optional[Path] = Path(root) if root is not None else None
    pairs, rel_root = corpus_pairs(
        files_or_root, rel_root=rel_root, patterns=patterns, exclude=exclude, include_untracked=include_untracked, use_git=use_git, include_stubs=include_stubs
    )
    result = ScanResult(root=rel_root, min_files=min_files)
    pairs = [(shared_path(path), base) for path, base in pairs]
    # In step every gate is part way through its corpus at once, so trees held by the results would add up to the whole corpus however small each one is.
    lazy = in_step() or _corpus_exceeds_parse_budget(path for path, _ in pairs)
    last_read = _LastRead()
    with _collection_paused():
        for path, rel_base in paced(pairs, lambda pair: pair[0]):
            item = _parse_one(path, relative_posix(path, rel_base))
            if isinstance(item, ParsedFile):
                result.files.append(LazyParsedFile(item.path, item.rel, last_read) if lazy else item)
            else:
                result.unparsed.append(item)
    record_files_read(result.parsed_count + len(result.unparsed))
    return result


def _size_or_zero(path: Path) -> int:
    """Size of ``path`` in bytes; 0 for a file that cannot be statted (the parse reports it)."""
    try:
        return path.stat().st_size
    except OSError:  # best-effort: an unreadable file is reported by the parse itself; here it only sizes the corpus
        return 0


def _corpus_exceeds_parse_budget(paths: Iterable[Path]) -> bool:
    """Whether the trees of ``paths`` would not fit the parse cache budget (``PY_CI_SHARED_PARSE_CACHE_MB``, else ``memory.DEFAULT_PARSE_CACHE_BYTES``), judged by source size."""
    budget = parse_cache_budget_bytes()
    if budget is None:
        return False
    total = sum(_size_or_zero(path) for path in paths)
    return total * TREE_BYTES_PER_SOURCE_BYTE > budget


def _identity(path: Path) -> Path:
    try:
        return resolve_cached(path)
    except (OSError, RuntimeError) as exc:  # a symlink loop: keep the spelling
        logger.debug("could not resolve path, using absolute path: %s", type(exc).__name__)
        return path.absolute()


def _parse_one(path: Path, rel: str) -> Union[ParsedFile, SourceProblem]:
    try:
        source, tree = parse_source(path)
    except SourceError as exc:
        logger.debug("could not parse source, reported as a problem: %s", type(exc).__name__)
        return _problem(exc, rel)
    return ParsedFile(path, rel, tree, source)


def files_under_roots_excluding(roots: Iterable[Path | str], exclude: Iterable[str]) -> list[Path]:
    """Every ``*.py`` under *roots* outside :data:`DEFAULT_EXCLUDE`, dropping paths whose root-relative path contains any *exclude* fragment."""
    excluded = tuple(exclude)
    files: list[Path] = []
    for root in roots:
        base = Path(root)
        # relative to the root: an absolute path would drop every file of a checkout that lives under a directory such as ``my_tests_dir``
        files.extend(
            p for p in iter_files(base, ("*.py",), exclude=DEFAULT_EXCLUDE) if not any(fragment in p.relative_to(base).as_posix() for fragment in excluded)
        )
    return files


def unparsed_listing(unparsed, newline: str = "\n  ", consequence: str = "so they were not checked") -> str:
    """The one message for files a gate could not check (49-T11): the count, each file on its own line, and how to clear it.

    *newline* is the whole prefix put before each line, so a caller that joins into a longer message can set its indent;
    *consequence* says what the gate does not know without the file (``so their imports are unknown``).
    Each entry is an object with ``render()`` (a scan's ``Unparsed``) or already a line of text.
    """
    lines = [p.render() if hasattr(p, "render") else str(p) for p in unparsed]
    return (
        f"{len(lines)} file(s) could not be parsed, {consequence}:"
        + "".join(f"{newline}{line}" for line in lines)
        + f"{newline}Fix the syntax error in each file; a gate cannot judge code it cannot read."
    )


_F = TypeVar("_F")


def by_line(finding: Any) -> "tuple[str, int]":
    return (finding.path, finding.line)


def by_rule(finding: Any) -> "tuple[str, int, str]":
    return (finding.path, finding.line, finding.rule)


def by_message(finding: Any) -> "tuple[str, int, str, str]":
    return (finding.path, finding.line, finding.rule, finding.message)


def findings_under(
    target: Any,
    of_file: "Callable[[ParsedFile], Iterable[_F]]",
    *,
    order: "Callable[[Any], Any]",
    min_files: int,
    allow_unparsed: bool,
    use_git: Optional[bool],
    exclude: "Iterable[str]" = (),
    unique: bool = False,
) -> "list[_F]":
    """What *of_file* reports for every Python file under *target*, sorted by *order*.

    *exclude* holds path fragments (matched against the POSIX relative path) of files to skip. A file that cannot be read or parsed raises, unless
    *allow_unparsed*, and so does a scan of fewer than *min_files* files: a gate that cannot read the code must not pass it."""
    skipped = tuple(exclude)
    scan = scan_python(target, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    out = [finding for parsed in scan if not any(fragment in parsed.rel for fragment in skipped) for finding in of_file(parsed)]
    return sorted(set(out) if unique else out, key=order)
