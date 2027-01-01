"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from .._core.scopes import functions_around
from .._core.shared_helpers import leaves, value_behind
from .._core.sql_text import INTERPOLATION, executed_sql
from .._core.unparse import unparse_stable
from ._base import (
    _rel,
    Finding,
    _DEFAULT_EXCLUDE_DIRS,
    each_py_file,
    _line_text,
    _read_src_lines,
    _safe_parse,
    _sql_table_of,
    walk_nodes,
)

__all__ = ["scan_count_then_fetch_same_table"]

# --- a COUNT round trip that the fetch beside it already answers -------------------------------
#
# `SELECT COUNT(*) FROM jobs WHERE ...` followed by `SELECT id, uid FROM jobs WHERE ...` in the
# same function is two full round trips for one answer: `len(rows)` is the count, exactly, whenever
# the second query is not paginated. On the codebase this rule comes from a round trip measured
# ~310 ms regardless of what the query did, so the statement COUNT was the cost model -- and this
# shape doubles it on a path that runs per scan tick.
#
# It is also a correctness trap when the two run outside one transaction: rows can be inserted
# between them, and the count then describes a table state the fetched rows never had.
#
# Reported only when the pair is unambiguous:
#
# * both queries read the SAME rows: the same text from FROM on, up to an ORDER BY, with the same
#   parameters. `COUNT(*) FROM jobs` beside `SELECT id FROM jobs WHERE stale` are two answers.
# * the second is NOT paginated -- a LIMIT or OFFSET means the count genuinely cannot come from
#   the rows, which is the one legitimate reason to ask twice -- and the code takes all its rows.
# * the count query is a bare `COUNT(*)` with no GROUP BY, so its answer is a single number rather
#   than a breakdown the fetch does not contain.

_TOKEN = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"|[\w.%$?]+|\S")
_ROW_COUNT = re.compile(r"count \( (?:\*|\d+) \)(?: : : [\w.]+)?(?: (?:as )?[\w\"]+)?")
_PAGINATION = frozenset({"limit", "offset", "fetch", "top"})
_AGGREGATES = frozenset(
    "any_value array_agg avg bit_and bit_or bool_and bool_or count every group_concat json_agg json_object_agg jsonb_agg jsonb_object_agg max min mode "
    "percentile_cont percentile_disc stddev string_agg sum total variance".split()
)
_BOUND_PARAMETER_NAMES = frozenset({"params", "parameters", "args", "vars", "values", "bindings"})
_EXECUTORS = frozenset({"execute", "execute_query", "fetch", "fetchall", "fetchone", "query", "scalar"})
_TAKES_ONE_ROW = frozenset({"fetchmany", "fetchone", "first", "one", "one_or_none", "scalar", "scalar_one", "scalar_one_or_none"})
#: The methods of an answer that give the same answer in another shape.
_SAME_ANSWER = frozenset({"mappings", "scalars", "unique"})
#: The first word of a statement that changes what a table holds.
_WRITES = frozenset({"delete", "insert", "merge", "truncate", "update", "upsert"})


class _Query(NamedTuple):
    """One executed ``SELECT ... FROM``."""

    call: ast.Call
    table: "str | None"  # as the finding names it
    counts: "bool | None"  # True for a COUNT of the rows, False for the rows themselves, None for an answer that is neither
    rows: "tuple[str, ...]"  # all that decides which rows the statement reads


def _named(piece: ast.expr) -> str:
    """A piece of a statement that only the running program knows, written by its own source: two different conditions must not look the same."""
    return f"{INTERPOLATION}_" + re.sub(r"\W+", "_", unparse_stable(piece))


#: A comment of SQL, or a quoted text, which keeps what looks like one.
_COMMENTS = re.compile(r"""('[^']*'|"[^"]*")|--[^\n]*|/\*.*?\*/""", re.S)


def _statement_of(call: ast.Call, tree: ast.Module) -> str:
    """The text of the statement that *call* executes, without its comments."""
    return _COMMENTS.sub(lambda m: m.group(1) or " ", executed_sql(call, tree, unknown=_named))


def _words(sql: str) -> "tuple[list[str], list[str]]":
    """The words of *sql*, outside quotes in lower case, and the same list with "" for each word that stands in brackets."""
    said, own, depth = [], [], 0
    for word in _TOKEN.findall(sql):
        word = word if word[0] in "'\"" else word.lower()
        said.append(word)
        own.append("" if depth else word)
        depth = max(0, depth + (word == "(") - (word == ")"))
    return said, own


