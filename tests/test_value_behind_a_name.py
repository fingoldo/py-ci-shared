"""A gate judges a value that stands behind a name like the value written in place, and says nothing about a name whose value the file does not show.

``sql = "UPDATE ..."`` above ``execute(sql)`` is the statement, ``MODE = "w"`` is the mode. Each row is one small module, the gate that reads it and whether it
reports something. The rewrites of tests/test_gate_teeth_spellings.py cover the canaries; here are the forms that a canary does not have.
"""

from __future__ import annotations

import importlib
import textwrap
from pathlib import Path
from typing import Callable

import pytest

TREE = "__global__ void rowsum(const double* x) { int nt = blockDim.x; for (int s = nt >> 1; s > 0; s >>= 1) { sh[0] += sh[s]; } }"


def _finder(gate: str, function: str, **options: object) -> "Callable[[Path], object]":
    """*function* of the gate module *gate*, on every file of a folder."""
    return lambda root: getattr(importlib.import_module(f"py_ci_shared.{gate}"), function)(root, **options)


GATES: "dict[str, Callable[[Path], object]]" = {
    "raw_write_row_count": _finder("raw_write_row_count", "find_raw_write_row_count", use_git=False),
    "psycopg2_param_arity": _finder("psycopg2_param_arity", "find_psycopg2_param_arity", use_git=False),
    "lf_file_writes": _finder("lf_file_writes", "find_crlf_writes", use_git=False),
    "numba_seed_range": _finder("numba_seed_range", "find_wide_numba_seeds", use_git=False),
    "wallclock_test_waits": _finder("wallclock_test_waits", "find_wallclock_test_waits"),
    "no_xfail_to_defer": lambda root: _finder("no_xfail_to_defer", "find_xfail_to_defer", xfail_strict=True, use_git=False)(root)[0],  # type: ignore[index]
    "fail_message_quality": lambda root: importlib.import_module("py_ci_shared.fail_message_quality").fail_message_problems(sorted(root.rglob("*.py")))[1],
    "cuda_tree_reduction_block": _finder("cuda_tree_reduction_block", "find_cuda_tree_reduction_block", use_git=False),
    "cuda_hw_tuned_literals": _finder("cuda_hw_tuned_literals", "find_cuda_hw_tuned_literals", use_git=False),
    "git_child_env": _finder("git_child_env", "find_unscrubbed_git_spawns"),
    "unpruned_tree_walk": _finder("unpruned_tree_walk", "find_unpruned_tree_walk", use_git=False),
    "unsafe_deserialization": _finder("unsafe_deserialization", "find_unsafe_deserialization", use_git=False),
    "polars_null_equality": _finder("polars_null_equality", "find_polars_null_equality", use_git=False),
}

#: Gate -> what stands above every module of its rows.
HEAD = {
    "psycopg2_param_arity": 'SQL = "UPDATE jobs SET a = %s WHERE b = %s"\n',
    "numba_seed_range": "import random, struct\nfrom mylib import set_numba_random_seed\n",
    "wallclock_test_waits": "import asyncio, time\n",
    "no_xfail_to_defer": "import pytest\nfrom texts import WHY_ELSEWHERE\n",
    "fail_message_quality": "import pytest\n",
    "cuda_tree_reduction_block": f'import cupy as cp\nfrom pyutilz.performance.gpu_hw_launch import block_size_for\nSRC = """{TREE}"""\n',
    "cuda_hw_tuned_literals": "import cupy as cp\n",
    "git_child_env": "import subprocess\nfrom subprocess import run as start\n",
    "unsafe_deserialization": "import pickle\n",
    "polars_null_equality": "import polars as pl\n",
}

