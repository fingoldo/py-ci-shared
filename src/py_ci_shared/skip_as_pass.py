"""A script that prints SKIPPED and then exits 0 reports a pass. Opt-in ratchet over ``tool/``, ``tools/``, ``scripts/``, ``.githooks/`` and ``.github/``.

A guard that cannot run here (a missing tool, an absent credential, a platform it does not cover) should fail or exit
non-zero with its reason. Printing ``SKIPPED`` and exiting 0 lets the check go green while nothing was checked, and CI
shows the same green as a real pass. The rule is structural, not the word alone: a line that prints ``SKIPPED``
(``echo``, ``printf``, ``print``) is a finding when the same block also exits 0. In shell the block ends at ``fi``,
``esac``, ``done``, ``else``/``elif``, a closing ``}`` or the next function header; in Python it ends where the indentation
drops below the print. A ``return``, ``raise`` or non-zero exit ends the block first, so ``echo SKIPPED; exit 1`` and
``echo SKIPPED`` followed by ``fi`` and then ``exit 0`` are not findings.

Why a ratchet: a repo that already has such a script cannot adopt the rule without rewriting it first. The baseline
lists the existing ones, each with a note saying what the skip is and why it is acceptable. Only a NEW skip-as-pass fails.

Enable it in the consumer's ``pyproject.toml`` (it is NOT in the default set; a repo must name it)::

    [tool.py_ci_shared]
    enable = ["skip_as_pass"]

Record the existing findings once, by hand, in ``tool/meta/baselines/skip_as_pass.json``::

    {"accepted": {"tool/run_x.sh: echo \\"SKIPPED: no docker\\"": "docker is optional here; the report says so"}}

The key is ``<repo-relative path>: <normalized line text>``. Every entry needs a note. A ``*_dir`` keyword
(``baseline_dir``) is resolved against the repo root.

A second kind of finding (:func:`find_failures_answered_with_a_warning`) is a check whose failure is only printed::

    if timeout 300 flutter test test/live --platform chrome; then echo OK; else echo "WARNING: did NOT run"; fi

The script goes on and ends 0, so "the tests failed" and "there is no browser" look the same, and both look like a pass. It is a
finding when the condition itself runs a checker (``flutter test``, ``dart analyze``, ``pytest``, a script called ``check*``, ...), the
branch of success starts nothing more, and the branch of failure holds nothing but ``echo`` and ``printf``: no ``exit``, no
``return``, no variable that remembers it. In the last gate before a push or a release (``pre-push``, ``release-check*``) the same
holds for a question whether the tool is there (``command -v ruff``), because no later gate repeats the check.

Shell is read by the block parser in :mod:`py_ci_shared._shell_blocks` (bodies of ``if``/``case``/loops/groups/functions, heredocs and
quotes), and a workflow's ``run:`` steps are separate scripts, so a ``SKIPPED`` in one step is never paired with the ``exit 0`` of the next.
A ``SKIPPED`` printed unconditionally at the top level of a script that already ran real commands is a progress message about an optional
step, not a guard that checked nothing: ``pytest; echo "SKIPPED stale cache"; exit 0`` is not a finding, while ``echo SKIPPED; exit 0``
as the first command, or a print inside an ``if``/``||`` guard, is (audit 41-F12).

Approximation: a ``SKIPPED`` printed by a helper that another file
exits from is not seen; a Python block whose exit sits at a shallower indent (after the ``if`` that holds the print) is
not seen either, by design of "same block".
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

from ._core.source import indent_width, text_lines
from ._shell_blocks import TOP_LEVEL, Statement, _Lexer, logical_lines, parse_shell, workflow_run_scripts
from ._text_ratchet import DEFAULT_BASELINE_DIR, enforce_findings, normalize_line, record_finding, require_text_floor, text_facts_scan

__all__ = ["TOOLING_DIRS", "find_failures_answered_with_a_warning", "find_skip_as_pass", "assert_no_new_skip_as_pass"]

#: Top-level directories whose scripts are guards.
TOOLING_DIRS = ("tool", "tools", "scripts", ".githooks", ".github")

# The printed message begins with the status word: a warning that merely contains "skipped" is not a skip marker.
_PRINTS_SKIPPED = re.compile(r"\b(?:echo|printf|print|puts|Write-Host|Write-Output)\b\s*\(?\s*(?:-[a-zA-Z]+\s+)?[\"']?(?i:skip(?:ped|ping|s)?)\b")
# Zero by status: an explicit 0, or none at all (a bare `exit` returns the last command's status, `sys.exit()` and `SystemExit(None)` are 0).
_EXIT_ZERO = re.compile(
    r"(?<![\w.])(?:exit\s+0(?![\w.])|exit(?=\s*(?:;|&|\||#|$))|(?:sys\.)?(?:exit|quit)\(\s*(?:0|None)?\s*\)|raise\s+SystemExit(?:\(\s*(?:0|None)?\s*\))?(?![\w.(]))"
)
_PY_BLOCK_END = re.compile(r"^\s*(?:return|raise|continue|break)\b")
_SH_STOP = re.compile(r"^\s*(?:return|exit)\b")
# Commands that prepare or probe and check nothing: a script that only ran these before printing SKIPPED has checked nothing.
_PREAMBLE = frozenset(
    "set export unset local readonly declare typeset cd pushd popd source . trap shopt umask echo printf print puts true false : test [ [[ "
    "command which type hash exit return read shift getopts alias mkdir Write-Host Write-Output".split()
)


def _checks_ran_before(statements: "list[Statement]", index: int) -> bool:
    """True when an earlier statement of the script that is not a function definition ran a real command (audit 41-F12)."""
    return any(s.head not in _PREAMBLE and s.head != "" and not s.in_function for s in statements[:index])


def _statement_exits_zero(statements: "list[Statement]", index: int) -> bool:
    """The SKIPPED print at *index* is followed, in the same block, by an exit 0 before any return or other exit."""
    me = statements[index]
    if _EXIT_ZERO.search(me.text):
        return True
    for later in statements[index + 1 :]:
        if later.block != me.block:
            continue
        if _EXIT_ZERO.search(later.text):
            return True
        if _SH_STOP.match(later.text):
            return False
    return False


def _shell_skip_lines(statements: "list[Statement]") -> "list[Statement]":
    """The statements that print SKIPPED and then exit 0 in their block. A print at the top level of a script that already ran real
    commands is a progress message about an optional step, not a guard that checked nothing."""
    hits = []
    for index, st in enumerate(statements):
        if not _PRINTS_SKIPPED.search(st.text) or not _statement_exits_zero(statements, index):
            continue
        if st.block == TOP_LEVEL and not st.conditional and _checks_ran_before(statements, index):
            continue
        hits.append(st)
    return hits


def _python_block_exits_zero(lines: list[str], index: int) -> bool:
    if _EXIT_ZERO.search(lines[index]):
        return True
    depth = indent_width(lines[index])
    for line in lines[index + 1 :]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if indent_width(line) < depth:
            return False
        if _EXIT_ZERO.search(line):
            return True
        if indent_width(line) == depth and _PY_BLOCK_END.match(line):
            return False
    return False


# A backslash at a line end is joined onto the next line by the shell lexer, so a word split across it is one statement's text.
_LINE_CONTINUATION = re.compile(r"\\(?:\r\n|\n|\r)")


def _may_print_skipped(lines: "list[str]") -> bool:
    """False only when no statement of *lines* can match :data:`_PRINTS_SKIPPED`: the lexer's statement text is the raw text with
    line continuations removed, and the match is case-insensitive, so ``casefold`` (which also folds the long s and the Kelvin sign that
    ``(?i)`` matches) is the exact test."""
    return "skip" in _LINE_CONTINUATION.sub("", "\n".join(lines)).casefold()


def _scan_script(rel: str, lines: "list[str]", offset: int, python: bool, found: dict[str, str]) -> None:
    if python:
        for index, line in enumerate(lines):
            if _PRINTS_SKIPPED.search(line) and _python_block_exits_zero(lines, index):
                _record(rel, line, offset + index, found)
        return
    if not _may_print_skipped(lines):
        return  # no statement can match _PRINTS_SKIPPED, so the (slow) lexer has nothing to find
    for st in _shell_skip_lines(parse_shell(lines)):
        _record(rel, lines[st.line], offset + st.line, found)


def _record(rel: str, line: str, index: int, found: dict[str, str]) -> None:
    record_finding(found, f"{rel}: {normalize_line(line)}", f"line {index + 1} prints SKIPPED and its block exits 0, which reads as a pass")


def _skip_lines(rel: str, text: str, found: dict[str, str]) -> None:
    if rel.endswith((".yml", ".yaml")):
        for script in workflow_run_scripts(text):
            _scan_script(rel, script.lines, script.first_line, script.shell.startswith("python"), found)
        return
    _scan_script(rel, text_lines(text), 0, rel.endswith(".py"), found)


@dataclass
class _If:
    """One ``if`` of a shell script: the commands of its condition and of its two branches, inner blocks included."""

    line: int
    part: str = "if"
    commands: "dict[str, list[list[str]]]" = field(default_factory=lambda: {"if": [], "then": [], "else": []})
    chained: bool = False  # it has an elif


_OPENS = frozenset({"while", "until", "for", "case", "{"})
_CLOSES = frozenset({"done", "esac", "}"})
_OTHER_WORDS = frozenset({"do"})


class _IfWalk:
    def __init__(self) -> None:
        self.open: "list[Optional[_If]]" = []
        self.found: "list[_If]" = []

    def _keyword(self, word: str, line: int) -> bool:
        top = self.open[-1] if self.open else None
        if word == "if" or word in _OPENS:
            self.open.append(_If(line) if word == "if" else None)
        elif word == "fi" or word in _CLOSES:
            if self.open:
                self.open.pop()
            if word == "fi" and top is not None:
                self.found.append(top)
        elif word in ("then", "else", "elif") and top is not None:
            top.chained = top.chained or word == "elif"
            top.part = word if word != "elif" else "if"
        else:
            return word in _OTHER_WORDS
        return True

    def command(self, words: "list[str]", line: int) -> None:
        while words and self._keyword(words[0], line):
            words = words[1:]
        if words:
            for block in self.open:
                if block is not None:
                    block.commands[block.part].append(words)


def _if_blocks(lines: "list[str]") -> "list[_If]":
    walk = _IfWalk()
    for start, text in logical_lines(lines):
        words: "list[str]" = []
        for kind, value in [*_Lexer(text).run(), ("sep", "\n")]:
            if kind == "word":
                words.append(value)
            else:
                walk.command(words, start)
                words = []
    return walk.found


_ASSIGNS = re.compile(r"[A-Za-z_]\w*\+?=")
_RUNNERS = frozenset({"sh", "bash", "exec", "command", "time", "uvx", "npx", "nice"})
_CHECK_WORDS = {"flutter": ("test", "analyze", "build"), "dart": ("test", "analyze", "format", "run"), "npm": ("test", "run"), "cargo": ("test", "clippy")}
_CHECK_MODULES = frozenset({"pytest", "ruff", "mypy", "black", "unittest"})
_ASKS_ONLY = frozenset({"--version", "--help", "-V"})
_LAST_GATE = re.compile(r"(?:pre-push|release-check)")


def _without_prefix(words: "list[str]") -> "list[str]":
    """The command behind variables, ``env -u NAME``, ``timeout 300`` and a shell that starts it."""
    while words:
        head = words[0]
        if _ASSIGNS.match(head) or head in _RUNNERS or head == "!":
            words = words[1:]
        elif head in ("env", "timeout"):
            words = words[1:]
            while words and (words[0].startswith("-") or _ASSIGNS.match(words[0]) or re.fullmatch(r"\d+[smh]?", words[0])):
                words = words[2:] if words[0] in ("-u", "-k", "-s") else words[1:]
        else:
            break
    return words


def _is_checker(words: "list[str]") -> bool:
    words = _without_prefix(words)
    if not words or _ASKS_ONLY & set(words):
        return False
    head, rest = posixpath.basename(words[0].strip("\"'")), words[1:]
    if head in _CHECK_WORDS:
        return bool(rest) and rest[0] in _CHECK_WORDS[head]
    if re.fullmatch(r"python[\d.]*|py", head):
        return (rest[:1] == ["-m"] and rest[1:2] != [] and rest[1] in _CHECK_MODULES) or any(w.strip("\"'").endswith(".py") for w in rest)
    return head in _CHECK_MODULES or re.match(r"(?:check|test|verify)[-_.\w]*\.(?:sh|py)$", head) is not None


def _is_question(words: "list[str]") -> bool:
    return bool(_ASKS_ONLY & set(words)) or words[0] in ("which", "hash", "type") or words[:2] == ["command", "-v"]


def _only_prints(commands: "list[list[str]]") -> bool:
    return bool(commands) and all(words[0] in ("echo", "printf", ":", "true") for words in commands)


def _swallows(block: _If, last_gate: bool) -> bool:
    condition = block.commands["if"]
    if block.chained or not condition:
        return False
    turned = condition[0][0] == "!"
    success, failure = (block.commands["else"], block.commands["then"]) if turned else (block.commands["then"], block.commands["else"])
    if not _only_prints(failure):
        return False
    if any(_is_checker(words) for words in condition):
        return not success or _only_prints(success)
    return last_gate and any(_is_question(words) for words in condition)


def find_failures_answered_with_a_warning(root: Union[str, Path]) -> dict[str, str]:
    """``{key: description}`` for every shell check under :data:`TOOLING_DIRS` whose failure is printed and then forgotten."""
    return _joined(facts for _, facts in text_facts_scan(root, ("*",), _warnings_of, under=TOOLING_DIRS)[0])


def _joined(findings: "Iterable[dict[str, str]]") -> "dict[str, str]":
    """The findings of all files: each key begins with the path of its file, so no two files have one in common."""
    return {key: text for of_file in findings for key, text in of_file.items()}


def _warnings_of(rel: str, content: str) -> "dict[str, str]":
    if rel.endswith((".yml", ".yaml")):
        scripts = [(s.first_line, s.lines) for s in workflow_run_scripts(content) if not s.shell.startswith("python")]
    elif rel.endswith((".sh", ".bash")) or re.match(r"#!.*\b(?:ba|da|k|z)?sh\b", content):
        scripts = [(0, text_lines(content))]
    else:
        return {}
    found: "dict[str, str]" = {}
    last_gate = _LAST_GATE.match(posixpath.basename(rel)) is not None
    for offset, lines in scripts:
        for block in _if_blocks(lines):
            if _swallows(block, last_gate):
                text = f"line {offset + block.line + 1} answers the failure of a check with a printed line only, and the script goes on"
                record_finding(found, f"{rel}: {normalize_line(lines[block.line])}", text)
    return found


def _skips_of(rel: str, text: str) -> "dict[str, str]":
    found: "dict[str, str]" = {}
    _skip_lines(rel, text, found)
    return found


def find_skip_as_pass(root: Union[str, Path], *, min_files: int = 1) -> dict[str, str]:
    """``{key: description}`` for every SKIPPED-then-exit-0 block under :data:`TOOLING_DIRS` of *root*.

    Raises ``CorpusError`` when fewer than *min_files* files lie under those directories (see :func:`require_text_floor`)."""
    return _found(root, _skips_of, min_files)


def _found(root: Union[str, Path], facts_of: "Callable[[str, str], dict[str, str]]", min_files: int) -> dict[str, str]:
    files, unreadable = text_facts_scan(root, ("*",), facts_of, under=TOOLING_DIRS)
    # Unreadable files are in the corpus too (they come back as findings): they count toward the floor.
    require_text_floor("skip_as_pass", len(files) + len(unreadable), min_files=min_files, root=root)
    return {**unreadable, **_joined(facts for _, facts in files)}


def _all_of(rel: str, text: str) -> "dict[str, str]":
    return {**_skips_of(rel, text), **_warnings_of(rel, text)}


def assert_no_new_skip_as_pass(repo_root: Union[str, Path], *, baseline_dir: Optional[str] = None, min_files: int = 1) -> None:
    """Fail on a SKIPPED-then-exit-0 block, or a check whose failure is only printed, that the baseline does not accept
    (``tool/meta/baselines/skip_as_pass.json``)."""
    enforce_findings(
        "skip_as_pass",
        _found(repo_root, _all_of, min_files),
        repo_root=repo_root,
        baseline_dir=baseline_dir or DEFAULT_BASELINE_DIR,
        label="skip_as_pass",
        guidance="A guard that prints SKIPPED and exits 0 passes with nothing checked. Exit non-zero with the reason, or accept it with a note.",
    )