def _called(columns: list[str]) -> set[str]:
    """The functions a SELECT list calls itself; what a subquery in brackets calls says nothing about the rows of this statement."""
    names: set[str] = set()
    subquery = depth = 0
    for word, following in zip(columns, [*columns[1:], ""]):
        depth += (word == "(") - (word == ")")
        if word == "(" and following == "select" and not subquery:
            subquery = depth
        elif depth < subquery:
            subquery = 0
        elif following == "(" and not subquery:
            names.add(word)
    return names


def _counts(columns: list[str]) -> "bool | None":
    """Whether a SELECT list is the number of the rows; None for a value computed over them that is not their number, such as ``COUNT(DISTINCT x)``."""
    if _ROW_COUNT.fullmatch(" ".join(columns)):
        return True
    called = _called(columns)
    return False if "over" in called or _AGGREGATES.isdisjoint(called) else None


def _query(call: ast.Call, tree: ast.Module) -> "_Query | None":
    """The ``SELECT ... FROM`` that *call* executes; None for another statement, and for one page of an answer.

    Its rows are decided by all that stands before its own SELECT (a WITH), a DISTINCT, all from its own FROM up to an ORDER BY, and the parameters. A LIMIT
    in brackets bounds a subquery, so it makes no page of this statement; it is part of the text that is compared.
    """
    sql = _statement_of(call, tree)
    said, own = _words(sql)
    if "select" not in own or "from" not in own[own.index("select") :] or not _PAGINATION.isdisjoint(own):
        return None
    select = own.index("select")
    start = own.index("from", select)
    end = min(own.index(word, start) if word in own[start:] else len(own) for word in ("order", "for", ";"))
    distinct = said[select + 1 : select + 2] if said[select + 1] == "distinct" else []
    given = [*call.args[1:], *(k.value for k in call.keywords if k.arg in _BOUND_PARAMETER_NAMES)]
    rows = (*said[:select], *distinct, *said[start:end], *map(unparse_stable, given))
    return _Query(call, _sql_table_of(sql), None if "group" in own else _counts(said[select + 1 : start]), rows)


def _method_calls(func: ast.AST) -> "list[tuple[ast.expr, str, ast.Call]]":
    """(receiver, method, call) of every method call in *func*, in the order in which the calls end: ``a.execute(q)`` stands before its ``.fetchone()``."""
    calls = [(node.func.value, node.func.attr, node) for node in nodes_of(func, ast.Call) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)]
    return sorted(calls, key=lambda found: (found[2].end_lineno or 0, found[2].end_col_offset or 0))


def _answer_of(expr: ast.expr, tree: ast.Module) -> ast.AST:
    """The call whose answer *expr* holds: through a name, ``await`` and ``.scalars()``."""
    seen: set[int] = set()
    while id(expr) not in seen:
        seen.add(id(expr))
        if isinstance(expr, ast.Await):
            expr = expr.value
        elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr in _SAME_ANSWER:
            expr = expr.func.value
        else:
            expr = value_behind(expr, tree)
    return expr


def _takes_one_row(query: ast.Call, calls: "list[tuple[ast.expr, str, ast.Call]]", func: ast.AST, tree: ast.Module) -> bool:
    """Whether the code reads one row of the answer, or a part of them: ``db.scalar(q)``, ``db.execute(q).fetchone()`` (also through a name for the answer),
    ``next(db.execute(q))``, or ``cur.fetchone()`` as the next call on ``cur``."""
    place, (cursor, method) = next((i, found[:2]) for i, found in enumerate(calls) if found[2] is query)
    name = unparse_stable(cursor)
    later = (attr for receiver, attr, _ in calls[place + 1 :] if _answer_of(receiver, tree) is query or unparse_stable(receiver) == name)
    following = next((attr for attr in later if attr not in _SAME_ANSWER), "")
    nexts = (node for node in nodes_of(func, ast.Call) if isinstance(node.func, ast.Name) and node.func.id == "next")
    firsts = (node.args[0] for node in nexts if node.args)
    return method in _TAKES_ONE_ROW or following in _TAKES_ONE_ROW or any(_answer_of(first, tree) is query for first in firsts)