ROWS = [
    # ---- the statement of a write: a constant of the module, a local, what wraps it, by keyword, with a part known only at run time
    ("raw_write_row_count", 'SQL = "DELETE FROM t"\ndef f(c):\n    c.execute(SQL)\n', True),
    ("raw_write_row_count", 'def f(c, key):\n    sql = f"UPDATE t SET a = 1 WHERE k = {key}"\n    again = sql\n    c.execute(again)\n', True),
    (
        "raw_write_row_count",
        'from sqlalchemy import text as sa_text\ndef f(c):\n    sql = "UPDATE t SET a = 1"\n    statement = sa_text(sql)\n    c.execute(statement)\n',
        True,
    ),
    ("raw_write_row_count", 'def f(c, n):\n    c.execute(text("UPDATE t SET a = :n").bindparams(n=n))\n', True),
    ("raw_write_row_count", 'def f(c, name):\n    c.execute(SQL("DELETE FROM {}").format(name))\n', True),
    ("raw_write_row_count", 'def f(c, name):\n    c.execute("DELETE FROM %s" % name)\n', True),
    ("raw_write_row_count", 'def f(c):\n    c.execute(statement=text("DELETE FROM t"))\n', True),
    ("raw_write_row_count", 'HEAD = "UPDATE "\ndef f(c, table):\n    c.execute(HEAD + table + " SET a = 1")\n', True),
    ("raw_write_row_count", 'SQL = "SELECT 1"\ndef f(c):\n    c.execute(SQL)\n', False),
    ("raw_write_row_count", 'def f(c, some):\n    sql = "SELECT 1"\n    if some:\n        sql = "DELETE FROM t"\n    c.execute(sql)\n', False),
    ("raw_write_row_count", "def f(c, sql):\n    c.execute(sql)\n", False),
    ("raw_write_row_count", "sql = sql.strip()\ndef f(c):\n    c.execute(sql)\n", False),
    ("raw_write_row_count", 'def f(c):\n    sql = "DELETE FROM t"\n    return c.execute(sql).rowcount\n', False),
    # ---- the statement and the parameters of a psycopg2 call; a list or a dict behind a name may be filled later
    ("psycopg2_param_arity", "def f(c, a):\n    c.execute(SQL, (a,))\n", True),
    ("psycopg2_param_arity", 'def f(c, a):\n    sql = "SELECT %s, %s"\n    c.execute(sql, (a,))\n', True),
    ("psycopg2_param_arity", 'T = "jobs"\ndef f(c, a):\n    c.execute(f"SELECT %s, %s FROM {T}", (a,))\n', True),
    ("psycopg2_param_arity", "def f(c, a):\n    params = (a,)\n    c.execute(SQL, params)\n", True),
    ("psycopg2_param_arity", "def f(c, a):\n    c.execute(query=SQL, vars=(a,))\n", True),
    ("psycopg2_param_arity", "def f(c, a, b):\n    params = (a, b)\n    c.execute(SQL, params)\n", False),
    ("psycopg2_param_arity", "def f(c, a, b):\n    params = [a]\n    params.append(b)\n    c.execute(SQL, params)\n", False),
    ("psycopg2_param_arity", 'def f(c, a, t):\n    c.execute(f"SELECT %s, %s FROM {t}", (a,))\n', False),
    ("psycopg2_param_arity", 'def f(c, a, two):\n    sql = "SELECT %s"\n    if two:\n        sql += ", %s"\n    c.execute(sql, (a, a))\n', False),
    # ---- the mode of a file
    ("lf_file_writes", 'def f(text):\n    mode = "w"\n    open("run.sh", mode).write(text)\n', True),
    ("lf_file_writes", 'MODE = "a"\ndef f(text):\n    open("run.sh", mode=MODE).write(text)\n', True),
    ("lf_file_writes", 'def f(text):\n    mode = "wb"\n    open("run.sh", mode).write(text)\n', False),
    ("lf_file_writes", 'def f(text, mode):\n    open("run.sh", mode).write(text)\n', False),
    # ---- the width of a seed
    ("numba_seed_range", "BITS = 64\ndef f():\n    set_numba_random_seed(random.getrandbits(BITS))\n", True),
    ("numba_seed_range", "TOP = 2**64\ndef f():\n    set_numba_random_seed(random.randrange(0, TOP - 1))\n", True),
    ("numba_seed_range", 'def f(raw):\n    layout = "<Q"\n    set_numba_random_seed(struct.unpack(layout, raw)[0])\n', True),
    ("numba_seed_range", "BITS = 63\ndef f():\n    set_numba_random_seed(random.getrandbits(BITS))\n", False),
    ("numba_seed_range", "LOW = 2**63 - 1\ndef f():\n    set_numba_random_seed(random.getrandbits(64) & LOW)\n", False),
    ("numba_seed_range", "BITS = BITS + BITS\ndef f():\n    set_numba_random_seed(random.getrandbits(BITS))\n", False),
    ("numba_seed_range", "def f(bits):\n    set_numba_random_seed(random.getrandbits(bits))\n", False),
    # ---- how long a test sleeps
    ("wallclock_test_waits", "NOTHING = 0\ndef test_a():\n    time.sleep(NOTHING)\n    asyncio.sleep(delay=NOTHING)\n", False),
    ("wallclock_test_waits", "A_BIT = 0.5\ndef test_a():\n    time.sleep(A_BIT)\n", True),
    # ---- why a test is skipped, whether an xfail is strict
    ("no_xfail_to_defer", 'WHY = "our cache is wrong"\ndef test_a():\n    pytest.skip(WHY)\n', True),
    ("no_xfail_to_defer", 'def test_a():\n    why = "our cache"\n    pytest.skip(f"{why} is wrong")\n', True),
    ("no_xfail_to_defer", 'ALWAYS = True\n@pytest.mark.skipif(ALWAYS, reason="our cache is wrong")\ndef test_a():\n    pass\n', True),
    ("no_xfail_to_defer", 'STRICT = False\n@pytest.mark.xfail(reason="a flaky cache", strict=STRICT)\ndef test_a():\n    pass\n', True),
    ("no_xfail_to_defer", 'WHY = "numba 0.60 drops the dtype"\ndef test_a():\n    pytest.skip(WHY)\n', False),
    ("no_xfail_to_defer", "def test_a():\n    pytest.skip(WHY_ELSEWHERE)\n", False),
    ("no_xfail_to_defer", 'def test_a():\n    pytest.skip(f"{WHY_ELSEWHERE} | measured")\n', False),
    ("no_xfail_to_defer", 'def test_a(probe):\n    reason = probe("cache")\n    pytest.skip(reason)\n', False),
    # ---- what pytest.fail says
    ("fail_message_quality", 'def test_a():\n    text = "it is broken"\n    pytest.fail(text)\n', True),
    ("fail_message_quality", 'TEXT = "it is broken; run make"\ndef test_a():\n    pytest.fail(reason=TEXT)\n', False),
    ("fail_message_quality", 'def test_a(more):\n    text = "it is broken"\n    text += more\n    pytest.fail(text)\n', False),
    ("fail_message_quality", 'def test_a(more):\n    text = f"it is broken: {more}"\n    pytest.fail(text)\n', False),
    # ---- which kernel a block size is for, and where the width goes
    (
        "cuda_tree_reduction_block",
        'NAME = "rowsum"\ndef f(n):\n    kernel = cp.RawKernel(SRC, NAME)\n    width = block_size_for(kernel, n)\n    return width\n',
        True,
    ),
    ("cuda_tree_reduction_block", 'def f(n):\n    kernel = cp.RawKernel(SRC, "rowsum")\n    kernel((1,), (block_size_for(kernel, n),), (n,))\n', True),
    ("cuda_tree_reduction_block", 'def f(n):\n    kernel = cp.RawKernel(SRC, "rowsum")\n    return block_size_for(kernel, n)\n', True),
    ("cuda_tree_reduction_block", 'POW2 = False\ndef f(n):\n    kernel = cp.RawKernel(SRC, "rowsum")\n    return block_size_for(kernel, n, pow2=POW2)\n', True),
    ("cuda_tree_reduction_block", 'POW2 = True\ndef f(n):\n    kernel = cp.RawKernel(SRC, "rowsum")\n    return block_size_for(kernel, n, pow2=POW2)\n', False),
    (
        "cuda_tree_reduction_block",
        'def f(n):\n    kernel = cp.RawKernel(SRC, "rowsum")\n    kernel((1,), (min(256, block_size_for(kernel, n)),), (n,))\n',
        False,
    ),
    (
        "cuda_tree_reduction_block",
        (
            'def f(n):\n    kernel = cp.RawKernel(SRC, "rowsum")\n    width, rest = block_size_for(kernel, n), n\n'
            "    width = 1 << width.bit_length() - 1\n    return width, rest\n"
        ),
        False,
    ),
    # ---- what stands in for a device value; a name that says what it holds is reported where it is bound, once
    ("cuda_hw_tuned_literals", 'def f(props):\n    key, other = "MultiProcessorCount", 48\n    return props.get(key, other)\n', True),
    ("cuda_hw_tuned_literals", 'KEY = "MultiProcessorCount"\ndef f(props):\n    return props[KEY] or 48\n', True),
    ("cuda_hw_tuned_literals", 'KEY = "MultiProcessorCount"\ndef f(props):\n    return props[KEY] * 8\n', True),
    ("cuda_hw_tuned_literals", 'NOTHING = 0\ndef f(props):\n    return props.get("MultiProcessorCount", NOTHING)\n', False),
    ("cuda_hw_tuned_literals", 'OTHER = 48  # hw-ok: only shown in a report\ndef f(props):\n    return props.get("MultiProcessorCount", OTHER)\n', False),
    ("cuda_hw_tuned_literals", 'def f(props, other):\n    return props.get("MultiProcessorCount", other)\n', False),
    # ---- the command and the environment of a git child
    ("git_child_env", 'def test_a(repo):\n    command = ["git", "status"]\n    subprocess.run(command, cwd=repo)\n', True),
    ("git_child_env", 'GIT = "git"\ndef test_a(repo):\n    subprocess.check_output(args=[GIT, "status"], cwd=repo)\n', True),
    ("git_child_env", 'def test_a(repo):\n    start(["git", "status"], cwd=repo)\n', True),
    (
        "git_child_env",
        (
            'def test_a(repo, environ):\n    env = {k: v for k, v in environ.items() if not k.startswith("GI" "T_")}\n'
            '    subprocess.run(["git", "status"], env=env)\n'
        ),
        False,
    ),
    ("git_child_env", 'def test_a(repo):\n    command = ["make", "git"]\n    subprocess.run(command, cwd=repo)\n', False),
    ("git_child_env", "def test_a(repo, command):\n    subprocess.run(command, cwd=repo)\n", False),
    # ---- the pattern of a walk, and the evidence that it is pruned
    ("unpruned_tree_walk", 'PATTERN = "**/*.py"\ndef f(root):\n    """root: the repository root."""\n    return list(root.glob(PATTERN))\n', True),
    ("unpruned_tree_walk", 'def f(root, ext):\n    """root: the repository root."""\n    return list(root.glob(f"**/*.{ext}"))\n', True),
    ("unpruned_tree_walk", 'PATTERN = "*.py"\ndef f(root):\n    """root: the repository root."""\n    return list(root.glob(PATTERN))\n', False),
    (
        "unpruned_tree_walk",
        'def f(root):\n    """root: the repository root."""\n    return [p for p in root.rglob("*") if ".claude/work" "trees" not in str(p)]\n',
        False,
    ),
    # ---- an unpickler that a name holds
    ("unsafe_deserialization", "def f(stream):\n    reader = pickle.Unpickler(stream)\n    return reader.load()\n", True),
    ("unsafe_deserialization", "def f(stream, reader):\n    return reader.load()\n", False),
    # ---- polars expressions that a name holds, a parameter that is made one, and what is no polars value any more
    ("polars_null_equality", 'def f(df):\n    a = pl.col("a")\n    return df.filter(a == None)\n', True),
    ("polars_null_equality", 'def f(df):\n    a = pl.col("a")\n    b = a.cast(int)\n    return df.filter(b.eq(pl.lit(None)))\n', True),
    ("polars_null_equality", 'def f(df, name):\n    name = pl.col(name)\n    return df.filter(name.is_in([None, 1]))\n', True),
    ("polars_null_equality", 'def f(df):\n    a = pl.col("a")\n    low, high = a.min(), pl.col("a").max()\n    return df.select(low == high)\n', True),
    ("polars_null_equality", 'def f(df, a):\n    return df.filter(a == None)\n', False),
    ("polars_null_equality", 'def f(df):\n    values = df.get_column("a").to_numpy()\n    return values.min() == values.max()\n', False),
    ("polars_null_equality", "def f(values):\n    values = values.sort()\n    return values.min() == values.max()\n", False),
]  # fmt: skip


