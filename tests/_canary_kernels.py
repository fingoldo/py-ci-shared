"""The same CUDA kernel written another everyday way in C, for tests/test_gate_teeth_spellings.py.

``KERNELS`` change the text of a kernel in a Python string, keep what it does and leave every line where it is:

* ``c-local``: ``threadIdx.x`` is copied into a variable at the top of the kernel and read from there;
* ``c-cast``: ``threadIdx.x`` -> ``(int)threadIdx.x``;
* ``c-shift``: ``/ 32`` -> ``>> 5`` and ``% 32`` -> ``& 31``;
* ``c-divide``: the other way round;
* ``c-suffix``: ``/ 32`` -> ``/ 32u`` and ``& 31`` -> ``& 31u``;
* ``c-const``: ``int i = v;`` -> ``const int i = v;`` for a variable that is never written again;
* ``c-east-const``: ``const float* x`` -> ``float const* x``;
* ``c-not``: ``if ((i & 31) == 0)`` -> ``if (!(i & 31))``;
* ``c-yoda``: ``if (i == 0)`` -> ``if (0 == i)``;
* ``c-braces``: ``if (c) x = 1;`` -> ``if (c) { x = 1; }``;
* ``c-space``: ``fmaf(a, b, c)`` -> ``fmaf (a, b, c)``;
* ``c-tight``: ``if (c)`` -> ``if(c)``;
* ``c-dense``: ``a = b + c`` -> ``a=b+c``.

:func:`commented` adds comments instead: prose is no evidence in C either (tests/test_evidence_is_code.py).
"""

from __future__ import annotations

import re
import tokenize
from collections.abc import Iterator
from typing import Callable

_OPAQUE = re.compile(r"(?ms)//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|^[ \t]*#[^\n]*")
#: A kernel up to the brace that opens its body; ``{REAL}`` is a placeholder and ``{{`` the brace of a format string.
_HEAD = re.compile(r"__global__\b(?:[^;{]|\{\w+\})*?\((?:[^{;]|\{\w+\})*\)\s*\{+(?!\w+\})")
_LITERAL = re.compile(r"(?s)([A-Za-z]*)('''|\"\"\"|'|\")(.*)\2\Z")
_NO_CALL = r"(?!(?:if|for|while|switch|return|sizeof|defined|else|do|case)\b)"


def _code(text: str) -> str:
    """*text* with blanks for its comments, its strings and its preprocessor lines."""
    return _OPAQUE.sub(lambda found: re.sub(r"[^\n]", " ", found[0]), text)


def _sub(pattern: str, new: "str | Callable[[re.Match[str]], str]", text: str) -> str:
    """``re.sub`` in the C code of *text*; comments, strings and preprocessor lines stay."""
    out, last = [], 0
    for opaque in _OPAQUE.finditer(text):
        out += [re.sub(pattern, new, text[last : opaque.start()]), opaque[0]]
        last = opaque.end()
    return "".join(out) + re.sub(pattern, new, text[last:])


def _end(code: str, at: int, depth: int, pair: str) -> int:
    """The place behind the bracket that closes *depth* open brackets of the kind *pair* at *at*."""
    while at < len(code) and depth:
        depth += {pair[0]: 1, pair[1]: -1}.get(code[at], 0)
        at += 1
    return at


def _bodies(text: str) -> "Iterator[tuple[int, int]]":
    """``(start, end)`` of the body of every kernel in *text*, without its braces."""
    code = _code(text)
    for head in _HEAD.finditer(code):
        yield head.end(), _end(code, head.end(), len(head[0]) - len(head[0].rstrip("{")), "{}") - 1


def _in_bodies(change: "Callable[[str], str]") -> "Callable[[str], str]":
    def changed(text: str) -> str:
        out, last = [], 0
        for start, end in _bodies(text):
            out += [text[last:start], change(text[start:end])]
            last = end
        return "".join(out) + text[last:]

    return changed


def _local(body: str) -> str:
    return " int _tid = threadIdx.x;" + _sub(r"\bthreadIdx\.x\b", "_tid", body) if "threadIdx.x" in _code(body) else body


