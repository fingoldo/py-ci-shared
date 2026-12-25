"""Scanner tests for count_then_fetch_same_table, split verbatim out of the former tests/test_code_audit.py."""
from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.code_audit.count_then_fetch_same_table import scan_count_then_fetch_same_table

from ._helpers import _write

# ---- count_then_fetch_same_table -----------------------------------------


def test_count_then_fetch_same_table_flags_the_canonical_case(tmp_path: Path):
    """Two round trips for one answer: `len(rows)` already is the count."""
    _write(
        tmp_path,
        "out.py",
        '''
def scan(cur):
    cur.execute("SELECT COUNT(*) FROM jobs WHERE stale")
    total = cur.fetchone()[0]
    cur.execute("SELECT id, uid FROM jobs WHERE stale")
    return total, cur.fetchall()
''',
    )
    findings = scan_count_then_fetch_same_table(tmp_path)
    assert len(findings) == 1, findings
    assert "jobs" in findings[0].detail


def test_count_then_fetch_same_table_accepts_a_paginated_fetch(tmp_path: Path):
    """A LIMIT is the one legitimate reason to ask twice: the page does not carry the total."""
    _write(
        tmp_path,
        "out.py",
        '''
def scan(cur):
    cur.execute("SELECT COUNT(*) FROM jobs WHERE stale")
    total = cur.fetchone()[0]
    cur.execute("SELECT id, uid FROM jobs WHERE stale LIMIT 100")
    return total, cur.fetchall()
''',
    )
    assert scan_count_then_fetch_same_table(tmp_path) == []


def test_count_then_fetch_same_table_accepts_a_grouped_count(tmp_path: Path):
    """A GROUP BY answers a breakdown the fetched rows do not contain."""
    _write(
        tmp_path,
        "out.py",
        '''
def scan(cur):
    cur.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status")
    by_status = cur.fetchall()
    cur.execute("SELECT id, uid FROM jobs")
    return by_status, cur.fetchall()
''',
    )
    assert scan_count_then_fetch_same_table(tmp_path) == []


def test_count_then_fetch_same_table_accepts_a_different_table(tmp_path: Path):
    """Counting one table and fetching another is two answers, not one asked twice."""
    _write(
        tmp_path,
        "out.py",
        '''
def scan(cur):
    cur.execute("SELECT COUNT(*) FROM clients")
    total = cur.fetchone()[0]
    cur.execute("SELECT id, uid FROM jobs")
    return total, cur.fetchall()
''',
    )
    assert scan_count_then_fetch_same_table(tmp_path) == []


def test_count_then_fetch_same_table_declines_an_interpolated_table(tmp_path: Path):
    """An interpolated table name renders as `?`, not as nothing.

    Dropping it spliced the surrounding text together, the table was read as `where`, and that
    supplied both of this rule's first two hits against real code.
    """
    _write(
        tmp_path,
        "out.py",
        '''
def scan(cur, table):
    cur.execute(f"SELECT COUNT(*) FROM {table} WHERE stale")
    total = cur.fetchone()[0]
    cur.execute(f"SELECT id FROM {table} WHERE stale")
    return total, cur.fetchall()
''',
    )
    assert scan_count_then_fetch_same_table(tmp_path) == []


# ---- the same rows, not only the same table ------------------------------

_SAME_ROWS = {
    "other columns": ("SELECT COUNT(*) FROM jobs WHERE stale", "SELECT id, uid FROM jobs WHERE stale"),
    "an ORDER BY of the fetch": ("SELECT COUNT(*) FROM jobs WHERE stale", "SELECT id FROM jobs WHERE stale ORDER BY id"),
    "other case, spacing and a semicolon": ("select count( * )\n  from Jobs where kind = 'A';", "SELECT id FROM jobs\nWHERE kind='A' ORDER BY id"),
    "a count with a cast and a name": ("SELECT COUNT(1)::int AS n FROM jobs", "SELECT * FROM jobs"),
    "a LIMIT in the same subquery of both": ("SELECT COUNT(*) FROM (SELECT id FROM jobs LIMIT 9) x", "SELECT * FROM (SELECT id FROM jobs LIMIT 9) x"),
    "a count of another table in a column of the fetch": ("SELECT COUNT(*) FROM jobs", "SELECT id, (SELECT COUNT(*) FROM runs) AS runs FROM jobs"),
    "a window over the fetched rows": ("SELECT COUNT(*) FROM jobs", "SELECT id, COUNT(*) OVER () FROM jobs"),
}

