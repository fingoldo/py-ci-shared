"""No public function, method or getter of a Dart package that no test ever runs, by the coverage of ``flutter test --coverage``.

``flutter test --coverage`` writes ``coverage/lcov.info``, with a count for every line that can run. A member whose lines all
have the count 0 was called by no test: what it does, and whether it does anything, nobody has seen. The total percentage does
not say so, and a line added to a tested method hides it further.

A file of *lib_dir* that is missing in the report was loaded by no test at all. It is reported once, when it has a public member.

Private members are reported through the public ones that call them. A member is left alone when the line above it, or its first
line, says ``// not run in tests: reason``, for a branch that the test machine cannot reach. The report is slow to make, so this
is for the check before a release. The code has to be formatted with ``dart format``: a member is found by its indentation.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple, Optional, Union

from ._core import Finding, ScanResult, iter_files, read_text_if_not_binary, relative_posix
from ._gate_run import enforce_findings
from ._core.visit_cache import facts_of_files
from ._gate_report import text_scan_result

__all__ = ["REFRESH_FLAG", "assert_dart_members_are_tested", "find_untested_dart_members"]

GATE = "dart_untested_members"
REFRESH_FLAG = "--refresh-dart-untested-members-baseline"
RULE_MEMBER = "member-never-run"
RULE_FILE = "file-never-loaded"
_TYPE = re.compile(r"^(?:abstract |base |final |interface |sealed |mixin |extension type )*(?:class|mixin|extension|enum|extension type)\s+(?:const\s+)?(\w+)")
_NAMED = re.compile(r"(?:\b[gs]et\s+(\w+)|\boperator\s*(\S+?)\s*\(|([\w.]+)\s*(?:<[^()]*>)?\s*\()")
_NOT_A_MEMBER = re.compile(r"^(?:@|//|/\*|\*|\}|\)|\]|import\b|export\b|part\b|library\b|typedef\b|return\b|case\b|default\b)")
_NOTED = re.compile(r"//\s*not run in tests:\s*\S")
_GENERATED = (".g.dart", ".freezed.dart", ".mocks.dart")


class _Member(NamedTuple):
    name: str
    first: int
    last: int
    noted: bool


def _name(head: str) -> Optional[str]:
    before = re.split(r"=>|\{\s*$|(?<![=!<>])=(?!=)", head, maxsplit=1)[0]
    m = _NAMED.search(before)
    return next((group for group in m.groups() if group), None) if m else None


def _blocks(lines: list[str], indent: int, start: int, end: int) -> Iterator[tuple[int, int]]:
    """First and last line (from 0) of every declaration that begins at *indent* between *start* and *end*."""
    at = start
    margin = " " * indent
    while at < end:
        line = lines[at]
        body = line[indent:]
        if not line.startswith(margin) or not body.strip() or body[0] == " " or _NOT_A_MEMBER.match(body):
            at += 1
            continue
        last = at
        while last < end and not (lines[last].rstrip().endswith((";", "}")) and len(lines[last]) - len(lines[last].lstrip()) == indent):
            # The end of a declaration stands at its own indentation, or closes a wrapped expression with `;`.
            nxt = lines[last + 1] if last + 1 < end else ""
            if lines[last].rstrip().endswith(";") and nxt.startswith(margin) and nxt[indent : indent + 1] not in ("", " ") and not nxt[indent:].startswith("}"):
                break
            last += 1
        yield at, min(last, end - 1)
        at = last + 1


def _members(text: str) -> Iterator[_Member]:
    lines = text.splitlines()

    def member(first: int, last: int, owner: str) -> Optional[_Member]:
        head = " ".join(line.strip() for line in lines[first : min(last, first + 12) + 1])
        name = _name(head)
        if name is None or any(part.startswith("_") for part in [owner, *name.split(".")] if part):
            return None
        noted = any(_NOTED.search(lines[i]) for i in (first - 1, first) if i >= 0)
        return _Member(f"{owner}.{name}" if owner and not name.startswith(owner) else name, first + 1, last + 1, noted)

    for first, last in _blocks(lines, 0, 0, len(lines)):
        owner = _TYPE.match(lines[first])
        if owner is None:
            found = member(first, last, "")
            if found:
                yield found
            continue
        for inner_first, inner_last in _blocks(lines, 2, first + 1, last):
            found = member(inner_first, inner_last, owner.group(1))
            if found:
                yield found


def _counts(report: str) -> dict[str, dict[int, int]]:
    """The count of every line, by the path of the file as it stands in the report, with forward slashes."""
    counts: dict[str, dict[int, int]] = {}
    current: dict[int, int] = {}
    for line in report.splitlines():
        if line.startswith("SF:"):
            current = counts.setdefault(line[3:].strip().replace("\\", "/"), {})
        elif line.startswith("DA:"):
            number, count = line[3:].split(",")[:2]
            current[int(number)] = current.get(int(number), 0) + int(count)
    return counts


def _of_file(counts: Mapping[str, dict[int, int]], rel: str) -> Optional[dict[int, int]]:
    return counts.get(rel) or next((lines for path, lines in counts.items() if path.endswith("/" + rel)), None)


def _scan(root: Path, report: Path, lib_dir: str, use_git: Optional[bool]) -> tuple[list[Finding], ScanResult, list[str]]:
    text = read_text_if_not_binary(report) if report.is_file() else None
    counts = _counts(text or "")
    if not counts:
        return [], text_scan_result(root, (), []), [f"{report} has no coverage in it: run `flutter test --coverage` first"]
    findings: list[Finding] = []
    files = [path for path in iter_files(root / lib_dir, ("*.dart",), use_git=use_git) if not path.name.endswith(_GENERATED)]
    read = facts_of_files(files, lambda path: None if (source := read_text_if_not_binary(path)) is None else list(_members(source)), root)
    judged = [(relative_posix(path, root), own) for path, own in zip(files, read) if own is not None]
    for rel, own_members in judged:
        members = [m for m in own_members if not m.noted]
        lines = _of_file(counts, rel)
        if lines is None:
            if members:
                names = ", ".join(m.name for m in members[:3])
                findings.append(Finding(rel, 1, RULE_FILE, f"no test loads this file, which has {names}", key=RULE_FILE))
            continue
        for member in members:
            own = [count for number, count in lines.items() if member.first <= number <= member.last]
            if own and not any(own):
                findings.append(Finding(rel, member.first, RULE_MEMBER, f"{member.name} is run by no test", key=f"{RULE_MEMBER}::{member.name}"))
    return findings, text_scan_result(root, (rel for rel, _ in judged), []), []


def find_untested_dart_members(
    package_root: Union[str, Path], *, report: Union[str, Path, None] = None, lib_dir: str = "lib", use_git: Optional[bool] = None
) -> list[Finding]:
    """Every public member under *lib_dir* that the coverage *report* (default ``coverage/lcov.info``) has only zeros for."""
    root = Path(package_root)
    return _scan(root, Path(report) if report else root / "coverage" / "lcov.info", lib_dir, use_git)[0]


def assert_dart_members_are_tested(
    package_root: Union[str, Path],
    *,
    report: Union[str, Path, None] = None,
    lib_dir: str = "lib",
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a public member that no test runs, and without a coverage report."""
    root = Path(package_root)
    findings, scan, problems = _scan(root, Path(report) if report else root / "coverage" / "lcov.info", lib_dir, use_git)
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="write a test that calls it, or say why the test machine cannot: // not run in tests: reason",
        extra_problems=problems,
    )
