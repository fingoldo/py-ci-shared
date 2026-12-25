"""A small shell block parser, the ``run:`` script extractor of GitHub workflow files, and the reader of a key beside another key in them.

Gates that ask "does this block of a shell script end in ``exit 0``" used to match each line against a regex and stop at the first
``fi``/``done``/``}`` they met, which cannot tell which block a line is in and cannot tell a ``run: |`` step from the step after it (audit 41-F12).
This module reads a script into :class:`Statement` records, each with the id of the BODY it sits in, so "same block" is an equality test:

* ``if``/``elif``/``else``/``fi``, ``for``/``while``/``until`` ... ``do``/``done``, ``case`` ... ``in`` ... ``;;`` ... ``esac``,
  ``{ ... }`` groups, ``( ... )`` subshells and function bodies each open a body; a condition (the words between ``if`` and ``then``) belongs to
  the body that encloses the ``if``;
* a command list is split at ``;``, ``&&``, ``||``, ``|``, ``&`` and newlines outside quotes, ``$(...)``, backticks and heredoc bodies;
  a statement that follows ``&&`` or ``||`` is marked ``conditional``;
* a backslash newline, a newline inside an open quote and one inside ``NAME=( ... )`` join the physical lines; ``#`` comments are dropped;
* a command also knows its raw words, the body of its heredoc, the function, the bodies and the subshells around it, and whether the script goes on
  when it fails.

Approximation: this is a lexer for the shapes guard scripts use, not a POSIX shell; ``eval``, ``source``d helpers and aliases are not followed.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Optional

from ._core.shared_helpers import shell_tokens
from ._core.source import indent_width

__all__ = [
    "YAML_KEY",
    "Script",
    "Statement",
    "block_body",
    "git_calls",
    "parse_shell",
    "same_mapping",
    "shell_commands",
    "unquoted",
    "value_beside",
    "workflow_run_scripts",
]

TOP_LEVEL = 0


@dataclass(frozen=True)
class Statement:
    """One simple command: its first physical line (0-based in the script), its text, the body it sits in, and where it can run."""

    line: int
    text: str
    block: int
    conditional: bool
    in_function: bool
    #: the words of ``text`` as they are written: quotes, ``$(...)`` and backslashes included
    words: "tuple[str, ...]" = ()
    #: the text that ``<<EOF`` feeds to the command
    heredoc: str = ""
    #: every body around the command, outermost first; its own ``block`` is the last one, and ``TOP_LEVEL`` is not among them
    within: "tuple[int, ...]" = ()
    #: those of ``within`` that are a ``( ... )`` subshell, whose ``cd`` and assignments end with it
    subshells: "tuple[int, ...]" = ()
    #: the innermost function whose body holds the command
    function: str = ""
    #: the script goes on when the command fails: it is a condition, stands behind ``!`` or in front of ``||``
    handled: bool = False

    @property
    def head(self) -> str:
        """The command word, past ``!`` and leading ``NAME=value`` assignments (``""`` for a pure assignment)."""
        for word in self.text.split():
            if word == "!" or re.match(r"^[A-Za-z_]\w*=", word):
                continue
            return word
        return ""


@dataclass(frozen=True)
class Script:
    """A shell (or python) script found inside a file: *first_line* is the 0-based file line of ``lines[0]``."""

    first_line: int
    lines: "list[str]"
    shell: str = "bash"


# ---------------------------------------------------------------------------------------------------------------------------------------------
# lexer
# ---------------------------------------------------------------------------------------------------------------------------------------------


class _Lexer:
    """Words and separators of one logical line. Quotes, ``$(...)``, backticks and ``((...))`` stay inside their word."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.i = 0
        self.cur: "list[str]" = []
        self.par = 0
        self.tokens: "list[tuple[str, str]]" = []

    def flush(self) -> None:
        if self.cur:
            self.tokens.append(("word", "".join(self.cur)))
            self.cur = []

    def sep(self, value: str) -> None:
        self.flush()
        self.tokens.append(("sep", value))

    def run(self) -> "list[tuple[str, str]]":
        while self.i < len(self.text):
            self.i = self.step()
        self.flush()
        return self.tokens

    def step(self) -> int:
        text, i = self.text, self.i
        c = text[i]
        if self.par > 0:
            return self.in_substitution(c)
        if c in "'\"":
            return self.quoted(c)
        if c == "\\":
            self.cur.append(text[i : i + 2])
            return i + 2
        if text.startswith(("$(", "${"), i):
            return self.expansion()
        if c == "`":
            end = text.find("`", i + 1)
            end = len(text) - 1 if end < 0 else end
            self.cur.append(text[i : end + 1])
            return end + 1
        if c == "#" and not self.cur:
            end = text.find("\n", i)
            return len(text) if end < 0 else end
        if c.isspace():
            self.flush()
            if c == "\n":
                self.sep("\n")
            return i + 1
        if c in ";&|()":
            return self.operator(c)
        self.cur.append(c)
        return i + 1

    def expansion(self) -> int:
        """``${NAME:-a b}`` and the ``${{ a || b }}`` of a workflow are one word, white space and operators included."""
        text, i = self.text, self.i
        if text[i + 1] == "(":
            self.cur.append("$(")
            self.par = 1
            return i + 2
        end = brace_end(text, i + 1)
        end = end if end <= len(text) else i + 2
        self.cur.append(text[i:end])
        return end

    def quoted(self, quote: str) -> int:
        end = quote_end(self.text, self.i, quote)
        self.cur.append(self.text[self.i : end])
        return end

    def in_substitution(self, c: str) -> int:
        if c in "'\"":
            return self.quoted(c)
        self.cur.append(c)
        if c == "(":
            self.par += 1
        elif c == ")":
            self.par -= 1
        return self.i + 1

    def operator(self, c: str) -> int:
        text, i = self.text, self.i
        two = text[i : i + 2]
        if c in "();":
            return self.group_or_semicolon(c, two)
        redirect = bool(self.cur) and self.cur[-1].endswith(">")
        if two in ("&&", "||"):
            self.sep(two)
            return i + 2
        if redirect or (c == "&" and text[i + 1 : i + 2] == ">"):
            self.cur.append(c)
            return i + 1
        self.sep(c)
        return i + 1

    def group_or_semicolon(self, c: str, two: str) -> int:
        i = self.i
        if c == ";":
            self.sep(two if two == ";;" else ";")
            return i + (2 if two == ";;" else 1)
        if c == ")":
            self.sep(")")
            return i + 1
        if two == "()" and not self.cur and self.tokens and self.tokens[-1][0] == "word":  # name () { ...; }
            self.tokens.append(("word", two))
            return i + 2
        if two == "((" or (self.cur and self.cur[-1] in ("<", ">")):
            self.cur.append(two if two == "((" else "(")
            self.par = 2 if two == "((" else 1
            return i + len(self.cur[-1])
        if self.cur:
            self.cur.append("()" if two == "()" else "(")
            return i + (2 if two == "()" else 1)
        self.sep("(")
        return i + 1