@pytest.mark.parametrize(("gate", "body", "reported"), ROWS, ids=[f"{gate}-{at}" for at, (gate, _, _) in enumerate(ROWS)])
def test_a_value_behind_a_name(tmp_path: Path, gate: str, body: str, reported: bool) -> None:
    file = tmp_path / ("tests/test_m.py" if gate in {"wallclock_test_waits", "git_child_env", "no_xfail_to_defer", "fail_message_quality"} else "pkg/m.py")
    file.parent.mkdir()
    file.write_text(HEAD.get(gate, "") + textwrap.dedent(body), encoding="utf-8")
    found = GATES[gate](tmp_path)
    assert bool(found) is reported, found


def test_every_gate_has_a_row_that_is_reported_and_one_that_is_not() -> None:
    assert {(gate, reported) for gate, _, reported in ROWS} == {(gate, reported) for gate in GATES for reported in (True, False)}


@pytest.mark.parametrize("body", ["_SM_COUNT = 48\n", "_SM_COUNT = 48  # hw-ok: only shown in a report\n"], ids=["bare", "accepted"])
def test_a_card_value_under_a_name_that_says_so_is_reported_where_it_is_bound(tmp_path: Path, body: str) -> None:
    from py_ci_shared.cuda_hw_tuned_literals import find_cuda_hw_tuned_literals

    (tmp_path / "m.py").write_text(f"import cupy as cp\n{body}def f(props):\n    return props.get('MultiProcessorCount', _SM_COUNT)\n", encoding="utf-8")
    assert [finding.line for finding in find_cuda_hw_tuned_literals(tmp_path, use_git=False)] == ([] if "hw-ok" in body else [2])
