"""What the words of a shell command are once the shell has expanded them: quotes, variables, arrays, ``$(...)`` and redirections.

The gates that read the commands of a CI job take the raw words of :class:`~py_ci_shared._shell_blocks.Statement` and need the arguments a program
gets. A value that only the running job knows becomes a marker (:func:`unknown`): the rest of the argument stays readable, and a message can name what is
not known. A variable that is set in one branch of a script holds what every branch agrees on, and a marker otherwise.

Not expanded: ``{a,b}``, ``~`` and file name patterns, which are left as they are written, and ``${NAME#prefix}`` and its relatives, which are unknown.
A backslash before a letter or digit outside quotes is read as a path separator, because ``.venv\\Scripts\\python`` is what it stands in.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Callable, Optional, Union

from ._shell_blocks import TOP_LEVEL, brace_end, quote_end, substitution_end

#: What a variable holds: a text, the elements of an array, or None when only the running job knows.
Value = Union[str, "list[str]", None]

_MARKED = re.compile(r"\x00([^\x00]*)\x00")
_SPECIAL = re.compile(r"[\\'\"$`<>]")
_NAMED = re.compile(r"\$(?:env:)?(\d|[A-Za-z_]\w*|[@*#?!$-])")
_PARAMETER = re.compile(r"(?:env:)?(?P<asks>[!#]?)(?P<name>\w+|[@*])(?P<index>\[[^\]]*\])?(?P<rest>.*)", re.DOTALL)
_REDIRECTS = re.compile(r"<<<|<<-?|>>|>\||[<>]&|<>|[<>]")
_ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)(?:\[[^\]]*\])?(\+?)=(.*)", re.DOTALL)
_DECLARING = frozenset({"export", "local", "readonly", "declare", "typeset"})


def unknown(what: str) -> str:
    """A marker for a value that only the running job knows; *what* names it in messages."""
    return "\x00" + (re.sub(r"[^\w.$@()-]+", "_", what).strip("_") or "value") + "\x00"


def is_known(text: str) -> bool:
    """*text* holds no marker."""
    return "\x00" not in text


def shown(text: str) -> str:
    """*text* for a message: a marker is shown by its name."""
    return _MARKED.sub(r"\1", text)


def without_markers(text: str) -> str:
    """What is left of *text* when its unknown parts are taken out."""
    return _MARKED.sub("", text)


class Variables:
    """The variables of a script, each value with the body of the script that sets it."""

    def __init__(self, values: Optional[Mapping[str, Value]] = None) -> None:
        self._set: dict[str, list[tuple[int, Value]]] = {name: [(TOP_LEVEL, value)] for name, value in (values or {}).items()}

    def copy(self) -> Variables:
        other = Variables()
        other._set = {name: list(history) for name, history in self._set.items()}
        return other

    def set(self, name: str, value: Value, block: int = TOP_LEVEL) -> None:
        if block == TOP_LEVEL:
            self._set[name] = [(block, value)]
        else:
            self._set.setdefault(name, []).append((block, value))

    def value(self, name: str, within: Sequence[int] = ()) -> Value:
        """What *name* holds for a command inside the bodies *within*. Raises ``KeyError`` for a name that nothing sets."""
        possible: list[Value] = []
        certain = False
        for block, value in reversed(self._set[name]):
            possible.append(value)
            certain = block == TOP_LEVEL or block in within
            if certain:
                break
        lists = [value for value in possible if isinstance(value, list)]
        if len(lists) == len(possible):  # OVERRIDE=() above, OVERRIDE=(--override file) in an `if`
            elements: list[str] = []
            for value in reversed(lists):
                elements = value if value[: len(elements)] == elements else [*elements, *value]  # ARGS+=(-c file) holds what was there before
            return elements
        return possible[0] if certain and all(value == possible[0] for value in possible) else None


class _Fields:
    """The words that one raw word becomes: text is added to the open word, unquoted white space ends it."""

    def __init__(self) -> None:
        self.done: list[str] = []
        self.open: Optional[str] = None

    def add(self, text: str) -> None:
        self.open = (self.open or "") + text

    def end(self) -> list[str]:
        if self.open is not None:
            self.done.append(self.open)
            self.open = None
        return self.done

    def split(self, text: str) -> None:
        for n, part in enumerate(re.split(r"\s+", text)):
            if n:
                self.end()
            if part:
                self.add(part)

    def many(self, values: Sequence[str]) -> None:
        for n, value in enumerate(values):
            if n:
                self.end()
            self.add(value)


class WordReader:
    """Expands the words of one command. *output* runs the script inside a ``$(...)`` and returns its text, or a marker."""

    def __init__(self, variables: Variables, within: Sequence[int], output: Callable[[str], str], fixed: Optional[Mapping[str, Value]] = None) -> None:
        self.variables = variables
        self.within = within
        self.output = output
        self.fixed = fixed or {}  # what the shell or the runner sets: PWD, GITHUB_WORKSPACE

    def words(self, raw: Sequence[str]) -> list[str]:
        """The arguments that the raw words *raw* become, redirections left out."""
        out: list[str] = []
        target_follows = False
        for word in raw:
            if target_follows:
                self._expand(word)  # for the commands inside a <(...)
                target_follows = False
            elif not _SPECIAL.search(word):
                out.append(word)
            else:
                kept, target = _without_redirect(word)
                out.extend(self._expand(kept).end())
                self._expand(target or "")
                target_follows = target == ""
        return out

    def text(self, raw: str) -> str:
        """*raw* as one text, the way the right side of an assignment is read."""
        return " ".join(self._expand(raw, assigned=True).end())

    def _expand(self, raw: str, assigned: bool = False) -> _Fields:
        fields = _Fields()
        at = 0
        while at < len(raw):
            at = self._piece(raw, at, fields, assigned)
        return fields

    def _piece(self, raw: str, at: int, fields: _Fields, assigned: bool) -> int:
        c = raw[at]
        if c in "'\"":
            end = quote_end(raw, at, c)
            if c == '"':
                self._double_quoted(raw[at + 1 : end - 1], fields)
            else:
                fields.add(raw[at + 1 : end - 1])
            return end
        if c == "\\":
            after = raw[at + 1 : at + 2]
            fields.add("/" + after if after.isalnum() or after in ("_", ".") else after)
            return at + 2
        if c not in "$`<>":
            fields.add(c)
            return at + 1
        value, end = self._expansion(raw, at)
        if isinstance(value, list):
            fields.many(value)
        elif assigned:
            fields.add(value)
        else:
            fields.split(value)
        return end

    def _double_quoted(self, inside: str, fields: _Fields) -> None:
        at = 0
        if not inside:
            fields.add("")
        while at < len(inside):
            c = inside[at]
            if c == "\\" and inside[at + 1 : at + 2] in ("$", "`", '"', "\\", "\n"):
                fields.add(inside[at + 1].replace("\n", ""))
                at += 2
            elif c in "$`":
                value, at = self._expansion(inside, at)
                fields.many([value] if isinstance(value, str) else value)
            else:
                fields.add(c)
                at += 1

    def _expansion(self, raw: str, at: int) -> "tuple[Union[str, list[str]], int]":
        """The value of the ``$...`` or backtick text that starts at *at*, and the index behind it."""
        if raw[at] == "`":
            end = raw.find("`", at + 1)
            end = len(raw) if end < 0 else end
            return self.output(raw[at + 1 : end]), end + 1
        if raw.startswith(("<(", ">("), at):
            end = substitution_end(raw, at)
            self.output(raw[at + 2 : end - 1])
            return unknown("file"), end
        if raw.startswith("$((", at):
            return unknown("number"), substitution_end(raw, at)
        if raw.startswith("$(", at):
            end = substitution_end(raw, at)
            return self.output(raw[at + 2 : end - 1]), end
        if raw.startswith("${", at):
            end = brace_end(raw, at + 1)
            return self._parameter(raw[at + 2 : end - 1]), end
        named = _NAMED.match(raw, at)
        if named is not None:
            return self._named(named.group(1)), named.end()
        return ("" if raw.startswith(("$'", '$"'), at) else raw[at]), at + 1

    def _held(self, name: str) -> "tuple[bool, Value]":
        """``(is it set, its value)``."""
        if name in self.fixed:
            return True, self.fixed[name]
        try:
            return True, self.variables.value(name, self.within)
        except KeyError:
            return False, None

    def _named(self, name: str) -> "Union[str, list[str]]":
        value = self._held(name)[1]
        if value is None:
            return unknown(f"${name}")
        if isinstance(value, list):
            return value if name == "@" else " ".join(value) if name == "*" else (value or [""])[0]
        return value

    def _parameter(self, body: str) -> "Union[str, list[str]]":
        """The value of ``${body}``."""
        m = _PARAMETER.fullmatch(body)
        if m is None or m["asks"]:
            return unknown(f"${body}")
        is_set, value = self._held(m["name"])
        whole = m["index"] in ("[@]", "[*]") or m["name"] == "@"
        operator = re.match(r":?[-=+]", m["rest"])
        if operator:
            return self._default(value, is_set, operator.group(), m["rest"][operator.end() :], m["name"])
        if value is None or m["rest"][:2].strip(":?") or (m["index"] not in (None, "[0]") and not whole):
            return unknown(f"${m['name']}")
        if whole:
            return value if isinstance(value, list) else [value]
        return self._named(m["name"])

    def _default(self, value: Value, is_set: bool, operator: str, other: str, name: str) -> "Union[str, list[str]]":
        """``${NAME:-other}`` and ``${NAME:+other}``."""
        if is_set and value is None:
            return unknown(f"${name}")
        empty = not value if operator.startswith(":") else not is_set
        if operator.endswith("+"):
            return "" if empty else self.text(other)
        return self.text(other) if empty else (value or "")


def _without_redirect(word: str) -> "tuple[str, Optional[str]]":
    """``(the word in front of a redirection, its target)``: ``2>&1`` is ``("", "1")``, a lone ``>`` has the target ``""``, a word without one None."""
    at = 0
    while at < len(word):
        c = word[at]
        if c in "'\"":
            at = quote_end(word, at, c)
        elif word.startswith(("$(", "<(", ">("), at):
            at = substitution_end(word, at)
        elif c in "<>":
            operator = _REDIRECTS.match(word, at)
            before, after = word[:at], word[operator.end() if operator else at + 1 :]
            return ("" if before.isdigit() or before == "&" else before), after
        else:
            at += 2 if c == "\\" else 1
    return word, None


def assignments(words: Sequence[str]) -> "tuple[list[tuple[str, bool, Union[str, list[str]]]], list[str]]":
    """The ``NAME=value`` words in front of a command as ``(name, appended, raw value)``, and the words of the command.

    ``NAME=(a b)`` has the list of its raw elements as its value; a command that only sets variables, ``export`` included, leaves no words."""
    rest = list(words)
    declares = bool(rest) and rest[0] in _DECLARING
    if declares:
        rest = rest[1:]
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
    found: list[tuple[str, bool, Union[str, list[str]]]] = []
    while rest:
        m = _ASSIGNMENT.fullmatch(rest[0])
        if m is None:
            if not declares:
                break
            rest = rest[1:]
            continue
        name, plus, value = m.groups()
        if value.startswith("("):
            elements = ["" if value == "()" else value[1:], *rest[1:]]  # the lexer ends the command at the closing bracket
            return [*found, (name, bool(plus), [element for element in elements if element])], []
        found.append((name, bool(plus), value))
        rest = rest[1:]
    return found, rest