def _const(body: str) -> str:
    code = _code(body)

    def constant(found: "re.Match[str]") -> str:
        name = found[2]
        written = re.findall(rf"(?:\+\+|--)\s*{name}\b|\b{name}\s*(?:\+\+|--|(?:[-+*/%&|^]|<<|>>)?=(?!=))", code)
        counts = len(written) > 1 or re.search(rf"\(\s*int {name}\b", code)
        return found[0] if counts else f"{found[1]}const int {name} ="

    return _sub(r"(?m)((?:^|[;{}])\s*)int (\w+) =(?!=)(?=[^;,]*;)", constant, body)


def _braces(body: str) -> str:
    """Braces around a statement that stands on the line of its condition."""
    code, out, last = _code(body), [], 0
    for found in re.finditer(r"\b(?:if|for|while)\s*\(", code):
        behind = _end(code, found.end(), 1, "()")
        statement = re.compile(r"\s*(?![\s{;]|(?:if|for|while|do)\b)[^;{}\n]*;").match(code, behind)
        if statement is not None and found.start() >= last:
            out += [body[last:behind], " {", body[behind : statement.end()], " }"]
            last = statement.end()
    return "".join(out) + body[last:]


def _in_kernel(change: "Callable[[str], str]") -> "Callable[[tokenize.TokenInfo], str]":
    """*change* for the content of a string literal that holds a kernel."""

    def token_text(token: tokenize.TokenInfo) -> str:
        literal = _LITERAL.match(token.string) if token.type == tokenize.STRING and "__global__" in token.string else None
        return token.string if literal is None else f"{literal[1]}{literal[2]}{change(literal[3])}{literal[2]}"

    return token_text


KERNELS: "dict[str, Callable[[tokenize.TokenInfo], str]]" = {
    "c-local": _in_kernel(_in_bodies(_local)),
    "c-cast": _in_kernel(_in_bodies(lambda body: _sub(r"\bthreadIdx\.x\b", "(int)threadIdx.x", body))),
    "c-shift": _in_kernel(lambda text: _sub(r"% 32\b", "& 31", _sub(r"/ 32\b", ">> 5", text))),
    "c-divide": _in_kernel(lambda text: _sub(r"& 31\b", "% 32", _sub(r">> 5\b", "/ 32", text))),
    "c-suffix": _in_kernel(lambda text: _sub(r"((?:/|%|&|>>) (?:32|31|5))\b", r"\1u", text)),
    "c-const": _in_kernel(_in_bodies(_const)),
    "c-east-const": _in_kernel(lambda text: _sub(r"\bconst (int|float|double|unsigned int|long long)\b", r"\1 const", text)),
    "c-not": _in_kernel(_in_bodies(lambda body: _sub(r"\(\(([^()]*)\) == 0\)", r"(!(\1))", body))),
    "c-yoda": _in_kernel(_in_bodies(lambda body: _sub(r"\(([\w.]+) == (\w+)\)", r"(\2 == \1)", body))),
    "c-braces": _in_kernel(_in_bodies(_braces)),
    "c-space": _in_kernel(lambda text: _sub(rf"\b{_NO_CALL}([A-Za-z_]\w*)\(", r"\1 (", text)),
    "c-tight": _in_kernel(lambda text: _sub(r"\b(if|for|while|switch)\s+\(", r"\1(", text)),
    "c-dense": _in_kernel(_in_bodies(lambda body: _sub(r" ([-+*/%<>=!&|^?:]+) ", r"\1", body))),
}


def commented(note: str) -> "Callable[[tokenize.TokenInfo], str]":
    """A change that writes *note* as a comment behind every line of a kernel that has none; the last line may hold the closing quotes."""

    def behind_each_line(text: str) -> str:
        lines, start, spans = text.split("\n"), 0, list(_bodies(text))
        for number, line in enumerate(lines[:-1]):
            end = start + len(line)
            if any(first <= end and start <= last for first, last in spans) and line.strip() and not re.search(r"//|/\*|\\\s*$|^\s*#", line):
                lines[number] = f"{line}  // {note}"
            start = end + 1
        return "\n".join(lines)

    return _in_kernel(behind_each_line)
