"""A reviewer's opt-out comment, ``# <name>-ok: <reason>``, read by one rule for every gate.

* The marker opens a comment. ``# not thread-ok yet`` and ``# thread-okay?`` are prose. Several share a line as comments of their own:
  ``# noqa: S108  # tmp-path-ok: reason``.
* The reason is the review, so a marker without one (or with the ``<reason>`` of the message pasted as it stands) accepts nothing. Only a gate
  that documents its marker without a reason passes ``bare=True``.
* It stands on a line of the judged code or in the comment lines directly above it. The comment behind the previous statement belongs to
  that statement.
* Text inside a string literal is no comment.

The lines are those of ``ParsedFile.lines``, numbered from 1, or of any other text: YAML with ``#``, a kernel with ``comment="//"``.
"""

from __future__ import annotations

import ast
import functools
import re
import tokenize
from collections.abc import Iterator, Sequence
from typing import Optional

from .source import comment_tokens, parse_text

__all__ = ["has_marker", "marker_hint", "marker_reason", "marker_texts", "own_lines"]

#: What opens a comment, by the ``comment`` argument: ``//`` stands for both forms of C.
_OPENERS = {"#": ("#",), "//": ("//", "/*")}


def _name(marker: str) -> str:
    """The bare name of a marker that a gate spells ``thread-ok``, ``thread-ok:`` or ``# thread-ok:``."""
    return marker.strip("#/: ")


@functools.lru_cache(maxsize=512)
def _pattern(marker: str, comment: str) -> "re.Pattern[str]":
    """The marker at the start of a comment, whether a colon follows, and the reason: the text up to the next comment on the line (``#123`` is an
    issue number and ``C#`` a name, not a comment)."""
    opener, until = ("#[#:!]*", r"(?<!\w)#(?!\d)") if comment == "#" else (r"(?://|/\*)[/*!<]*", r"//|\*/")
    return re.compile(rf"{opener}[ \t]*{re.escape(_name(marker))}(?![\w-])[ \t]*(?P<colon>:?)(?P<reason>(?:(?!{until}).)*)")


@functools.lru_cache(maxsize=16)
def _python_comments(text: str) -> "Optional[dict[int, str]]":
    """Line number -> its comment for Python source; ``None`` for text that is not Python (a YAML or shell file)."""
    try:
        parse_text(text)
        return dict(comment_tokens(text, parses=True))
    except (SyntaxError, ValueError, tokenize.TokenError):  # best-effort: without a tokenizer for it, the quotes of the one line decide what is a comment
        return None


def _behind_the_quotes(line: str) -> str:
    """The trailing ``#`` comment of one line, ignoring a ``#`` inside a quoted string. When a quote is left open (an apostrophe in YAML
    prose) the first ``#`` is taken."""
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            return line[i:]
        i += 1
    return line[line.index("#") :] if quote and "#" in line else ""


_C_COMMENT = re.compile(r"//[^\n]*|/\*.*?(?:\*/|\Z)", re.DOTALL)


@functools.lru_cache(maxsize=16)
def _inside_c_comments(text: str) -> "dict[int, tuple[str, bool]]":
    """The lines that go on with a ``/* ... */`` begun above: number -> the comment on it, as if it began there, and whether nothing stands behind it."""
    out: "dict[int, tuple[str, bool]]" = {}
    for comment in _C_COMMENT.finditer(text):
        rows = comment.group().split("\n")
        if len(rows) == 1:
            continue
        first = text.count("\n", 0, comment.start()) + 1
        behind = text[comment.end() :].split("\n", 1)[0].strip()
        for i, row in enumerate(rows[1:], 1):
            out[first + i] = (f"/* {row.strip().lstrip('*')}" if row.strip() != "*/" else "", i < len(rows) - 1 or not behind)
    return out


def _comment(lines: Sequence[str], number: int, comment: str) -> str:
    """The comment on the 1-based line *number*, ``""`` without one."""
    line = lines[number - 1]
    if comment != "#":
        starts = [line.index(opener) for opener in _OPENERS[comment] if opener in line]
        above = _inside_c_comments("\n".join(lines)).get(number, ("", False))[0]
        return " ".join([above, line[min(starts) :] if starts else ""])
    known = _python_comments("\n".join(lines))
    return _behind_the_quotes(line) if known is None else known.get(number, "")


