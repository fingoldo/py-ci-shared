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

import logging
import os
import sqlite3
import time
from bisect import bisect_left
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Optional, TypeVar, Union, cast

from .corpus import DEFAULT_EXCLUDE
from .findings import Finding
from .lockstep import Outcome, _run_one, in_step, out_of_step, paced, visiting
from .packed import FileFacts
from .scan import LazyParsedFile, Listing, ParsedFile, PathLike, ScanResult, _LastRead, _parse_one, corpora_shared, corpus_pairs, record_files_read, relative_posix
from .source import read_ahead
from .visit_cache import MANY_FILES, VisitCache, cache_enabled, without_cache

logger = logging.getLogger(__name__)

#: The file that a check is visiting now.
visited_file: "list[Optional[Path]]" = [None]

_F = TypeVar("_F", bound=Callable[..., Any])
_Result = TypeVar("_Result")
_Item = TypeVar("_Item")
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


@dataclass(repr=False, eq=False)
class CheckedScan(ScanResult):
    """What ``finish`` gets: the unparsed files and the number of parsed ones. It holds no file, so asking for them is an error and not an empty answer."""

    checked: int = 0

    def __repr__(self) -> str:
        return f"CheckedScan(root={self.root!r}, checked={self.checked}, unparsed={self.unparsed!r}, min_files={self.min_files})"

    @property
    def parsed_count(self) -> int:
        return self.checked

    def __iter__(self) -> "Iterator[ParsedFile]":
        raise TypeError("a per-file check gets each file in visit(); finish() has none to walk")


def _no_files(_: CheckedScan) -> "list[ParsedFile]":
    raise TypeError("a per-file check keeps no file: count them with parsed_count, and take what a file gives in visit()")


# Set after the class: a dataclass would take a property in the body for the default value of the inherited field.
CheckedScan.files = property(_no_files, lambda _, __: None)  # type: ignore[assignment,misc]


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


def collected_over(
    files_or_root: "Union[PathLike, Iterable[PathLike]]",
    of_file: "Callable[[ParsedFile], Iterable[_Item]]",
    *,
    root: Optional[PathLike] = None,
    patterns: Sequence[str] = ("*.py",),
    exclude: Iterable[str] = DEFAULT_EXCLUDE,
    include_untracked: bool = True,
    use_git: Optional[bool] = None,
    include_stubs: bool = False,
    min_files: int = 1,
) -> "tuple[list[_Item], ScanResult]":
    """Everything *of_file* gives for the parsed files, in the order they are listed, and the scan with the unparsed ones and the number of the others.

    The same arguments as :func:`scan_python`, for a gate that asks each file one question: in a shared pass the answer is remembered, and a file that did not
    change is not even read. *of_file* must look at nothing but its file."""
    found: "list[_Item]" = []

    def visit(parsed: ParsedFile) -> None:
        found.extend(of_file(parsed))

    def finish(scan: ScanResult) -> ScanResult:
        return scan

    check = FileCheck(
        files_or_root if isinstance(files_or_root, (str, os.PathLike)) else list(files_or_root),
        visit,
        finish,
        rel_root=None if root is None else Path(root),
        patterns=tuple(patterns),
        exclude=exclude,
        include_untracked=include_untracked,
        use_git=use_git,
        include_stubs=include_stubs,
        min_files=min_files,
    )
    scan: ScanResult = run_check(check)
    return found, scan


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
        self._readers: "dict[tuple[int, int], list[tuple[_Corpus, list[_Key]]]]" = {}  # (corpora that hold a file, number of outcomes) -> their checks without one
        self.holders: "dict[int, int]" = {}  # number of a file -> the corpora that hold it, files in the order they were listed
        for place, corpus in enumerate(corpora):
            for number in corpus.files.numbers:
                self.holders[number] = self.holders.get(number, 0) | 1 << place

    def in_path_order(self) -> "list[int]":
        return sorted(self.holders, key=lambda number: self.table[number].as_posix())

    def names_of(self, reader: _Key) -> str:
        """What the names that *reader* knows its files by are relative to."""
        files = next(corpus.files for corpus in self.corpora if reader in corpus.readers)
        return repr((files.base, sorted((str(self.table[number]), str(base)) for number, base in files.other_bases.items())))

    def users(self, number: int, outcomes: "Mapping[str, Outcome]") -> "list[tuple[str, list[_Key]]]":
        """The checks without an outcome that read the file, by the name they know it by. An outcome is only ever added, so the lists are made once for each number of them."""
        holders, path = self.holders[number], self.table[number]
        readers = self._readers.get((holders, len(outcomes)))
        if readers is None:
            holding = [corpus for place, corpus in enumerate(self.corpora) if holders >> place & 1]
            left = [(corpus, [name for name in corpus.readers if name[0] not in outcomes]) for corpus in holding]
            readers = self._readers[holders, len(outcomes)] = [(corpus, names) for corpus, names in left if names]
        known: "dict[Optional[Path], str]" = {}  # every check notes the same string
        found: "list[tuple[str, list[_Key]]]" = []
        for corpus, names in readers:
            base = corpus.files.base_of(number)
            found.append((known.get(base) or known.setdefault(base, relative_posix(path, base)), names))
        return found