_OTHER_ROWS = {
    "another WHERE": ("SELECT COUNT(*) FROM jobs", "SELECT id FROM jobs WHERE stale"),
    "another literal": ("SELECT COUNT(*) FROM jobs WHERE kind = 'A'", "SELECT id FROM jobs WHERE kind = 'a'"),
    "a JOIN": ("SELECT COUNT(*) FROM jobs", "SELECT id FROM jobs JOIN runs USING (id)"),
    "another WITH": ("WITH jobs AS (SELECT 1) SELECT COUNT(*) FROM jobs", "SELECT id FROM jobs"),
    "a DISTINCT fetch": ("SELECT COUNT(*) FROM jobs", "SELECT DISTINCT uid FROM jobs"),
    "a COUNT of different values": ("SELECT COUNT(DISTINCT uid) FROM jobs", "SELECT id, uid FROM jobs"),
    "a COUNT of a column, which leaves out NULL": ("SELECT COUNT(uid) FROM jobs", "SELECT id FROM jobs"),
    "a COUNT beside another value": ("SELECT COUNT(*), MAX(changed) FROM jobs", "SELECT id FROM jobs"),
    "a COUNT with a filter": ("SELECT COUNT(*) FILTER (WHERE stale) FROM jobs", "SELECT id FROM jobs"),
    "one value over all rows": ("SELECT COUNT(*) FROM jobs", "SELECT COALESCE(MAX(id), 0) FROM jobs"),
    "one page of a subquery": ("SELECT COUNT(*) FROM jobs", "SELECT * FROM (SELECT id FROM jobs LIMIT 9) x"),
    "groups": ("SELECT COUNT(*) FROM jobs GROUP BY uid", "SELECT uid FROM jobs GROUP BY uid"),
}


@pytest.mark.parametrize(
    ("count", "fetch", "lines"),
    [*((*pair, [2]) for pair in _SAME_ROWS.values()), *((*pair, []) for pair in _OTHER_ROWS.values())],
    ids=[*_SAME_ROWS, *_OTHER_ROWS],
)
def test_count_then_fetch_same_table_compares_the_rows_two_queries_read(tmp_path: Path, count: str, fetch: str, lines: list[int]):
    """`COUNT(*) FROM jobs` and `SELECT id FROM jobs WHERE stale` name one table and are two answers: `len(rows)` is not the count."""
    _write(tmp_path, "out.py", f"def scan(cur):\n    cur.execute({count!r})\n    cur.execute({fetch!r})\n")
    assert [finding.line for finding in scan_count_then_fetch_same_table(tmp_path)] == lines


@pytest.mark.parametrize(
    ("read", "lines"),
    [
        ("rows = cur.execute(ROWS).fetchall()", [6]),
        ("cur.execute(ROWS)\n    rows = cur.fetchall()", [6]),
        ("rows = list(cur.execute(ROWS))\n    other.fetchone()", [6]),
        ("row = cur.execute(ROWS).fetchone()", []),
        ("cur.execute(ROWS)\n    row = cur.fetchone()", []),
        ("row = cur.fetchone(ROWS)", []),
        ("name = cur.execute(ROWS).scalar()", []),
        ("answer = cur.execute(ROWS)\n    row = answer.fetchone()", []),
        ("answer = cur.execute(ROWS)\n    rows = answer.fetchall()", [6]),
    ],
)
def test_count_then_fetch_same_table_needs_all_rows_of_the_fetch(tmp_path: Path, read: str, lines: list[int]):
    """One row of the answer does not carry the count."""
    _write(
        tmp_path,
        "out.py",
        f"""
COUNT = "SELECT COUNT(*) FROM jobs"
ROWS = "SELECT id FROM jobs"


def scan(cur, other):
    total = cur.execute(COUNT).fetchone()[0]
    {read}
""",
    )
    assert [finding.line for finding in scan_count_then_fetch_same_table(tmp_path)] == lines


@pytest.mark.parametrize(
    ("count", "fetch", "lines"),
    [
        ("sql_count, (day,)", "sql_rows, (day,)", [6]),
        ("sql_count, (day,)", "sql_rows, (day - 1,)", []),
        ("sql_count, params=[day]", "sql_rows, params=[day]", [6]),
        ("sql_count, params=[day]", "sql_rows, params=[None]", []),
        ("f'{sql_count} AND {where}'", "f'{sql_rows} AND {where}'", [6]),
        ("f'{sql_count} AND {where}'", "f'{sql_rows} AND {other}'", []),
        ("f'{sql_count} AND {where}'", "f'{sql_rows} AND ?'", []),
    ],
)
def test_count_then_fetch_same_table_reads_parameters_and_pieces_of_the_text(tmp_path: Path, count: str, fetch: str, lines: list[int]):
    """The same text with another parameter, or with another condition put into it, reads other rows."""
    _write(
        tmp_path,
        "out.py",
        f"""
sql_count = "SELECT COUNT(*) FROM jobs WHERE day = %s"
sql_rows = "SELECT id FROM jobs WHERE day = %s"


def scan(cur, day, where, other):
    cur.execute({count})
    cur.execute({fetch})
""",
    )
    assert [finding.line for finding in scan_count_then_fetch_same_table(tmp_path)] == lines
