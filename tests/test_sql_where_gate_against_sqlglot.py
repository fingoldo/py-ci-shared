"""``sql_where_mixed_and_or`` describes how SQL binds AND and OR, so a SQL parser is its judge.

WHERE clauses are built from shapes of three operands, with an operand that hides an AND, an OR or a comment marker in each place, and from endings that
follow a clause. sqlglot parses each statement: a level mixes the two words when an OR has an AND as a direct operand, with no bracket between them. The
gate reads the same strings from one module and must report the same ones."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from py_ci_shared.sql_where_mixed_and_or import find_sql_where_mixed_and_or

sqlglot = pytest.importorskip("sqlglot")

SHAPES = (
    "{0} AND {1} OR {2}",
    "{0} OR {1} AND {2}",
    "{0} AND {1} AND {2}",
    "{0} OR {1} OR {2}",
    "({0} AND {1}) OR {2}",
    "{0} AND ({1} OR {2})",
    "({0} AND {1} OR {2})",
    "k = 0 AND ({0} OR {1} AND {2})",
    "k = 0 OR NOT ({0} AND ({1} AND {2} OR k = 1))",
)
PLAIN = ("a = 1", "b = 2", "c = 3")
SPECIAL = (
    "n = 'x or y'",
    "n = 'a--b'",
    "n = 'a/*b'",
    "n = 'it''s and'",
    "n = $$x and y$$",
    "t BETWEEN 1 AND 2",
    "CASE WHEN a = 1 OR b = 2 THEN 1 END = 1",
    '"x or y" = 1',
    "a IN (SELECT i FROM u WHERE p = 1)",
    "a IN (SELECT i FROM u JOIN v ON u.i = v.i AND u.k = v.k WHERE p = 1 OR q = 2)",
    "coalesce(a = 1 AND b = 2, c = 3 OR k = 4)",
    "NOT a = 1",
)
ENDINGS = (
    "",
    " -- or else",
    " -- it's",
    " /* and or */",
    " ORDER BY a",
    "\nLIMIT 5",
    " GROUP BY a HAVING a = 1 OR b = 2",
    " UNION SELECT x FROM u WHERE p = 1 OR q = 2",
)


def _statements() -> "list[str]":
    clauses = [shape.format(*PLAIN) + end for shape in SHAPES for end in ENDINGS]
    for shape, special, place in itertools.product(SHAPES, SPECIAL, range(3)):
        operands = list(PLAIN)
        operands[place] = special
        clauses.append(shape.format(*operands))
    return [f"SELECT x FROM t WHERE {clause}" for clause in clauses]


def _mixed_by_the_parser(sql: str) -> bool:
    exp = sqlglot.exp
    ors = [n for n in sqlglot.parse_one(sql, read="postgres").find_all(exp.Or) if n.find_ancestor(exp.Case) is None and n.find_ancestor(exp.Where) is not None]
    return any(isinstance(side, exp.And) for node in ors for side in (node.left, node.right))


def test_the_gate_reports_what_the_parser_calls_mixed(tmp_path: Path) -> None:
    statements = _statements()
    truth = {line for line, sql in enumerate(statements, 1) if _mixed_by_the_parser(sql)}
    assert 100 < len(truth) < len(statements) - 100, "the table must hold many statements of either kind"
    (tmp_path / "queries.py").write_text("".join(f"Q{line} = {sql!r}\n" for line, sql in enumerate(statements, 1)), encoding="utf-8")
    reported = {finding.line for finding in find_sql_where_mixed_and_or(tmp_path, use_git=False)}
    missed, wrong = sorted(truth - reported), sorted(reported - truth)
    assert not missed, "mixed for sqlglot, not reported:\n" + "\n".join(statements[line - 1] for line in missed)
    assert not wrong, "reported, not mixed for sqlglot:\n" + "\n".join(statements[line - 1] for line in wrong)
