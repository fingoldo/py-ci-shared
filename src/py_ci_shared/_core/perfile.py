"""Gates written as "check one file" plus "sum up": every file is parsed once for all of them.

A gate builds a :class:`FileCheck`: which files it reads, ``visit`` for one parsed file and ``finish`` for the verdict. :func:`run_checks` lists the corpus of every check,
walks the union of those files once, hands each parsed file to the checks that list it and lets go of its tree before the next one. A check therefore keeps what it
learned from a file (names, lines, counts) and never the file's tree; what needs two files at once is collected in ``visit`` and compared in ``finish``.

::

    def _no_eval_check(root: Path) -> FileCheck:
        found: list[str] = []

        def visit(parsed: ParsedFile) -> None:
            found.extend(f"{parsed.rel}:{node.lineno}" for node in nodes_of(parsed.tree, ast.Name) if node.id == "eval")

        def finish(scan: ScanResult) -> None:
            scan.assert_ok()
            assert not found, found

        return FileCheck(root, visit, finish)


    @checked_per_file(_no_eval_check)
    def assert_no_eval(root: Path) -> None:
        run_check(_no_eval_check(root))
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Optional, TypeVar, Union, cast

from .corpus import DEFAULT_EXCLUDE
from .findings import Finding
from .lockstep import Outcome, _run_one, paced
from .packed import FileFacts
from .scan import LazyParsedFile, Listing, ParsedFile, PathLike, ScanResult, _LastRead, _parse_one, corpora_shared, corpus_pairs, record_files_read, relative_posix
from .source import read_ahead

_F = TypeVar("_F", bound=Callable[..., Any])
_Result = TypeVar("_Result")
_Key = tuple[str, int]


@dataclass
class FileCheck:
    """One gate as a per-file check; the fields after ``finish`` mean what they mean for :func:`~py_ci_shared._core.scan.scan_python`."""

    files_or_root: "Union[PathLike, Iterable[PathLike]]"
    visit: "Callable[[ParsedFile], None]"
    finish: "Callable[[ScanResult], Any]"
    rel_root: Optional[Path] = None
    min_files: int = 1
    patterns: Sequence[str] = ("*.py",)
    exclude: Iterable[str] = DEFAULT_EXCLUDE
    include_untracked: bool = True
    use_git: Optional[bool] = None
    include_stubs: bool = False
    #: ``finish`` hands its scan on (returns it, or gives it to a helper that reads ``files``): the scan then lists the parsed files, which read their trees
    #: back through the parse cache on access, and is a plain :class:`~py_ci_shared._core.scan.ScanResult`.
    keep_files: bool = False
    #: More corpora of the same gate, walked in the same pass. Each one's ``finish`` is called before this check's, so it typically keeps its scan for
    #: this check's ``finish`` to judge; an error raised by any of them is the gate's.
    also: "Sequence[FileCheck]" = ()

    def then(self, report: "Callable[[Any], Any]") -> "FileCheck":
        """The same check with *report* applied to what ``finish`` returns: an ``assert_*`` gate on top of its ``find_*`` one."""
        finish = self.finish
        return replace(self, finish=lambda scan: report(finish(scan)))


def findings_check(
    root: "Union[PathLike, Iterable[PathLike]]",
    per_file: "Callable[[ParsedFile], Iterable[Finding]]",
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    """The check of a gate whose findings each come from one file: its ``finish`` returns them sorted by path and line."""
    found: "list[Finding]" = []

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(found, key=lambda f: (f.path, f.line))

    return FileCheck(root, lambda parsed: found.extend(per_file(parsed)), finish, min_files=min_files, use_git=use_git)


def under_check(
    target: "Union[PathLike, Iterable[PathLike]]",
    of_file: "Callable[[ParsedFile], Iterable[Any]]",
    *,
    order: "Callable[[Any], Any]",
    min_files: int,
    allow_unparsed: bool,
    use_git: Optional[bool],
    exclude: "Iterable[str]" = (),
    unique: bool = False,
) -> FileCheck:
    """:func:`~py_ci_shared._core.scan.findings_under` as a per-file check: its ``finish`` returns the list that function returns."""
    skipped = tuple(exclude)
    found: "list[Any]" = []

    def visit(parsed: ParsedFile) -> None:
        if not any(fragment in parsed.rel for fragment in skipped):
            found.extend(of_file(parsed))

    def finish(scan: ScanResult) -> "list[Any]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(set(found) if unique else found, key=order)

    return FileCheck(target, visit, finish, min_files=min_files, use_git=use_git)


def listed_check(
    files: "Iterable[PathLike]",
    of_file: "Callable[[ParsedFile], Iterable[Any]]",
    finish: "Callable[[list[Any], ScanResult], Any]",
    *,
    min_files: int = 1,
    rel_root: "Optional[PathLike]" = None,
    exclude: Iterable[str] = DEFAULT_EXCLUDE,
    include_stubs: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    """A check whose results keep the order *files* (files or directories) are listed in, in a shared walk too.

    ``finish`` gets everything *of_file* returned, file by file in that order, and the scan."""
    base = None if rel_root is None else Path(rel_root)
    entries = [files] if isinstance(files, (str, Path)) else list(files)
    pairs, _ = corpus_pairs(entries, rel_root=base, patterns=("*.py",), exclude=exclude, include_untracked=True, use_git=use_git, include_stubs=include_stubs)
    listed = [path for path, _ in pairs]
    got: "FileFacts[list[Any]]" = FileFacts(listed)

    def visit(parsed: ParsedFile) -> None:
        got.note(parsed.path, list(of_file(parsed)))

    def done(scan: ScanResult) -> Any:
        got.leave_out(problem.path for problem in scan.unparsed)
        return finish([item for items in got.values() for item in items], scan)

    return FileCheck(entries, visit, done, rel_root=base, min_files=min_files, exclude=exclude, include_stubs=include_stubs, use_git=use_git)


@dataclass
class CheckedScan(ScanResult):
    """What ``finish`` gets: the unparsed files and the number of parsed ones. It holds no file, so asking for them is an error and not an empty answer."""

    checked: int = 0

    @property
    def parsed_count(self) -> int:
        return self.checked

    def __iter__(self) -> "Iterator[ParsedFile]":
        raise TypeError("a per-file check gets each file in visit(); finish() has none to walk")


def checked_per_file(factory: "Callable[..., FileCheck]", *, weight: int = 1) -> "Callable[[_F], _F]":
    """Mark a gate function with the factory of its per-file form, so that a shared pass can run it together with others.

    *weight* says how many ordinary checks it takes the time of, measured on a large repository: ``SharedPass.share_out`` makes even parts from it."""

    def mark(gate: _F) -> _F:
        gate.per_file = factory  # type: ignore[attr-defined]
        if weight != 1:
            gate.pass_weight = lambda *_, **__: weight  # type: ignore[attr-defined]
        return gate

    return mark


def run_check(check: FileCheck) -> _Result:  # type: ignore[type-var]  # ``finish`` is untyped: the caller's own annotation says what it returns
    """Run one check by itself; returns what its ``finish`` returned, or raises what it raised."""
    return cast(_Result, run_checks({"": lambda: check})[""].result())


class _Corpus:
    """One list of files and the checks that read exactly it."""

    def __init__(self, files: Listing) -> None:
        self.files = files
        self.readers: "list[_Key]" = []

    def positions(self) -> "dict[Path, int]":
        """The place of each file in the list."""
        return {path: place for place, (path, _) in enumerate(self.files)}


class _Wanted:
    """The union of some corpora. Which of them hold a file is one integer for the file: bit N for corpus N."""

    def __init__(self, corpora: "Sequence[_Corpus]") -> None:
        self.corpora = corpora
        self.table: "list[Path]" = corpora[0].files.table if corpora else []
        self.holders: "dict[int, int]" = {}  # number of a file -> the corpora that hold it, files in the order they were listed
        for place, corpus in enumerate(corpora):
            for number in corpus.files.numbers:
                self.holders[number] = self.holders.get(number, 0) | 1 << place

    def in_path_order(self) -> "list[int]":
        return sorted(self.holders, key=lambda number: self.table[number].as_posix())

    def users(self, number: int, outcomes: "Mapping[str, Outcome]") -> "list[tuple[_Key, str]]":
        """The checks without an outcome that read the file, each with the name it knows the file by."""
        holders, path = self.holders[number], self.table[number]
        names: "dict[Optional[Path], str]" = {}  # every check notes the same string
        found: "list[tuple[_Key, str]]" = []
        for place, corpus in enumerate(self.corpora):
            if holders >> place & 1:
                base = corpus.files.base_of(number)
                rel = names.get(base) or names.setdefault(base, relative_posix(path, base))
                found.extend((name, rel) for name in corpus.readers if name[0] not in outcomes)
        return found


def _walk(wanted: _Wanted, checks: "dict[_Key, FileCheck]", scans: "dict[_Key, ScanResult]", outcomes: "dict[str, Outcome]") -> None:
    """Parse each file of *wanted* once and give it to the checks that list it; a check that raises is taken out of *checks*.

    A name is a gate and the number of its corpus: ``0`` for the check itself, ``1`` and on for its ``also``."""
    last_read: "dict[_Key, _LastRead]" = {}
    # One check alone walks in the order it listed its files; a shared walk goes by the POSIX spelling, which is how a directory is listed.
    numbers = list(wanted.holders) if len(checks) == 1 else wanted.in_path_order()
    # A gate by itself is over before a thread pays off; the shared walk of a cold tree would spend minutes waiting for the disk.
    with read_ahead(wanted.table[n] for n in numbers) if len(checks) > 1 else nullcontext(lambda: None) as done_with_one:
        for number in paced(numbers, lambda n: wanted.table[n]):  # a check that runs inside a shared pass keeps in step with the others
            path, users = wanted.table[number], wanted.users(number, outcomes)
            if not users:
                done_with_one()
                continue
            item = _parse_one(path, users[0][1])
            for name, rel in users:
                scan = scans[name]
                if not isinstance(item, ParsedFile):
                    scan.unparsed.append(type(item)(item.path, rel, item.line, item.kind, item.message))
                    continue
                if isinstance(scan, CheckedScan):
                    scan.checked += 1
                else:
                    scan.files.append(LazyParsedFile(item.path, rel, last_read.setdefault(name, _LastRead())))
                parsed = ParsedFile(item.path, rel, item.tree, item.source)
                outcome = _run_one(lambda: checks[name].visit(parsed))  # noqa: B023 -- called at once
                if outcome.error is not None:
                    outcomes[name[0]] = outcome
            item = parsed = None  # type: ignore[assignment]  # the tree goes before the next file is parsed
            done_with_one()


def _finish(name: str, checks: "dict[_Key, FileCheck]", scans: "dict[_Key, ScanResult]", listed: "dict[_Key, _Corpus]") -> Any:
    """The verdict of one check, whose facts leave the dicts with it."""
    numbers = sorted(number for gate, number in checks if gate == name)
    for number in numbers:  # a shared walk goes in path order; each scan reports in the order its corpus was listed
        scan = scans[name, number]
        if scan.unparsed or scan.files:
            position = listed[name, number].positions()
            scan.unparsed.sort(key=lambda p: position.get(p.path, 0))
            scan.files.sort(key=lambda f: position.get(f.path, 0))
    record_files_read(sum(scans[name, number].parsed_count + len(scans[name, number].unparsed) for number in numbers))
    # out of the dicts: what this check collected goes with it, before the next one builds its report
    own = [(checks.pop((name, number)), scans.pop((name, number))) for number in numbers]
    for part, scan in own[1:]:
        part.finish(scan)
    return own[0][0].finish(own[0][1])


def run_checks(factories: "Mapping[str, Callable[[], FileCheck]]") -> "dict[str, Outcome]":
    """Build every check and run them all over one walk of their files, returning each one's :class:`Outcome` under its name."""
    outcomes: "dict[str, Outcome]" = {}
    checks: "dict[_Key, FileCheck]" = {}
    scans: "dict[_Key, ScanResult]" = {}
    corpora: "dict[int, _Corpus]" = {}
    listed: "dict[_Key, _Corpus]" = {}

    def prepare(name: str, factory: "Callable[[], FileCheck]") -> None:
        check = factory()
        for number, part in enumerate((check, *check.also)):
            files, rel_root = corpus_pairs(
                part.files_or_root,
                rel_root=part.rel_root,
                patterns=part.patterns,
                exclude=part.exclude,
                include_untracked=part.include_untracked,
                use_git=part.use_git,
                include_stubs=part.include_stubs,
            )
            corpus = corpora.setdefault(id(files), _Corpus(cast(Listing, files)))  # the corpus holds the listing, so its id stays its own
            corpus.readers.append((name, number))
            listed[name, number] = corpus
            scans[name, number] = (ScanResult if part.keep_files else CheckedScan)(root=rel_root, min_files=part.min_files)
            checks[name, number] = replace(part, files_or_root=())  # the corpus is listed: the caller's own list of paths can go

    with corpora_shared():
        for name, factory in factories.items():
            outcome = _run_one(lambda: prepare(name, factory))  # noqa: B023 -- called at once
            if outcome.error is not None:
                outcomes[name] = outcome

    _walk(_Wanted(list(corpora.values())), checks, scans, outcomes)

    for name in factories:
        if name not in outcomes:
            outcomes[name] = _run_one(lambda: _finish(name, checks, scans, listed))  # noqa: B023 -- called at once
    return {name: outcomes[name] for name in factories}