class _Remembrance:
    """What the cache holds for one check when the walk begins. It is told in one go, and before a file that the check has to see all that comes before it, so that
    the check notes its files in the order of the walk."""

    def __init__(self, cache: VisitCache, name: _Key, mine: bytes) -> None:
        """*mine* has a 1 for each file of the walk that the check reads: another check like it may read more, and what that one saw is remembered under the same name."""
        self._cache = cache
        self._name = name
        self.known = cache.known_now(name)
        self._places = [place for place in cache.places_to_replay(name) if mine[place]]
        self._told = 0

    def tell(self, until: Optional[int] = None) -> None:
        """Tell the check about the files before the place *until*, or about all."""
        end = len(self._places) if until is None else bisect_left(self._places, until)
        told, self._told = self._told, max(end, self._told)
        for place in self._places[told:end]:
            self._cache.replay(self._name, place)


class _Walk:
    """One walk over the files of *wanted*: each is parsed once, for the checks that list it and have nothing remembered about it.

    A name is a gate and the number of its corpus: ``0`` for the check itself, ``1`` and on for its ``also``."""

    def __init__(self, wanted: _Wanted, checks: "dict[_Key, FileCheck]", scans: "dict[_Key, ScanResult]", outcomes: "dict[str, Outcome]") -> None:
        self._wanted = wanted
        self._checks = checks
        self._scans = scans
        self._outcomes = outcomes
        self._last_read: "dict[_Key, _LastRead]" = {}
        # One check alone walks in the order it listed its files; a shared walk goes by the POSIX spelling, which is how a directory is listed.
        self._numbers = list(wanted.holders) if len(checks) == 1 else wanted.in_path_order()
        self._cache: "Optional[VisitCache]" = None
        self._remembrances: "dict[_Key, _Remembrance]" = {}
        #: The gates that have to run again by themselves: see :meth:`VisitCache.visit`.
        self.broken_off: "set[str]" = set()

    def run(self) -> None:
        """Give every file to its checks; the outcome of a check that raises is noted, and it gets no more files."""
        with _remembered(self._wanted, self._numbers, self._checks) as self._cache:
            table = self._wanted.table
            to_parse = self._to_parse()
            if self._cache is not None:
                for at, corpus in enumerate(self._wanted.corpora):
                    mine = bytes(self._wanted.holders[number] >> at & 1 for number in self._numbers)
                    self._remembrances.update((name, _Remembrance(self._cache, name, mine)) for name in corpus.readers)
            # A check of a few files is over before a thread pays off; the walk of a cold tree would spend minutes waiting for the disk.
            ahead = (table[number] for number, needed in zip(self._numbers, to_parse) if needed)
            with read_ahead(ahead) if len(self._numbers) >= MANY_FILES else nullcontext(lambda path: None) as done_with:
                # a check that runs inside a shared pass keeps in step with the others
                for place, number in paced([item for item in enumerate(self._numbers) if to_parse[item[0]]], lambda item: table[item[1]]):
                    users = self._wanted.users(number, self._outcomes)
                    if users:
                        self._file(place, table[number], users)
                    done_with(table[number])
            self._tell_the_rest()

    def _tell_the_rest(self) -> None:
        """Give each check what is remembered about the files after the last one that it had to see, and count the files that it did not see."""
        numbers = {number: place for place, number in enumerate(self._numbers)} if self._remembrances else {}
        for corpus in self._wanted.corpora:
            places = [(numbers[number], number) for number in dict.fromkeys(corpus.files.numbers)] if numbers else []
            for name in corpus.readers:
                remembrance = self._remembrances.pop(name, None)
                if remembrance is None or name[0] in self._outcomes:
                    continue
                self._settle(name, _run_one(remembrance.tell))
                scan, known = self._scans[name], remembrance.known
                if isinstance(scan, CheckedScan):
                    scan.checked += sum(known[place] for place, _ in places)
                    continue
                for place, number in places:
                    if known[place]:
                        self._note(name, scan, self._wanted.table[number], relative_posix(self._wanted.table[number], corpus.files.base_of(number)))

    def replayed(self) -> "dict[_Key, int]":
        """For how many files each check has something to be told in the next run."""
        return {} if self._cache is None else {cast(_Key, name): len(check.facts) for name, check in self._cache.checks.items()}

    def _to_parse(self) -> "Sequence[int]":
        """For each file, whether a check has to see it."""
        cache, wanted = self._cache, self._wanted
        if cache is None:
            return b"\x01" * len(self._numbers)
        unknown = [cache.not_known_to_all(corpus.readers) for corpus in wanted.corpora]
        return bytearray(
            any(holders >> at & 1 and part[place] for at, part in enumerate(unknown)) for place, holders in enumerate(map(wanted.holders.__getitem__, self._numbers))
        )

    def _file(self, place: int, path: Path, users: "list[tuple[str, list[_Key]]]") -> None:
        cache, item = self._cache, None
        if cache is not None:
            cache.turn_of(place)
        for name, rel in ((name, rel) for rel, names in users for name in names):
            if name[0] in self._outcomes:  # another corpus of the same gate failed on this very file
                continue
            if cache is not None:
                remembrance = self._remembrances[name]
                if remembrance.known[place]:
                    continue  # it is told in its turn
                self._settle(name, _run_one(lambda: remembrance.tell(place)))  # noqa: B023 -- called at once
                if name[0] in self._outcomes:
                    continue
            scan = self._scans[name]
            if cache is not None and cache.has(name, place):  # it had to be read to see that it is the same
                self._note(name, scan, path, rel)
                self._settle(name, _run_one(lambda: cache.replay(name, place)))  # noqa: B023 -- called at once
                continue
            if item is None:
                item = _parse_one(path, rel)
            if not isinstance(item, ParsedFile):
                scan.unparsed.append(type(item)(item.path, rel, item.line, item.kind, item.message))
                continue
            self._note(name, scan, item.path, rel)
            self._settle(name, _run_one(lambda: self._visit(name, place, ParsedFile(item.path, rel, item.tree, item.source))))  # noqa: B023 -- called at once

    def _visit(self, name: _Key, place: int, parsed: ParsedFile) -> None:
        visit = self._checks[name].visit
        visited_file[0] = parsed.path
        try:
            if self._cache is None:
                visit(parsed)
            elif not self._cache.visit(name, place, lambda: visit(parsed)):
                self.broken_off.add(name[0])
                raise RuntimeError("the check starts again without the cache")
        finally:
            visited_file[0] = None

    def _settle(self, name: _Key, outcome: Outcome) -> None:
        if outcome.error is not None:
            self._outcomes[name[0]] = outcome

    def _note(self, name: _Key, scan: ScanResult, path: Path, rel: str) -> None:
        if isinstance(scan, CheckedScan):
            scan.checked += 1
        else:
            scan.files.append(LazyParsedFile(path, rel, self._last_read.setdefault(name, _LastRead())))