def substitution_end(text: str, start: int) -> int:
    """The index behind the ``)`` that closes the ``$(`` or ``<(`` at *start*, past every quote and nested bracket (the end of *text* when it is open)."""
    depth, i = 0, start + 1
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 1
        elif c in "'\"":
            i = quote_end(text, i, c) - 1
        elif c in "()":
            depth += 1 if c == "(" else -1
            if depth == 0:
                return i + 1
        i += 1
    return len(text)


def brace_end(text: str, start: int) -> int:
    """The index behind the ``}`` that closes the ``{`` at *start*, past quotes and nested braces; one more than the length of *text* when none does."""
    depth, i = 0, start
    while i < len(text):
        c = text[i]
        if c in "'\"":
            i = quote_end(text, i, c)
            continue
        depth += {"{": 1, "}": -1}.get(c, 0)
        i += 2 if c == "\\" else 1
        if depth == 0:
            return i
    return len(text) + 1


def quote_end(text: str, start: int, quote: str) -> int:
    """The index behind the quote that closes the one at *start*; a ``$(...)`` inside double quotes has quotes of its own."""
    escapes = quote == '"' or text[max(start - 1, 0) : start] == "$"  # "..." and $'...'
    i = start + 1
    while i < len(text) and text[i] != quote:
        if quote == '"' and text.startswith("$(", i):
            i = substitution_end(text, i)
        else:
            i += 2 if escapes and text[i] == "\\" else 1
    return min(i, len(text)) + 1


