"""A WHERE clause must not mix AND and OR at one level of brackets.

``WHERE lang = :l AND text = :t AND sense IN (1, 2) OR sense IN (3, 4)`` binds as ``(lang AND text AND sense IN ..) OR
sense IN ..``: the second arm stands alone, so the language and text filters never reach it. The statement reads as
intended and passes every mock-based test. Bracket one side.

The check reads each string constant (and each f-string, its placeholders as ``X``) that holds ``UPDATE``, ``DELETE``
or ``SELECT`` together with ``WHERE``. Docstrings are skipped; ``--`` and ``/* */`` comments, quoted literals and names,
and ``$$`` or ``$tag$`` bodies (plpgsql) are blanked; statements are split on ``;``. A ``WHERE`` clause ends at the next
clause keyword (``ORDER BY``, ``GROUP BY``, ``LIMIT`` ...) or an unmatched ``)``. Its own level and every bracketed group in
it are judged one by one: a level that holds both AND and OR is a finding, so ``WHERE (a AND b OR c)`` is one too. ``BETWEEN
x AND y`` and ``CASE ... END`` do not count, the arguments of a function are separate levels, and a subquery is judged by
its own ``WHERE``.

Accepted deliberately with ``# sql-precedence-ok: <reason>`` on the string's first line or the line above. A marker with
no reason is itself a finding.

Usage::

    from py_ci_shared.sql_where_mixed_and_or import assert_sql_where_mixed_and_or

    def test_sql_where_levels_are_not_mixed():
        assert_sql_where_mixed_and_or("mypackage", min_files=20)
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, walk
from ._core.gate_contract import check_scan
from ._core.markers import marker_hint, marker_reason, own_lines
from ._gate_report import scan_tree, skip_set

__all__ = ["MARKER", "RULE", "assert_sql_where_mixed_and_or", "find_sql_where_mixed_and_or"]

RULE = "sql-where-mixed-and-or"
MARKER = "sql-precedence-ok"

_HINT = re.compile(r"\b(?:UPDATE|DELETE|SELECT)\b", re.IGNORECASE)
_WHERE = re.compile(r"\bWHERE\b", re.IGNORECASE)
# One pass from the left: a comment marker inside a literal is text, and an apostrophe inside a comment opens no literal.
_OPAQUE = re.compile(
    r"\$(?P<tag>(?:[A-Za-z_]\w*)?)\$.*?\$(?P=tag)\$"
    r"|(?P<comment>/\*.*?\*/|--[^\n]*)"
    r"|(?P<literal>\b[Ee]'(?:[^'\\]|\\.|'')*'|'(?:[^']|'')*')"
    r'|(?P<name>"(?:[^"]|"")*")',
    re.DOTALL,
)
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[()]|;|\S")
_STOP_WORDS = frozenset({"LIMIT", "OFFSET", "RETURNING", "HAVING", "UNION", "INTERSECT", "EXCEPT", "WINDOW", "FETCH", "FOR"})
_STOP_PAIRS = frozenset({("ORDER", "BY"), ("GROUP", "BY"), ("ON", "CONFLICT")})


@dataclass(frozen=True)
class _Tok:
    start: int
    end: int
    text: str

    @property
    def upper(self) -> str:
        return self.text.upper()


def _clean(sql: str) -> str:
    """*sql* with dollar-quoted bodies and comments blanked, a quoted literal as ``''`` and a quoted name as ``x``; positions are not preserved."""
    return _OPAQUE.sub(lambda m: {"literal": "''", "name": "x"}.get(m.lastgroup or "", " "), sql)


def _statements(text: str) -> list[list[_Tok]]:
    out: list[list[_Tok]] = [[]]
    for m in _TOKEN.finditer(text):
        tok = _Tok(m.start(), m.end(), m.group(0))
        if tok.text == ";":
            out.append([])
        else:
            out[-1].append(tok)
    return [s for s in out if s]


def _is_stop(toks: list[_Tok], j: int) -> bool:
    """True when token *j* (at the WHERE's own level) opens the next clause."""
    nxt = toks[j + 1].upper if j + 1 < len(toks) else ""
    return (toks[j].upper, nxt) in _STOP_PAIRS or toks[j].upper in _STOP_WORDS


@dataclass
class _Level:
    """One level of a WHERE clause, the clause itself or a bracketed group, and the AND/OR words that bind on it."""

    start: int
    counts: bool = True
    words: set[str] = field(default_factory=set)
    between: int = 0
    case: int = 0
    mixed: bool = False

    def read(self, word: str) -> None:
        """Take the next word: BETWEEN's AND and a CASE body do not count, and from SELECT or WHERE on another clause owns the words."""
        if word in ("SELECT", "WHERE"):
            self.counts = False
        elif word == "CASE":
            self.case += 1
        elif word == "END":
            self.case = max(self.case - 1, 0)
        elif word == "BETWEEN":
            self.between += 1
        elif word == "AND" and self.between:
            self.between -= 1
        elif word in ("AND", "OR") and self.counts and not self.case:
            self.words.add(word)
            self.mixed = self.mixed or len(self.words) == 2


def _mixed_levels(toks: list[_Tok], start: int) -> list[tuple[int, int]]:
    """``(first, last)`` token of every level that mixes AND and OR in the clause of the WHERE at *start*, the clause itself first."""
    clause = _Level(start)
    stack = [clause]
    groups: list[tuple[int, int]] = []
    last = start
    for j in range(start + 1, len(toks)):
        level, text = stack[-1], toks[j].text
        if level is clause and (text == ")" or _is_stop(toks, j)):
            break
        last = j
        if text == "(":
            stack.append(_Level(j, counts=level.counts and not level.case))
        elif text == ")":
            groups += [(level.start, j)] * level.mixed
            stack.pop()
        elif text == "," and level is not clause:
            level.words.clear()  # the next argument of a function is a level of its own
        else:
            level.read(toks[j].upper)
    groups += [(level.start, last) for level in stack[1:] if level.mixed]  # the text ends inside a bracket: a piece of a longer statement
    return [(start, last)] * clause.mixed + sorted(groups)


def _mixed_clauses(sql: str) -> list[str]:
    """The text of every level that mixes AND and OR, whitespace collapsed."""
    text = _clean(sql)
    clauses: list[str] = []
    for toks in _statements(text):
        for index, tok in enumerate(toks):
            if tok.upper == "WHERE":
                clauses += [" ".join(text[toks[i].start : toks[j].end].split())[:200] for i, j in _mixed_levels(toks, index)]
    return clauses


def _sql_text(node: ast.AST) -> Optional[str]:
    """The SQL a string constant or f-string holds, with each placeholder as ``X``; None for other nodes."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "X" for v in node.values)
    return None


def _docstring_ids(tree: ast.Module) -> set[int]:
    """Ids of docstring constants, and of the literal parts of f-strings (the f-string itself is the unit checked)."""
    ids: set[int] = set()
    for node in walk(tree):
        if isinstance(node, ast.JoinedStr):
            ids.update(id(v) for v in node.values if isinstance(v, ast.Constant))
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                ids.add(id(first.value))
    return ids


def find_sql_where_mixed_and_or(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every SQL string under *root* whose WHERE level mixes AND and OR without a reasoned marker, sorted by path and line."""
    scan = scan_tree(root, skip=skip_set(skip_dir_names, include_tests=include_tests), use_git=use_git)
    check_scan(scan, min_files=min_files, allow_unparsed=allow_unparsed)
    out: list[Finding] = []
    for parsed in scan:
        skip = _docstring_ids(parsed.tree)
        for node in walk(parsed.tree):
            if not isinstance(node, (ast.Constant, ast.JoinedStr)) or id(node) in skip:
                continue
            text = _sql_text(node)
            if text is None or not (_HINT.search(text) and _WHERE.search(text)):
                continue
            clauses = _mixed_clauses(text)
            if not clauses:
                continue
            reason = marker_reason(parsed.lines, MARKER, *own_lines(node))
            if reason:
                continue
            out.extend(
                Finding(
                    parsed.rel,
                    node.lineno,
                    RULE,
                    f"WHERE mixes AND and OR at one level: `{clause}`; bracket one side so the arms bind as written{marker_hint(MARKER, reason)}",
                )
                for clause in clauses
            )
    return sorted(out, key=lambda f: (f.path, f.line))


def assert_sql_where_mixed_and_or(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any WHERE level that mixes AND and OR."""
    found = find_sql_where_mixed_and_or(
        root,
        skip_dir_names=skip_dir_names,
        include_tests=include_tests,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )
    if found:
        raise AssertionError(f"{len(found)} {RULE} finding(s):\n  " + "\n  ".join(f.render() for f in found))
