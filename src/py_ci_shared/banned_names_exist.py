"""A guard against forbidden names forbids names that exist, and its ``grep`` tells "not found" from "could not look".

* :func:`assert_banned_names_exist`: every name of a hand-written list stands as a whole word in the source it is about, such as the recorded public API
  of a package, or is listed as removed, with the version. A name with a typing error forbids nothing and passes for ever;
* :func:`assert_guard_greps_tell_an_error`: in a shell script ``if grep -r "Name" lib; then echo found; exit 1; fi`` passes when ``lib`` was renamed: grep
  ends with 2 and the condition is false, as it is for "no match". A finding is a ``grep`` over files in a condition whose match is the failure, when
  its complaint is thrown away (``2>/dev/null``, ``-s``) or when nothing in the script asks whether the target exists (``[ -d lib ]``) or looks at ``$?``.

A line with ``# grep accepts: reason`` on it or directly above is left alone.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ScanResult, iter_files
from ._core.source import read_named_text, text_lines
from ._gate_report import facts_of_texts, text_scan_result
from ._gate_run import enforce_findings
from ._shell_blocks import _Lexer
from .skip_as_pass import _if_blocks

__all__ = ["REFRESH_FLAG", "assert_banned_names_exist", "assert_guard_greps_tell_an_error", "find_blind_greps", "missing_banned_names"]

GATE = "banned_names_exist"
REFRESH_FLAG = "--refresh-banned-names-exist-baseline"
RULE = "grep-error-is-no-match"
_SHELL = re.compile(rb"\A(?:\xef\xbb\xbf|\xff\xfe|\xfe\xff)?#!.*\b(?:ba|z|da|k)?sh\b")
_ACCEPTED = re.compile(r"#\s*grep accepts:\s*\S")
_TAKES_A_VALUE = frozenset({"-e", "-f", "-m", "-A", "-B", "-C"})
_REMEMBERS = re.compile(r"[A-Za-z_]\w*\+?=")
_CAPTURED = re.compile(r"[A-Za-z_]\w*=\"?\$\((.*)\)\"?", re.DOTALL)
_REDIRECT = re.compile(r"\d*(?:>>?|<|>&|<&|&>)")


def missing_banned_names(names: Iterable[str], source: str, removed: Optional[Mapping[str, str]] = None) -> list[str]:
    """The *names* that are no word of *source* and are not listed in *removed* (``{name: version}``)."""
    gone = {name for name, version in (removed or {}).items() if str(version).strip()}
    return [name for name in dict.fromkeys(names) if name not in gone and not re.search(rf"(?<!\w){re.escape(name)}(?!\w)", source)]


def assert_banned_names_exist(names: Iterable[str], source: str, removed: Optional[Mapping[str, str]] = None) -> None:
    """Fail on a forbidden name that *source* does not know, on an empty list and on an empty source."""
    listed = list(names)
    if not listed or not source.strip():
        raise AssertionError(f"nothing was compared: {len(listed)} forbidden names and {len(source.strip())} characters of source")
    if missing := missing_banned_names(listed, source, removed):
        raise AssertionError(f"these forbidden names exist nowhere, so the guard forbids nothing: {', '.join(missing)}")
    if known := [name for name in (removed or {}) if name not in missing_banned_names([name], source)]:
        raise AssertionError(f"listed as removed and still there: {', '.join(known)}")


def _targets(words: Sequence[str]) -> tuple[list[str], bool]:
    """The files or folders a ``grep`` reads, and whether its complaints are thrown away."""
    plain: list[str] = []
    silent, pattern_given, skip = False, False, False
    for i, word in enumerate(words[1:], start=1):
        if skip:
            skip = False
        elif _REDIRECT.match(word):
            silent = silent or (word.startswith(("2>", "&>")) and "/dev/null" in word + "".join(words[i + 1 : i + 2]))
            skip = bool(_REDIRECT.fullmatch(word))
        elif word in _TAKES_A_VALUE:
            pattern_given = pattern_given or word in ("-e", "-f")
            skip = True
        elif word.startswith("-") and word != "-":
            silent = silent or (not word.startswith("--") and "s" in word) or word == "--no-messages"
            pattern_given = pattern_given or word.startswith(("--regexp", "--file"))
        else:
            plain.append(word)
    return (plain if pattern_given else plain[1:]), silent


def _fails(commands: Iterable[Sequence[str]]) -> bool:
    return any((words[0] in ("exit", "return") and words[1:2] != ["0"]) or (len(words) == 1 and _REMEMBERS.match(words[0])) for words in commands)


def _asked_for(target: str, text: str) -> bool:
    bare = re.escape(target.strip("\"'").rstrip("/"))
    return bool(re.search(rf"(?:\[\[?|\btest)\s+(?:!\s+)?-[edfrs]\s+[\"']?{bare}/?[\"']?(?=\s|\])", text))


def _grep(words: list[str]) -> list[str]:
    """The words of the ``grep`` that decides a condition, ``grep ...`` or ``hits=$(grep ...)``; empty for anything else."""
    if len(words) == 1 and (inner := _CAPTURED.fullmatch(words[0])):
        tokens = _Lexer(inner.group(1)).run()
        words = [value for kind, value in tokens if kind == "word"] if all(kind == "word" for kind, _ in tokens) else []
    return words if words and words[0] in ("grep", "egrep", "fgrep") else []


def _of_script(rel: str, text: str) -> Iterator[Finding]:
    lines = text_lines(text)
    for block in _if_blocks(lines):
        for words in map(_grep, block.commands["if"]):
            if not words or not _fails(block.commands["then"]):
                continue
            targets, silent = _targets(words)
            unasked = [target for target in targets if target != "-" and not _asked_for(target, text)]
            if not targets or not (silent or unasked) or any(_ACCEPTED.search(line) for line in lines[max(0, block.line - 1) : block.line + 1]):
                continue
            why = "its complaint is thrown away" if silent else f"nothing asks whether {unasked[0]} exists"
            yield Finding(rel, block.line + 1, RULE, f"`{' '.join(words)[:80]}`: a grep that could not read passes as no match, and {why}")


def _script_text(path: Path) -> Optional[str]:
    """The text of a shell script; None for a file without a suffix that is something else."""
    if not path.suffix and (path.stat().st_size >= 1_000_000 or not _SHELL.match(path.read_bytes()[:400].replace(b"\0", b""))):
        return None
    return read_named_text(path)


def _scan(root: Path, use_git: Optional[bool]) -> tuple[list[Finding], ScanResult]:
    files = [path for path in iter_files(root, ("*",), use_git=use_git) if path.suffix in ("", ".sh", ".bash")]
    scripts, problems = facts_of_texts(files, lambda rel, text: list(_of_script(rel, text)), root, read=_script_text)
    return [finding for _, own in scripts for finding in own], text_scan_result(root, (rel for rel, _ in scripts), problems)


def find_blind_greps(root: Union[str, Path], *, use_git: Optional[bool] = None) -> list[Finding]:
    """Every guard in a shell script under *root* that reads "grep could not look" as "nothing found"."""
    return _scan(Path(root), use_git)[0]


def assert_guard_greps_tell_an_error(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    use_git: Optional[bool] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
) -> None:
    """Fail on a guard whose ``grep`` passes when it could not read what it guards."""
    findings, scan = _scan(Path(root), use_git)
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="look at the exit code of grep: 1 is no match, 2 is an error",
    )