_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:\"([^\"]+)\"|'([^']+)'|\\?([^\s;&|<>()'\"`\\]+))")
_MARKS = re.compile(r"""[\\'"$#<()]""")
_ARRAY = re.compile(r"(?:^|[\s;&|(])\w+\+?=$")
_QUOTES = ("'", '"', "$'")


class _Reader:
    """Reads a script line by line and knows what is open: a quote, a ``$(...)`` with quotes and comments of its own, the brackets of an array."""

    def __init__(self) -> None:
        self.open: "list[str]" = []  # one of _QUOTES, "(" for a substitution, "[" for an array
        self.heredocs: "list[tuple[str, bool]]" = []  # their delimiters and whether tabs go; the bodies follow behind the line

    def line(self, text: str, before: str = "") -> "tuple[str, bool]":
        """*text* without its comment, and whether a backslash at its end continues it. *before* is the character that it continues."""
        i = 0
        while True:
            mark = _MARKS.search(text, i)
            if mark is None:
                return text, False
            i = mark.start()
            quote = self.open[-1] if self.open and self.open[-1] in _QUOTES else ""
            if text[i] == "\\" and quote != "'":
                if i + 1 == len(text):
                    return text[:i], True
                i += 2
            elif text[i] == "#" and not quote and (text[i - 1] if i else before or " ") in " \t;&|()<>":
                return text[:i], False
            elif quote:
                i = self._quoted(text, i, quote)
            else:
                i = self._bare(text, i)

    def _quoted(self, text: str, i: int, quote: str) -> int:
        if text[i] == quote[-1]:
            self.open.pop()
        elif quote == '"' and text.startswith("$(", i):
            return self._substitution(text, i)
        return i + 1

    def _bare(self, text: str, i: int) -> int:
        c = text[i]
        if c in "'\"":
            self.open.append("$'" if c == "'" and text[max(i - 1, 0) : i] == "$" else c)
        elif text.startswith(("$(", "<("), i):
            return self._substitution(text, i)
        elif c == "<":
            return self._redirection(text, i)
        elif c == "(" and self.open:
            self.open.append("(")
        elif c == "(" and _ARRAY.search(text[max(i - 80, 0) : i]):
            self.open.append("[")
        elif c == ")" and self.open:
            self.open.pop()
        return i + 1

    def _substitution(self, text: str, i: int) -> int:
        if text.startswith("$((", i):  # arithmetic: a << b opens no heredoc
            return substitution_end(text, i)
        self.open.append("(")
        return i + 2

    def _redirection(self, text: str, i: int) -> int:
        if text.startswith("<<<", i):
            return i + 3
        heredoc = _HEREDOC.match(text, i)
        if heredoc is None:
            return i + 1
        self.heredocs.append((heredoc.group(2) or heredoc.group(3) or heredoc.group(4), heredoc.group(1) == "-"))
        return heredoc.end()

    def joint(self) -> str:
        """What stands for the end of the line when something is open that goes on behind it, "" when nothing is."""
        return "\n" if any(one in _QUOTES for one in self.open) else " " if "[" in self.open else ""


def _heredoc_count(text: str) -> int:
    return sum(text[max(m.start() - 1, 0) : m.start()] != "<" for m in _HEREDOC.finditer(text))


def logical_lines(lines: "list[str]") -> Iterator[tuple[int, str]]:
    """``(first physical index, text)`` per logical line: continuations, open quotes and arrays joined, comments and heredoc bodies left out."""
    for start, text, _ in _lines_and_heredocs(lines):
        yield start, text