def _candidates(lines: Sequence[str], first: int, last: int, comment: str) -> Iterator[int]:
    """The line numbers whose comments speak for lines *first* to *last*: those lines, then the comment lines directly above them."""
    yield from range(max(first, 1), min(last, len(lines)) + 1)
    number = first - 1
    inside = _inside_c_comments("\n".join(lines)) if comment != "#" else {}
    while 0 < number <= len(lines) and (lines[number - 1].lstrip().startswith(_OPENERS[comment]) or inside.get(number, ("", False))[1]):
        yield number
        number -= 1


def _spelled(lines: Sequence[str], marker: str, first: int, last: Optional[int], comment: str) -> "Iterator[tuple[bool, str]]":
    """``(has a colon, reason)`` for each comment that opens with *marker* at one of the lines that count."""
    name = _name(marker)
    for number in _candidates(lines, first, first if last is None else last, comment):
        # Nearly every line fails the substring test, which spares it the tokenizer.
        if name in lines[number - 1]:
            for match in _pattern(marker, comment).finditer(_comment(lines, number, comment)):
                reason = match.group("reason").strip(" \t:-\u2013\u2014")
                yield bool(match.group("colon")), reason if re.search(r"\w", reason) and not re.fullmatch(r"<[^<>]*>", reason) else ""


def marker_reason(lines: Sequence[str], marker: str, first: int, last: Optional[int] = None, *, comment: str = "#") -> Optional[str]:
    """The reason in ``# <marker>: <reason>`` for the code on lines *first* to *last* (default: *first* alone).

    ``None`` when there is no such comment, ``""`` when it gives no reason (or no colon): the gate then reports the finding with
    :func:`marker_hint`. Of several markers the longest reason counts. *comment* says how the text opens a comment: ``#``, or ``//`` for C
    (``/* ... */`` too)."""
    return max((reason if colon else "" for colon, reason in _spelled(lines, marker, first, last, comment)), key=len, default=None)


def has_marker(lines: Sequence[str], marker: str, first: int, last: Optional[int] = None, *, comment: str = "#", bare: bool = False) -> bool:
    """Whether a reviewer accepted the code on lines *first* to *last*: a marker with a reason, or with ``bare=True`` the marker alone."""
    if bare:
        return any(True for _ in _spelled(lines, marker, first, last, comment))
    return bool(marker_reason(lines, marker, first, last, comment=comment))


def marker_texts(line: str, marker: str) -> "list[str]":
    """What each ``# <marker>: ...`` comment of one *line* says, for a marker with a grammar of its own (``audit-exempt: <check> -- <reason>``)."""
    if _name(marker) not in line:
        return []
    return [match.group("reason").strip() for match in _pattern(marker, "#").finditer(_behind_the_quotes(line)) if match.group("colon")]


def marker_hint(marker: str, reason: Optional[str], *, comment: str = "#") -> str:
    """The end of a finding's message: how to accept the finding or, for the ``""`` of :func:`marker_reason`, what its marker lacks."""
    if reason is None:
        return f"; or mark it `{comment} {_name(marker)}: <reason>`"
    return f"; the {comment} {_name(marker)} marker needs a reason after it: `{comment} {_name(marker)}: <reason>`"


def own_lines(node: ast.AST) -> "tuple[int, int]":
    """The first and the last line on which a marker speaks for *node*: all of an expression or a simple statement, but only the head of a block.

    The head of a definition starts at its first decorator and ends before its body. That of an ``except`` clause takes in the first line of
    the handler, where ``pass  # swallow-ok: <reason>`` has its comment."""
    line = int(getattr(node, "lineno", 1))
    first = min([line, *(decorator.lineno for decorator in getattr(node, "decorator_list", []))])
    body = getattr(node, "body", None)
    if not isinstance(body, list) or not body:
        return first, getattr(node, "end_lineno", None) or line
    return first, body[0].lineno if isinstance(node, ast.ExceptHandler) else max(line, body[0].lineno - 1)
