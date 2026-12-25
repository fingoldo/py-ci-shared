"""A primitive held in a container, a count beside a fetch of one row, a class that answers for more than it declares, and output that is no console."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.code_audit.async_primitive_reinit import scan_async_primitive_reinit_per_call
from py_ci_shared.code_audit.console_unicode import scan_console_unicode
from py_ci_shared.code_audit.count_then_fetch_same_table import scan_count_then_fetch_same_table
from py_ci_shared.code_audit.getattr_literal_on_known_dataclass import scan_getattr_literal_on_known_dataclass
from py_ci_shared.code_audit.getattr_unknown_attribute import scan_getattr_unknown_attribute


def _found(scan, tmp_path: Path, source: str) -> int:
    (tmp_path / "m.py").write_text(source, encoding="utf-8")
    return len(scan(tmp_path))


_FAN_OUT = """import asyncio

async def run(cfg, jobs):
    sems = {op: asyncio.Semaphore(n) for op, n in cfg.items()}

    async def one(job):
        async with sems[job.op]:
            return await job()

    return await asyncio.gather(*[one(j) for j in jobs])
"""
_KEPT = """import asyncio

class Worker:
    def __init__(self, n, lock, keys):
        self._s = asyncio.Semaphore(n) if n else None
        self._l = lock or asyncio.Lock()
        self._ls = {k: asyncio.Lock() for k in keys}
"""
_CACHED = """import asyncio
import functools

@functools.lru_cache(maxsize=None)
def get_lock():
    return asyncio.Lock()
"""
_FOREVER = """import asyncio

async def serve():
    await asyncio.Event().wait()
"""


@pytest.mark.parametrize("source", [_FAN_OUT, _KEPT, _CACHED, _FOREVER])
def test_a_primitive_that_is_kept_cached_or_waited_on_is_not_reported(tmp_path, source):
    assert _found(scan_async_primitive_reinit_per_call, tmp_path, source) == 0


def test_a_factory_of_primitives_and_a_local_lock_are_still_reported(tmp_path):
    source = (
        "import asyncio\n\nclass A:\n    def __init__(self):\n        self.make = lambda: asyncio.Lock()\n"
        "\nasync def f():\n    async with asyncio.Lock():\n        pass\n"
    )
    assert _found(scan_async_primitive_reinit_per_call, tmp_path, source) == 2


_COUNT = "'SELECT count(*) FROM t'"
_ROWS = "'SELECT a FROM t'"


@pytest.mark.parametrize(
    "body",
    [
        "    n = await db.execute(COUNT)\n    result = await db.execute(ROWS)\n    return n, result.fetchone()\n",
        "    n = await db.execute(COUNT)\n    return n, (await db.execute(ROWS)).first()\n",
        "    n = db.execute(COUNT)\n    return n, db.execute(ROWS).scalars().first()\n",
        "    n = db.execute(COUNT)\n    return n, db.execute(ROWS).mappings().first()\n",
        "    n = db.execute(COUNT)\n    return n, next(db.execute(ROWS), None)\n",
        "    n = db.execute(COUNT)\n    cur = db.execute(ROWS)\n    return n, cur.fetchmany(50)\n",
        "    if db.short:\n        return db.execute(COUNT)\n    return db.execute(ROWS)\n",
        "    if db.short:\n        return db.execute(COUNT)\n    else:\n        return db.execute(ROWS)\n",
        "    return db.src.execute(COUNT), db.dst.execute(ROWS)\n",
        "    n = db.execute(COUNT)\n    db.execute('DELETE FROM t')\n    return n, db.execute(ROWS)\n",
    ],
)
def test_one_row_one_branch_another_database_or_a_write_between(tmp_path, body):
    source = "async def f(db):\n" + body.replace("COUNT", _COUNT).replace("ROWS", _ROWS)
    assert _found(scan_count_then_fetch_same_table, tmp_path, source) == 0


@pytest.mark.parametrize(
    "body",
    [
        "    n = db.execute(COUNT)\n    return n, db.execute(ROWS).scalars().all()\n",
        "    if db.short:\n        db.log()\n    n = db.execute(COUNT)\n    return n, db.execute(ROWS)\n",
    ],
)
def test_a_count_beside_all_the_rows_is_still_reported(tmp_path, body):
    source = "async def f(db):\n" + body.replace("COUNT", _COUNT).replace("ROWS", _ROWS)
    assert _found(scan_count_then_fetch_same_table, tmp_path, source) == 1


@pytest.mark.parametrize(
    "source",
    [
        (
            "class A:\n    def put(self, v):\n        object.__setattr__(self, '_digest', v)\n"
            "\n    def get(self):\n        return getattr(self, '_digest', None)\n"
        ),
        "class Proxy:\n    def __getattr__(self, name):\n        return 1\n\ndef f(p: Proxy):\n    return getattr(p, 'colour', None)\n",
        "import threading\n\nclass Thread(threading.Thread):\n    def f(self):\n        return getattr(self, '_target', None)\n",
    ],
)
def test_names_that_a_class_gets_without_declaring_them(tmp_path, source):
    assert _found(scan_getattr_unknown_attribute, tmp_path, source) == 0


def test_a_dataclass_that_takes_computed_names(tmp_path):
    source = (
        "from dataclasses import dataclass\n\n@dataclass\nclass Config:\n    size: int = 0\n\n    def load(self, d):\n        for k, v in d.items():\n"
        "            setattr(self, k, v)\n\ndef f(c: Config):\n    return getattr(c, 'colour', None)\n"
    )
    assert _found(scan_getattr_literal_on_known_dataclass, tmp_path, source) == 0


@pytest.mark.parametrize(
    "source",
    [
        "def f(p):\n    with open(p, 'w', encoding='utf-8') as fh:\n        print('a \\u2192 b', file=fh)\n",
        "def f(out):\n    print('a \\u2192 b', file=out)\n",
        "import sys\n\nfor stream in (sys.stdout, sys.stderr):\n    stream.reconfigure(encoding='utf-8')\nprint('a \\u2192 b')\n",
        "import io\nimport sys\n\nsys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')\nprint('a \\u2192 b')\n",
        "import sys\n\nsys.stdout.reconfigure(errors='backslashreplace')\nprint('a \\u2192 b')\n",
    ],
)
def test_output_that_cannot_fail_on_a_console(tmp_path, source):
    assert _found(scan_console_unicode, tmp_path, source) == 0


@pytest.mark.parametrize(
    "source",
    ["print('a \\u2192 b', file=None)\n", "import sys\n\nsys.stdout.reconfigure(errors='strict')\nprint('a \\u2192 b')\n"],
)
def test_output_that_can_fail_is_still_reported(tmp_path, source):
    assert _found(scan_console_unicode, tmp_path, source) == 1