def _lines_and_heredocs(lines: "list[str]") -> "Iterator[tuple[int, str, list[str]]]":
    """:func:`logical_lines` with the bodies of the heredocs that each line opens."""
    i = 0
    while i < len(lines):
        start, reader, before = i, _Reader(), ""
        parts: "list[str]" = []  # joined once: a quote left open over a long file joins every line behind it
        bodies: "list[str]" = []
        while i < len(lines):
            code, continued = reader.line(lines[i], before)
            i += 1
            parts.append(code)
            before = code[-1:] or before if continued else ""
            if continued:
                continue
            for delim, strip_tabs in reader.heredocs:  # their bodies stand right behind this line, also when the command goes on behind them
                first = i
                while i < len(lines) and (lines[i].lstrip("\t") if strip_tabs else lines[i]).rstrip() != delim:
                    i += 1
                bodies.append("\n".join(line.lstrip("\t") if strip_tabs else line for line in lines[first:i]))
                i += 1
            reader.heredocs.clear()
            if i == len(lines) or not reader.joint():
                break
            parts.append(reader.joint())
        yield start, "".join(parts), bodies


# ---------------------------------------------------------------------------------------------------------------------------------------------
# block builder
# ---------------------------------------------------------------------------------------------------------------------------------------------


@dataclass
class _Frame:
    kind: str
    body: Optional[int] = None
    func: str = ""  # the name of the function whose body this is
    first: int = 0  # the first statement of the command list that this body stands in


_OPENS_WITH_CONDITION = frozenset({"if", "while", "until"})
_CLOSERS = frozenset({"fi", "done", "}"})


class _Builder:
    def __init__(self) -> None:
        self.stack: "list[_Frame]" = []
        self.statements: "list[Statement]" = []
        self.next_block = 1
        self.pending_func = ""
        self.first = 0  # the first statement of the present ``a && b || c`` list
        self.heredocs: "list[str]" = []  # bodies of the present line that no command has taken yet

    def new_body(self) -> int:
        self.next_block += 1
        return self.next_block - 1

    def current_block(self) -> int:
        for frame in reversed(self.stack):
            if frame.body is not None:
                return frame.body
        return TOP_LEVEL

    def push(self, kind: str, body: bool = False) -> None:
        func = self.pending_func if kind in ("brace", "sub") else ""
        self.pending_func = "" if func else self.pending_func
        self.stack.append(_Frame(kind, self.new_body() if body else None, func, self.first))

    def pop(self) -> str:
        """Leave the innermost body; its kind, "" when none is open."""
        if not self.stack:
            return ""
        frame = self.stack.pop()
        self.first = frame.first
        return frame.kind

    def pop_through(self, kind: str) -> None:
        while self.stack and self.pop() != kind:
            pass

    def separated(self, sep: str) -> None:
        """A command ended with *sep*: the failure of what stands in front of ``||`` is handled, and ``;`` begins a new list."""
        if sep == "||":
            self.statements[self.first :] = [replace(statement, handled=True) for statement in self.statements[self.first :]]
        elif sep not in ("&&", "|", ")"):
            self.first = len(self.statements)

    def keyword(self, words: "list[str]") -> "Optional[list[str]]":
        """Apply the structural keyword at the head of *words*; the words left, or None when the head is no keyword."""
        head, rest = words[0], words[1:]
        if head in _OPENS_WITH_CONDITION:
            self.push(head)
        elif head in ("then", "do", "else"):
            self.set_body()
        elif head == "elif":
            self.set_body(clear=True)
        elif head == "esac":
            self.pop_through("case")  # the last clause may have no ;;
        elif head in _CLOSERS:
            self.pop()
        elif head in ("for", "select"):
            self.push("loop")
            return []
        elif head == "case":
            self.push("case")
            return rest[rest.index("in") + 1 :] if "in" in rest else []
        elif head == "{":
            self.push("brace", body=True)
        else:
            return self.function_header(words)
        return rest

    def function_header(self, words: "list[str]") -> "Optional[list[str]]":
        head = words[0]
        if head == "function" and len(words) > 1:
            self.pending_func = words[1].removesuffix("()")
            return words[3:] if words[2:3] == ["()"] else words[2:]
        if head.endswith("()") and len(head) > 2 and "=" not in head:  # NAME=() is an empty array
            self.pending_func = head[:-2]
            return words[1:]
        if words[1:2] == ["()"]:
            self.pending_func = head
            return words[2:]
        return None

    def set_body(self, clear: bool = False) -> None:
        if self.stack:
            self.stack[-1].body = None if clear else self.new_body()

    def emit(self, line: int, words: "list[str]", conditional: bool) -> None:
        if not words:
            return
        function = next((f.func for f in reversed(self.stack) if f.func), "")
        handled = words[0] == "!" or any(f.kind in _OPENS_WITH_CONDITION and f.body is None for f in self.stack)
        text = " ".join(words)
        opened = _heredoc_count(text)
        fed, self.heredocs = self.heredocs[:opened], self.heredocs[opened:]
        within = tuple(f.body for f in self.stack if f.body is not None)
        subshells = tuple(f.body for f in self.stack if f.body is not None and f.kind == "sub")
        heredoc = fed[-1] if fed else ""
        self.statements.append(
            Statement(line, text, self.current_block(), conditional, bool(function), tuple(words), heredoc, within, subshells, function, handled)
        )

    def segment(self, line: int, words: "list[str]", sep: str, conditional: bool) -> None:
        while words:
            if self.stack and self.stack[-1].kind == "case":
                self.case_pattern(words, sep)
                return
            rest = self.keyword(words)
            if rest is None:
                break
            words = rest
        else:
            words = []
        if self.stack and self.stack[-1].kind == "case":
            self.case_pattern(words, sep)
            return
        if words == ["}"] or words == [")"]:
            return
        closes = words[-1:] == ["}"] and bool(self.stack) and self.stack[-1].kind == "brace"  # PowerShell: `if (...) { command }`
        self.emit(line, words[:-1] if closes else words, conditional)
        if closes:
            self.pop()

    def case_pattern(self, words: "list[str]", sep: str) -> None:
        if words and words[0] == "esac":
            self.pop_through("case")
        elif sep == ")":
            self.push("clause", body=True)