def _never_both(first: ast.Call, second: ast.Call, func: ast.AST, aliases: ImportAliases) -> bool:
    """Whether one run of *func* does not reach both calls: they stand in two arms of one ``if``, or one stands in an arm that leaves."""
    for node in nodes_of(func, ast.If):
        if not isinstance(node, ast.If):
            continue
        body, orelse = ({id(inner) for statement in arm for inner in walk_nodes(statement)} for arm in (node.body, node.orelse))
        for one, other in ((first, second), (second, first)):
            if id(one) in body and id(other) in orelse:
                return True
            for arm, block in ((body, node.body), (orelse, node.orelse)):
                if id(one) in arm and id(other) not in body | orelse and other.lineno > one.lineno and leaves(block, aliases):
                    return True
    return False


def _written_between(first: int, second: int, calls: "list[tuple[ast.expr, str, ast.Call]]", tree: ast.Module) -> bool:
    """Whether a statement that writes is executed between the two lines."""
    low, high = sorted((first, second))
    executed = (call for _, method, call in calls if method in _EXECUTORS and low < call.lineno < high)
    return any(not _WRITES.isdisjoint(_words(_statement_of(call, tree))[0][:1]) for call in executed)


def _redundant_counts(func: ast.AST, tree: ast.Module, aliases: ImportAliases) -> "Iterator[tuple[int, str, int]]":
    """(line, table, line of the fetch) of every COUNT in *func* that a fetch of the same rows answers.

    The fetch may stand before the COUNT as well: the redundancy and the TOCTOU race are the same.
    """
    calls = _method_calls(func)
    queries = [query for query in (_query(call, tree) for _, method, call in calls if method in _EXECUTORS) if query is not None]
    if len(queries) < 2:
        return
    receivers = {id(call): unparse_stable(receiver) for receiver, _, call in calls}
    for count in queries:
        same = (query.call for query in queries if count.counts and query.counts is False and query.rows == count.rows)
        fetches = (call for call in same if receivers[id(call)] == receivers[id(count.call)] and not _never_both(count.call, call, func, aliases))
        fetch = next(
            (call for call in fetches if not _takes_one_row(call, calls, func, tree) and not _written_between(count.call.lineno, call.lineno, calls, tree)),
            None,
        )
        if fetch is not None and count.table is not None:
            yield count.call.lineno, count.table, fetch.lineno


def _count_fetch_finding(rel: str, src_lines: list[str], line: int, table: str, other_line: int) -> Finding:
    """The P2 finding for a COUNT at *line* answered by the fetch at *other_line*."""
    return Finding(
        check="count_then_fetch_same_table",
        severity="P2",
        file=rel,
        line=line,
        snippet=_line_text(src_lines, line),
        detail=(
            f"this COUNT over `{table}` is answered by the unpaginated fetch of "
            f"the same rows at line {other_line}: `len(rows)` is the count "
            "exactly. Two round trips for one answer, and outside a "
            "transaction the count can describe a state the rows never had."
        ),
    )


def scan_count_then_fetch_same_table(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a COUNT query paired with an unpaginated fetch of the same rows in one function.

    Two round trips for one answer: `len(rows)` already is the count. On the codebase this rule
    comes from, a round trip cost ~310 ms whatever the query did, so the statement count was the
    cost model outright. It is a correctness trap as well -- run outside a transaction, rows can
    arrive between the two, and the count then describes a state the fetched rows never had.

    Silent when the two read different rows (another WHERE, a JOIN, a DISTINCT, other parameters),
    when the fetch is paginated (LIMIT/OFFSET) or the code takes one row of it, when the COUNT
    counts something else than rows (`COUNT(uid)` leaves out NULL, `COUNT(DISTINCT uid)`), and when
    it stands beside a GROUP BY or another value, whose answer the rows do not contain.
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        executed = [call for call in nodes_of(tree, ast.Call) if isinstance(call.func, ast.Attribute) and call.func.attr in _EXECUTORS]
        if len(executed) < 2:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)

        # Nested functions are walked as part of their parent too, so the same site is visited
        # more than once; one finding per (file, count line, fetch line, table).
        reported: set[tuple[str, int, int, str]] = set()
        for func in functions_around(tree, executed):
            for line, table, other_line in _redundant_counts(func, tree, aliases):
                key = (rel, line, other_line, table)
                if key in reported:
                    continue
                reported.add(key)
                findings.append(_count_fetch_finding(rel, src_lines, line, table, other_line))

    each_py_file(root, exclude_dirs, visit)
    return findings
