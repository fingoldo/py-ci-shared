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
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Optional, TypeVar, Union

from .corpus import DEFAULT_EXCLUDE
from .findings import Finding
from .lockstep import Outcome, _run_one
from .scan import ParsedFile, PathLike, ScanResult, _parse_one, corpus_pairs, record_files_read, relative_posix

_F = TypeVar("_F", bound=Callable[..., Any])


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


@dataclass
class CheckedScan(ScanResult):
    """What ``finish`` gets: the unparsed files and the number of parsed ones. It holds no file, so asking for them is an error and not an empty answer."""

    checked: int = 0

    @property
    def parsed_count(self) -> int:
        return self.checked

    def __iter__(self) -> "Iterator[ParsedFile]":
        raise TypeError("a per-file check gets each file in visit(); finish() has none to walk")


def checked_per_file(factory: "Callable[..., FileCheck]") -> "Callable[[_F], _F]":
    """Mark a gate function with the factory of its per-file form, so that a shared pass can run it together with others."""

    def mark(gate: _F) -> _F:
        gate.per_file = factory  # type: ignore[attr-defined]
        return gate

    return mark


def run_check(check: FileCheck) -> Any:
    """Run one check by itself; returns what its ``finish`` returned, or raises what it raised."""
    return run_checks({"": lambda: check})[""].result()


def _walk(wanted: "dict[Path, list[tuple[str, str]]]", checks: "dict[str, FileCheck]", scans: "dict[str, CheckedScan]", outcomes: "dict[str, Outcome]") -> None:
    """Parse each file of *wanted* once and give it to the checks that list it; a check that raises is taken out of *checks*."""
    for path in sorted(wanted):
        users = [(name, rel) for name, rel in wanted.pop(path) if name in checks]
        if not users:
            continue
        item = _parse_one(path, users[0][1])
        for name, rel in users:
            scan = scans[name]
            if not isinstance(item, ParsedFile):
                scan.unparsed.append(type(item)(item.path, rel, item.line, item.kind, item.message))
                continue
            scan.checked += 1
            parsed = ParsedFile(item.path, rel, item.tree, item.source)
            outcome = _run_one(lambda: checks[name].visit(parsed))  # noqa: B023 -- called at once
            if outcome.error is not None:
                outcomes[name] = outcome
                del checks[name]
        item = parsed = None  # type: ignore[assignment]  # the tree goes before the next file is parsed


def run_checks(factories: "Mapping[str, Callable[[], FileCheck]]") -> "dict[str, Outcome]":
    """Build every check and run them all over one walk of their files, returning each one's :class:`Outcome` under its name."""
    outcomes: "dict[str, Outcome]" = {}
    checks: "dict[str, FileCheck]" = {}
    scans: "dict[str, CheckedScan]" = {}
    wanted: "dict[Path, list[tuple[str, str]]]" = {}

    def prepare(name: str, factory: "Callable[[], FileCheck]") -> None:
        check = factory()
        pairs, rel_root = corpus_pairs(
            check.files_or_root,
            rel_root=check.rel_root,
            patterns=check.patterns,
            exclude=check.exclude,
            include_untracked=check.include_untracked,
            use_git=check.use_git,
            include_stubs=check.include_stubs,
        )
        for path, base in pairs:
            wanted.setdefault(path, []).append((name, relative_posix(path, base)))
        scans[name] = CheckedScan(root=rel_root, min_files=check.min_files)
        checks[name] = check

    for name, factory in factories.items():
        outcome = _run_one(lambda: prepare(name, factory))  # noqa: B023 -- called at once
        if outcome.error is not None:
            outcomes[name] = outcome

    _walk(wanted, checks, scans, outcomes)

    for name, check in checks.items():
        record_files_read(scans[name].checked + len(scans[name].unparsed))
        outcomes[name] = _run_one(lambda: check.finish(scans[name]))  # noqa: B023 -- called at once
    return {name: outcomes[name] for name in factories}