def _close_after(builder: _Builder, sep: str) -> None:
    top = builder.stack[-1] if builder.stack else None
    if sep == ";;" and top is not None and top.kind == "clause":
        builder.pop()
    elif sep == ")" and top is not None and top.kind == "sub":
        builder.pop()
    elif sep == "(":
        builder.push("sub", body=True)


def parse_shell(lines: "list[str]") -> "list[Statement]":
    """The simple commands of a shell script in source order, each with the body it sits in (see the module docstring)."""
    builder = _Builder()
    for start, text, bodies in _lines_and_heredocs(lines):
        builder.heredocs = bodies
        words: "list[str]" = []
        conditional = False
        for kind, value in _Lexer(text).run():
            if kind == "word":
                words.append(value)
                continue
            if value == ")" and builder.stack and builder.stack[-1].kind == "sub" and not words:
                builder.pop()
            else:
                builder.segment(start, words, value, conditional)
                _close_after(builder, value)
            builder.separated(value)
            conditional = value in ("&&", "||")
            words = []
        builder.segment(start, words, "\n", conditional)
        if words:
            builder.separated("\n")
    return builder.statements


_TAKES_A_SCRIPT = re.compile(r"-[a-z]*c")
#: The global options of git whose value is the next word.
_GIT_VALUE_OPTIONS = frozenset({"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--config-env"})
_GIT = re.compile(r"(?:.*[/(`=])?git(?:\.exe)?")


def shell_commands(lines: "list[str]") -> "list[tuple[int, list[str]]]":
    """``(line, words)`` of every simple command of a script, the words without their quotes, whatever lines and quotes the command is written with.

    The script handed to ``bash -c "..."`` or ``eval "..."`` gives its commands too, on the line of the outer command."""
    out: "list[tuple[int, list[str]]]" = []
    for statement in parse_shell(lines):
        words = shell_tokens(statement.text)
        out.append((statement.line, words))
        for before, word in zip(words, words[1:]):
            if _TAKES_A_SCRIPT.fullmatch(before) or before == "eval":
                out.extend((statement.line, inner) for _, inner in shell_commands(word.split("\n")) if inner != [word])
    return out


def git_calls(words: "list[str]") -> "Iterator[tuple[str, list[str]]]":
    """``(subcommand, its arguments)`` for each ``git`` among *words*, global options left out: ``git -c a=b -C dir clone URL`` is ``("clone", ["URL"])``."""
    for at, word in enumerate(words):
        if not _GIT.fullmatch(word):
            continue
        rest = words[at + 1 :]
        while rest and rest[0].startswith("-"):
            rest = rest[2:] if rest[0] in _GIT_VALUE_OPTIONS else rest[1:]
        if rest:
            yield rest[0], rest[1:]


