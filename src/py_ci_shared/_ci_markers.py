"""The environment that a requirement or an import meets: Python version and system, PEP 508 markers, and which standard library modules it has.

Everything is answered three-valued: ``None`` stands for "cannot be told", because the version or the system of a CI job is not always written down.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import sys
import sysconfig
from dataclasses import dataclass
from typing import Callable, Optional

logger = logging.getLogger(__name__)

Version = Optional["tuple[int, int]"]

# --------------------------------------------------------------------------------------------------------------------
# versions


def parse_version(text: str) -> Optional[tuple[int, ...]]:
    m = re.match(r"^\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(text))
    if not m:
        return None
    return tuple(int(g) for g in m.groups() if g is not None)


def python_version(text: object) -> Version:
    """The ``(major, minor)`` that a ``python-version`` input or a ``--python`` option names; None for ``3.x`` and the like."""
    parsed = parse_version(re.sub(r"^(?:c?python|py)[-@=]*", "", str(text).strip().lower()))
    return (parsed[0], parsed[1]) if parsed and len(parsed) >= 2 else None


def compare_versions(left: tuple[int, ...], op: str, right: tuple[int, ...]) -> Optional[bool]:
    n = max(len(left), len(right))
    a, b = left + (0,) * (n - len(left)), right + (0,) * (n - len(right))
    if op == "~=":
        return a >= b and a[: len(right) - 1] == b[: len(right) - 1]
    table: dict[str, Callable[[], bool]] = {
        "==": lambda: a[: len(right)] == b[: len(right)],
        "===": lambda: a == b,
        "!=": lambda: a[: len(right)] != b[: len(right)],
        "<": lambda: a < b,
        "<=": lambda: a <= b,
        ">": lambda: a > b,
        ">=": lambda: a >= b,
    }
    fn = table.get(op)
    return fn() if fn else None


# --------------------------------------------------------------------------------------------------------------------
# markers

_MARKER_TOKEN = re.compile(r"\s*(?:(?P<str>'[^']*'|\"[^\"]*\")|(?P<op>===|==|!=|<=|>=|~=|<|>|not\s+in\b|in\b)|(?P<paren>[()])|(?P<word>[A-Za-z_.]+))")
#: What a marker variable says on each ``sys.platform``.
_OF_SYSTEM = {
    "sys_platform": {"linux": "linux", "win32": "win32", "darwin": "darwin"},
    "platform_system": {"linux": "Linux", "win32": "Windows", "darwin": "Darwin"},
    "os_name": {"linux": "posix", "win32": "nt", "darwin": "posix"},
}


def _marker_tokens(marker: str) -> Optional[list[tuple[str, str]]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    text = marker.strip()
    while pos < len(text):
        m = _MARKER_TOKEN.match(text, pos)
        if not m or m.end() == pos:
            return None
        pos = m.end()
        kind = m.lastgroup or ""
        value = re.sub(r"\s+", " ", m.group(kind))
        tokens.append(("bool" if kind == "word" and value in ("and", "or", "not") else kind, value))
    return tokens


def _kleene_and(a: Optional[bool], b: Optional[bool]) -> Optional[bool]:
    return False if a is False or b is False else (None if a is None or b is None else True)


def _kleene_or(a: Optional[bool], b: Optional[bool]) -> Optional[bool]:
    return True if a is True or b is True else (None if a is None or b is None else False)


def _version_atom(left: tuple[str, str], op: str, right: tuple[str, str]) -> Optional[bool]:
    lv, rv = parse_version(left[1]), parse_version(right[1])
    if right[0] == "ver":  # 'x' < python_version: flip so the version is on the left
        lv, rv, op = rv, lv, {"<": ">", "<=": ">=", ">": "<", ">=": "<="}.get(op, op)
    if lv is None or rv is None or (len(rv) > 2 and rv[:2] == lv[:2]):
        return None  # only major.minor is known, so 3.11 against '3.11.2' is undecidable
    return compare_versions(lv, op, rv[:2] if op != "~=" else rv)


@dataclass
class _MarkerParser:
    tokens: list[tuple[str, str]]
    python: Version
    system: Optional[str] = None
    position: int = 0

    def peek(self) -> Optional[tuple[str, str]]:
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        tok = self.tokens[self.position]
        self.position += 1
        return tok

    def operand(self, tok: tuple[str, str]) -> tuple[str, str]:
        kind, value = tok
        if kind == "str":
            return "str", value[1:-1]
        if value in ("python_version", "python_full_version") and self.python is not None:
            return "ver", f"{self.python[0]}.{self.python[1]}"
        named = _OF_SYSTEM.get(value, {}).get(self.system or "")
        return ("var", value) if named is None else ("str", named)

    def atom(self) -> Optional[bool]:
        if self.peek() == ("paren", "("):
            self.take()
            value = self.disjunction()
            self.take()
            return value
        left = self.operand(self.take())
        op = self.take()[1]
        right = self.operand(self.take())
        if "var" in (left[0], right[0]):
            return None
        if op in ("in", "not in"):
            return (left[1] in right[1]) == (op == "in")
        if "ver" in (left[0], right[0]):
            return _version_atom(left, op, right)
        return (left[1] == right[1]) if op == "==" else (left[1] != right[1]) if op == "!=" else None

    def conjunction(self) -> Optional[bool]:
        value = self.atom()
        while self.peek() == ("bool", "and"):
            self.take()
            value = _kleene_and(value, self.atom())
        return value

    def disjunction(self) -> Optional[bool]:
        value = self.conjunction()
        while self.peek() == ("bool", "or"):
            self.take()
            value = _kleene_or(value, self.conjunction())
        return value


@functools.lru_cache(maxsize=4096)
def eval_marker(marker: str, python: Version, system: Optional[str] = None) -> Optional[bool]:
    """Kleene evaluation of a PEP 508 marker for a Python version and a ``sys.platform``, each None when unknown; None when undecidable."""
    tokens = _marker_tokens(marker)
    if not tokens:
        return None
    parser = _MarkerParser(tokens, python, system)
    try:
        result = parser.disjunction()
    except IndexError as exc:
        logger.debug("could not evaluate marker expression: %s", type(exc).__name__)
        return None
    return result if parser.position == len(tokens) else None


def and_markers(a: Optional[str], b: Optional[str]) -> Optional[str]:
    if a and b:
        return f"({a}) and ({b})"
    return a or b


# --------------------------------------------------------------------------------------------------------------------
# the standard library


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


#: Modules by the version that brought them, from the lowest supported Python on.
_SINCE = {
    (3, 9): _names("graphlib zoneinfo"),
    (3, 11): _names("tomllib"),
    (3, 14): _names("annotationlib compression"),
}
#: Modules by the version that no longer has them.
_UNTIL = {
    (3, 9): _names("_dummy_threading dummy_threading"),
    (3, 10): _names("formatter parser symbol"),
    (3, 11): _names("binhex"),
    (3, 12): _names("asynchat asyncore distutils imp smtpd"),
    (3, 13): _names("aifc audioop cgi cgitb chunk crypt imghdr lib2to3 mailcap msilib nis nntplib ossaudiodev pipes sndhdr spwd sunau telnetlib uu xdrlib"),
}
_POSIX_ONLY = _names("crypt fcntl grp nis ossaudiodev posix pty pwd readline resource spwd syslog termios tty")
_WINDOWS_ONLY = _names("_winapi msilib msvcrt nt winreg winsound")


@functools.cache
def is_stdlib(name: str) -> bool:
    """*name* is a top-level module of the standard library that runs this function."""
    names = getattr(sys, "stdlib_module_names", None)
    if names is not None:
        return name in names or name == "__future__"
    if name in sys.builtin_module_names or name == "__future__":
        return True
    import importlib.util

    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError) as exc:
        logger.warning("substituted a fallback for %s: %s", type(exc).__name__, exc)
        logger.debug("could not resolve module spec, treated as not stdlib: %s", type(exc).__name__)
        return False
    origin = getattr(spec, "origin", None) or ""
    paths = sysconfig.get_paths()
    # Windows keeps the compiled standard-library extensions (``_zoneinfo``, ``_ssl``) in ``<prefix>\DLLs``, outside ``Lib``.
    roots = [paths.get(k, "") for k in ("stdlib", "platstdlib")] + [os.path.join(sys.base_prefix, "DLLs")]
    in_stdlib = any(root and os.path.normcase(origin).startswith(os.path.normcase(root)) for root in roots)
    return bool(origin and in_stdlib and "site-packages" not in origin)


@functools.cache
def ever_stdlib(name: str) -> bool:
    """*name* is a module of the standard library of some supported Python, whichever one runs this function."""
    # the platform sets too: before 3.10 an interpreter has no list of its own, and on Windows it cannot find fcntl
    listed = any(name in names for table in (_SINCE, _UNTIL) for names in table.values()) or name in _POSIX_ONLY | _WINDOWS_ONLY
    return listed or is_stdlib(name)


@functools.cache
def in_stdlib(name: str, python: Version, system: Optional[str]) -> Optional[bool]:
    """Can the standard library module *name* be imported there? None when the version or the system is needed for the answer and unknown."""
    if system is not None and name in (_POSIX_ONLY if system == "win32" else _WINDOWS_ONLY):
        return False
    known: Optional[bool] = None if system is None and name in _POSIX_ONLY | _WINDOWS_ONLY else True
    for table, has_it_before in ((_SINCE, False), (_UNTIL, True)):
        for version, names in table.items():
            if name in names:
                known = _kleene_and(known, None if python is None else (python < version) == has_it_before)
    return known
