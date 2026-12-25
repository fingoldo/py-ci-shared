"""Delete one statement of a Dart file at a time and see whether a test fails.

A line that a test runs is not a line that a test checks. A call, a ``throw`` or an assignment that can be taken away with every
test still green is either not needed or not tested.

For each statement of *source* that stands complete on lines of its own (a call, an ``await``, a ``throw``, an assignment to
something that exists before), the statement is replaced by nothing, the tests are run, and the file is put back. Returned are the
statements nobody missed. Lines that log are left alone (*ignored_calls*). A deletion that does not compile counts as noticed, and
that is why declarations are not tried.

It takes one test run for each statement, so it is for the lines of one change, by hand before a release::

    python -m py_ci_shared.dart_statement_deletion lib/src/cart.dart test/cart_test.dart --lines 40-95

The file on disk is changed while it runs. It is put back after each run and when the run is interrupted; nothing is tried when git
says that the file has changes that are not committed, unless ``--uncommitted`` is given.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import NamedTuple, Optional, Union

from ._core.console import safe_stdio, write_text
from ._core.git import git_output
from ._core.inputs import find_program
from ._core.rewrite import rewrite_file
from ._core.source import text_lines
from ._dart_source import _mask_strings, _strip_comments

__all__ = ["DEFAULT_IGNORED_CALLS", "Statement", "find_unnoticed_deletions", "main", "removable_statements"]

DEFAULT_IGNORED_CALLS = ("AppLog", "SharedLog", "debugPrint", "print", "log", "assert")
_KEYWORD = re.compile(
    r"^(?:(?:if|else|for|while|do|switch|case|default|try|catch|finally|return|break|continue|yield|final|const|var|late|static|import|export|part|class)\b"
    r"|[@})\](])"
)
_DECLARES = re.compile(r"^(?!await\b|throw\b)[\w<>?,.\s\[\]]*[\w>?\]]\s+\w+\s*(?:=(?!=)|;|\()")
_ACTS = re.compile(r"\)\s*;$|^throw\b|(?<![=!<>])=(?!=)|\+\+;?$|--;?$", re.DOTALL)
_TIMEOUT_S = 900


class Statement(NamedTuple):
    """One statement: its first and last line, counted from 1, and its text."""

    first: int
    last: int
    text: str


def _depth(line: str) -> int:
    return sum(line.count(c) for c in "([{") - sum(line.count(c) for c in ")]}")


def _end_of(masked: Sequence[str], first: int) -> int:
    """The line where the statement of line *first* ends with ``;``, or -1 when it does not."""
    depth = 0
    for at in range(first, min(first + 60, len(masked))):
        depth += _depth(masked[at])
        if depth < 0:
            return -1
        if depth == 0 and masked[at].rstrip().endswith(";"):
            return at
    return -1


def removable_statements(source: str, *, ignored_calls: Iterable[str] = DEFAULT_IGNORED_CALLS) -> list[Statement]:
    """The statements of *source* that can be taken away without changing what is declared."""
    logs = re.compile(rf"(?:await\s+|unawaited\()?(?:{'|'.join(map(re.escape, ignored_calls)) or '(?!)'})\b")
    lines = text_lines(source)
    masked = text_lines(_mask_strings(_strip_comments(source)))
    found: list[Statement] = []
    before = ""
    done = -1
    for at, line in enumerate(masked):
        begin = line.strip()
        if not begin:
            continue
        # A statement begins behind the end of another one or at the beginning of a block, inside of a function.
        begins = at > done and line.startswith("    ") and before.endswith((";", "{", "}", ":"))
        before = begin
        last = _end_of(masked, at) if begins and not _KEYWORD.match(begin) and not logs.match(begin) else -1
        if last < 0:
            continue
        text = "\n".join(masked[at : last + 1]).strip()
        if _ACTS.search(text) and not _DECLARES.match(text):
            found.append(Statement(at + 1, last + 1, "\n".join(lines[at : last + 1]).strip()))
            done = last
    return found


def _flutter_test(root: Path) -> Callable[[Sequence[str]], bool]:
    flutter = find_program("flutter") or find_program("dart")
    if flutter is None:
        raise AssertionError("neither flutter nor dart is on PATH, so no test can run")

    def passes(tests: Sequence[str]) -> bool:
        done = subprocess.run([flutter, "test", *tests], cwd=root, capture_output=True, timeout=_TIMEOUT_S, check=False)  # nosec B603
        return done.returncode == 0

    return passes


def _wanted(statements: Iterable[Statement], lines: Optional[tuple[int, int]]) -> Iterator[Statement]:
    for statement in statements:
        if lines is None or (statement.first <= lines[1] and statement.last >= lines[0]):
            yield statement


def find_unnoticed_deletions(
    package_root: Union[str, Path],
    source: str,
    tests: Sequence[str],
    *,
    lines: Optional[tuple[int, int]] = None,
    ignored_calls: Iterable[str] = DEFAULT_IGNORED_CALLS,
    passes: Optional[Callable[[Sequence[str]], bool]] = None,
    uncommitted: bool = False,
) -> list[Statement]:
    """The statements of *source*, a path in the package, that no test of *tests* misses.

    *passes* runs the tests and says whether all passed; without it ``flutter test`` does.
    """
    root = Path(package_root)
    path = root / source
    if not tests:
        raise AssertionError("no test was given, so nothing could notice a deletion")
    if not uncommitted and git_output(root, "status", "--porcelain", "--", source).strip():
        raise AssertionError(f"{source} has changes that are not committed: commit them first, the file is changed while this runs")
    run = passes or _flutter_test(root)
    if not run(tests):
        raise AssertionError("the tests fail before anything is deleted")
    before = path.read_bytes()
    text = before.decode("utf-8-sig")
    kept: list[Statement] = []
    now = before
    try:
        for statement in _wanted(removable_statements(text, ignored_calls=ignored_calls), lines):
            all_lines = text_lines(text)
            all_lines[statement.first - 1 : statement.last] = [""] * (statement.last - statement.first + 1)
            changed = "\n".join([*all_lines, ""]).encode("utf-8")
            rewrite_file(path, now, changed)
            now = changed
            if run(tests):
                kept.append(statement)
    finally:
        if now != before:
            rewrite_file(path, now, before)
    return kept


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Print the statements nobody missed; exit code 1 when there are any."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("source")
    parser.add_argument("tests", nargs="+")
    parser.add_argument("--root", default=".")
    parser.add_argument("--lines", help="FIRST-LAST")
    parser.add_argument("--uncommitted", action="store_true")
    args = parser.parse_args(argv)
    first, _, last = (args.lines or "").partition("-")
    lines = (int(first), int(last or first)) if first else None
    kept = find_unnoticed_deletions(args.root, args.source, args.tests, lines=lines, uncommitted=args.uncommitted)
    for statement in kept:
        write_text(f"{args.source}:{statement.first}: no test misses `{' '.join(statement.text.split())[:160]}`\n")
    return 1 if kept else 0


if __name__ == "__main__":
    safe_stdio()
    sys.exit(main())