# ---------------------------------------------------------------------------------------------------------------------------------------------
# workflow run: scripts
# ---------------------------------------------------------------------------------------------------------------------------------------------

_RUN_KEY = re.compile(r"^(?P<indent>\s*)(?:-\s+)?run:[ \t]*(?P<value>.*?)\s*$")
#: A YAML key, after the dash when it is the first key of a list item, and the value behind it. A ``$`` starts an expression, which is no fixed value.
YAML_KEY = re.compile(r"^(?P<lead>[ \t]*(?:-[ \t]+)?)(?P<key>[\w-]+):[ \t]*['\"]?(?P<value>[^\s'\"#$]*)")
_SCALAR = re.compile(r"\$\{\{.*?\}\}|[^\s'\"#]+")


def unquoted(value: str) -> str:
    """A one-line YAML scalar without the quotes around it."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def block_body(lines: "list[str]", key_line: int, key_col: int) -> "tuple[int, list[str]]":
    """The body lines of the block scalar whose key sits at *key_line*/*key_col*, de-indented by their common indent."""
    end = key_line + 1
    while end < len(lines) and (not lines[end].strip() or indent_width(lines[end]) > key_col):
        end += 1
    while end > key_line + 1 and not lines[end - 1].strip():
        end -= 1
    body = lines[key_line + 1 : end]
    widths = [indent_width(x) for x in body if x.strip()]
    cut = min(widths) if widths else 0
    return key_line + 1, [x[cut:] if x.strip() else "" for x in body]


def same_mapping(lines: Sequence[str], index: int) -> Iterator[tuple[int, re.Match[str]]]:
    """``(line index, key match)`` of the other keys in the YAML mapping whose key is on line *index*, nearest first in each direction."""
    here = YAML_KEY.match(lines[index])
    if here is None:
        return
    column = len(here.group("lead"))
    for step in (1, -1):
        at = index
        first_of_item = "-" in here.group("lead")
        while not (step < 0 and first_of_item) and 0 <= at + step < len(lines):
            at += step
            text = lines[at].strip()
            if not text or text.startswith("#"):
                continue
            found = YAML_KEY.match(lines[at])
            outside = len(lines[at]) - len(lines[at].lstrip(" \t")) < column
            first_of_item = found is not None and "-" in found.group("lead") and len(found.group("lead")) == column
            if outside and not (step < 0 and first_of_item):
                break
            if found is not None and len(found.group("lead")) == column:
                yield at, found


def value_beside(lines: Sequence[str], index: int, key: str) -> Optional[str]:
    """The value of *key* in the YAML mapping whose key is on line *index* (0-based), such as the ``ref:`` of a ``repository:``; None without one.
    An expression (``${{ inputs.ref }}``) comes back as it is written."""
    values = (_SCALAR.match(lines[at], found.start("value")) for at, found in same_mapping(lines, index) if found["key"] == key)
    return next((value.group() for value in values if value), None)


def workflow_run_scripts(text: str) -> "list[Script]":
    """Every ``run:`` script of a workflow or composite-action file, one per step: inline values and ``|``/``>`` block scalars.

    A script keeps the file line of its first line, so a gate can report a position in the file; text outside ``run:`` values is not a script.
    """
    lines = text.splitlines()
    scripts: "list[Script]" = []
    i = 0
    while i < len(lines):
        m = _RUN_KEY.match(lines[i])
        if not m:
            i += 1
            continue
        col = len(lines[i]) - len(lines[i].lstrip()) + (2 if lines[i].lstrip().startswith("- ") else 0)
        value = m.group("value")
        shell = value_beside(lines, i, "shell") or "bash"
        if value[:1] in ("|", ">"):
            first, body = block_body(lines, i, col)
            scripts.append(Script(first, body, shell))
            i = first + len(body)
        else:
            if value:
                scripts.append(Script(i, [unquoted(value)], shell))
            i += 1
    return scripts