@contextmanager
def _remembered(wanted: _Wanted, numbers: "list[int]", checks: "Mapping[_Key, FileCheck]") -> "Iterator[Optional[VisitCache]]":
    """The cache of a shared walk while it runs. None for a check of a few files alone, outside a shared pass, and when it is off."""
    cache = None
    if (in_step() or len(numbers) >= MANY_FILES or len({gate for gate, _ in checks}) > 1) and cache_enabled():
        try:
            visits: "dict[Hashable, tuple[Callable[..., None], str]]" = {name: (check.visit, wanted.names_of(name)) for name, check in checks.items()}
            cache = VisitCache(visits, [wanted.table[number] for number in numbers])
        except (OSError, sqlite3.Error) as exc:
            logger.warning("the results of the last run cannot be read (%s): every file is checked again", exc)
    if cache is None:
        yield None
        return
    with cache.watching():
        yield cache
    cache.save_if_possible()


def _finish(name: str, checks: "dict[_Key, FileCheck]", scans: "dict[_Key, ScanResult]", listed: "dict[_Key, _Corpus]") -> Any:
    """The verdict of one check, whose facts leave the dicts with it."""
    numbers = sorted(number for gate, number in checks if gate == name)
    for number in numbers:  # a shared walk goes in path order; each scan reports in the order its corpus was listed
        scan = scans[name, number]
        kept = [] if isinstance(scan, CheckedScan) else scan.files
        if scan.unparsed or kept:
            position = listed[name, number].positions()
            scan.unparsed.sort(key=lambda p: position.get(p.path, 0))
            kept.sort(key=lambda f: position.get(f.path, 0))
    record_files_read(sum(scans[name, number].parsed_count + len(scans[name, number].unparsed) for number in numbers))
    # out of the dicts: what this check collected goes with it, before the next one builds its report
    own = [(checks.pop((name, number)), scans.pop((name, number))) for number in numbers]
    for part, scan in own[1:]:
        part.finish(scan)
    return own[0][0].finish(own[0][1])


#: Measured on a repository of 13,000 files.
_SECONDS_OF_A_REPLAY = 0.00005


@contextmanager
def _paid_by(name: str, costs: "dict[str, float]") -> "Iterator[None]":
    """Add the seconds of the block to the cost of the check *name*, without those of visits that are remembered."""
    started = time.perf_counter() - visiting[0]
    try:
        yield
    finally:
        costs[name] = costs.get(name, 0.0) + time.perf_counter() - visiting[0] - started


def run_checks(factories: "Mapping[str, Callable[[], FileCheck]]", costs: "Optional[dict[str, float]]" = None) -> "dict[str, Outcome]":
    """Build every check and run them all over one walk of their files, returning each one's :class:`Outcome` under its name.

    *costs* gets the seconds of each check apart from its visits: what it takes in a run that remembers them all."""
    costs = {} if costs is None else costs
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

    with corpora_shared(), out_of_step():
        for name, factory in factories.items():
            with _paid_by(name, costs):
                outcome = _run_one(lambda: prepare(name, factory))  # noqa: B023 -- called at once
            if outcome.error is not None:
                outcomes[name] = outcome

    walk = _Walk(_Wanted(list(corpora.values())), checks, scans, outcomes)
    walk.run()
    for (name, _), given in walk.replayed().items():
        costs[name] = costs.get(name, 0.0) + given * _SECONDS_OF_A_REPLAY
    for name in walk.broken_off:
        outcomes[name] = without_cache(lambda: run_checks({name: factories[name]}))[name]  # noqa: B023 -- called at once

    for name in factories:
        if name not in outcomes:
            with _paid_by(name, costs):
                outcomes[name] = _run_one(lambda: _finish(name, checks, scans, listed))  # noqa: B023 -- called at once
    return {name: outcomes[name] for name in factories}
