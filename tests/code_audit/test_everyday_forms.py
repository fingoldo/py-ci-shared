"""One row for each everyday form of a defect that a scanner once missed, and for each correct form that it once reported or that a looser rule would.

Plain respellings (a renamed import, an annotated or an unpacked assignment, a constant held in a name) need no row: conftest.py rewrites every sample of
every scanner test, these included, and asks the scanner again.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared import code_audit

from ._helpers import _write

#: ``name of the case: (scanner without its scan_, {file: source}, [(file, line) reported])``
ROWS: "dict[str, tuple[str, dict[str, str], list[tuple[str, int]]]]" = {
    "nan of another array library": (
        "nan_equality",
        {"mod.py": "import cupy\nimport torch\nimport numpy as np\na = x == cupy.nan\nb = x != torch.nan\nc = x == np.NaN\nd = x == settings.nan\n"},
        [("mod.py", 4), ("mod.py", 5), ("mod.py", 6)],
    ),
    "infinity written as float('inf')": (
        "non_neutral_except_fallback",
        {"mod.py": "def score(x):\n    try:\n        best = compute(x)\n    except Exception:\n        best = float('-inf')\n    return best\n"},
        [("mod.py", 4)],
    ),
    "a base method that names NotImplementedError in a text is no stub": (
        "override_signature_drift",
        {
            "mod.py": "class Base:\n    def run(self, job):\n        raise LookupError('no NotImplementedError here')\n\n\n"
            "class Local(Base):\n    def run(self, job, retries=0):\n        return job\n\n\n"
            "class Remote(Base):\n    def run(self, job, retries=0):\n        return job\n"
        },
        [("mod.py", 2)],
    ),
    "a decorator that is given the word cache": (
        "per_call_state_on_shared_instance",
        {
            "mod.py": "class Client:\n    async def fetch(self, url):\n        self.last_url = url\n        return url\n\n    def last(self):\n"
            "        return self.last_url\n\n\n@command('cache')\ndef make():\n    return Client()\n"
        },
        [],
    ),
    "a module patched by its dotted path": (
        "reexport_patch_target",
        {
            "pkg/__init__.py": "",
            "pkg/impl.py": "def load():\n    return 1\n",
            "pkg/api.py": "from pkg.impl import load\n",
            "tests/test_api.py": "import pkg.api\n\n\ndef test_load(monkeypatch):\n    monkeypatch.setattr(pkg.api, 'load', lambda: 2)\n",
        },
        [("tests/test_api.py", 5)],
    ),
    "while 1 is while True": (
        "retry_loops",
        {
            "mod.py": "import time\n\n\ndef poll():\n    while 1:\n        try:\n            return fetch()\n        except OSError:\n"
            "            time.sleep(1)\n"
        },
        [("mod.py", 5)],
    ),
    "two patterns tried in turn": (
        "default_via_or_trap",
        {
            "mod.py": "import re\n\n_NEW = re.compile('a')\n_OLD = re.compile('b')\n\n\ndef parse(text):\n"
            "    match = _NEW.search(text) or _OLD.search(text)\n    return match\n"
        },
        [],
    ),
    "the difference of two clock readings": (
        "wall_clock_assertion",
        {
            "test_mod.py": "import time\n\n\ndef test_fast():\n    start = time.perf_counter()\n    work()\n    end = time.perf_counter()\n"
            "    assert end - start < 0.5\n"
        },
        [("test_mod.py", 8)],
    ),
    "a point in time is no duration": (
        "wall_clock_assertion",
        {"test_mod.py": "import time\n\n\ndef test_recent():\n    hour_ago = time.time() - 3600\n    assert stamp() > hour_ago\n"},
        [],
    ),
    "a flag named in prose only": (
        "dead_cli_flags",
        {
            "cli.py": "import argparse\n\nparser = argparse.ArgumentParser()\nparser.add_argument('--depth', type=int, default=3)\nargs = parser.parse_args()\n"
            "# args.depth is not used yet\nrun()\n"
        },
        [("cli.py", 4)],
    ),
    "a flag read from vars(args) through a local": (
        "dead_cli_flags",
        {
            "cli.py": "import argparse\n\nparser = argparse.ArgumentParser()\nparser.add_argument('--depth', type=int, default=3)\n"
            "options = vars(parser.parse_args())\nrun(options['depth'])\n"
        },
        [],
    ),
    "a header by position": (
        "table_header_row_drift",
        {"mod.py": "import csv\n\n\ndef go(f):\n    out = csv.DictWriter(f, ['a', 'b'])\n    out.writerow({'a': 1, 'c': 2})\n"},
        [("mod.py", 5)],
    ),
    "a row of another writer whose header is computed": (
        "table_header_row_drift",
        {
            "mod.py": "import csv\n\n\ndef go(f, g, columns):\n    one = csv.DictWriter(f, fieldnames=['a', 'b'])\n"
            "    two = csv.DictWriter(g, fieldnames=columns)\n    one.writerow({'a': 1, 'b': 2})\n    two.writerow({'x': 1})\n"
        },
        [],
    ),
    "importorskip inside a test does not guard the module": (
        "unguarded_optional_test_imports",
        {"test_mod.py": "import pytest\n\n\ndef test_a():\n    pytest.importorskip('lightning')\n\n\nimport lightning\n"},
        [("test_mod.py", 8)],
    ),
    "a file opened by another module": (
        "unpicklable_resource_state",
        {"mod.py": "import gzip\nimport io\n\n\nclass Log:\n    def __init__(self, path):\n        self.a = io.open(path)\n        self.b = gzip.open(path)\n"},
        [("mod.py", 7), ("mod.py", 8)],
    ),
    "a domain class named like a lock": (
        "unpicklable_resource_state",
        {"mod.py": "from app.calendar import Event\n\n\nclass Day:\n    def __init__(self):\n        self.start = Event()\n"},
        [],
    ),
    "an exception raised through a local": (
        "unraised_exceptions",
        {"mod.py": "class QuotaError(Exception):\n    pass\n\n\ndef charge(code):\n    error = QuotaError('over')\n    error.code = code\n    raise error\n"},
        [],
    ),
    "the guard above the plain import is the one that runs": (
        "unreachable_import_fallback",
        {"mod.py": "import sys\n\ntry:\n    import numpy\nexcept ImportError:\n    sys.exit('numpy is needed')\nimport numpy\n"},
        [],
    ),
    "a guard below the import of the same function": (
        "unreachable_import_fallback",
        {
            "mod.py": "def parse(raw):\n    import struct\n\n    try:\n        import struct\n    except ImportError:\n        return None\n"
            "    return struct.unpack('<I', raw)\n\n\n"
            "def late(raw):\n    try:\n        import zlib\n    except ImportError:\n        return raw\n    import zlib\n\n    return zlib.decompress(raw)\n"
        },
        [("mod.py", 5)],
    ),
    "a class that stands in for the exception of a library": (
        "unraised_exceptions",
        {
            "mod.py": "try:\n    from lib import Error as LibError\nexcept ImportError:\n    class LibError(Exception):\n        pass\n\n\n"
            "def stop():\n    raise LibError('over')\n"
        },
        [],
    ),
    "a name that another release of the package may lack": (
        "unreachable_import_fallback",
        {
            "mod.py": "import typing\nfrom sklearn.metrics import r2_score\n\ntry:\n    from sklearn.metrics import root_mean_squared_error\n"
            "except ImportError:\n    root_mean_squared_error = None\ntry:\n    from typing import override\nexcept ImportError:\n    override = None\n"
        },
        [],
    ),
    "a name of this very tree has one version, a submodule can fail by itself": (
        "unreachable_import_fallback",
        {
            "pkg/__init__.py": "",
            "pkg/tools.py": "def cut():\n    pass\n",
            "mod.py": "import pkg.tools\n\ntry:\n    from pkg.tools import cut\nexcept ImportError:\n    cut = None\n"
            "try:\n    from pkg import tools\nexcept ImportError:\n    tools = None\n",
        },
        [("mod.py", 4)],
    ),
    "one optional import is enough to need the handler": (
        "unreachable_import_fallback",
        {"mod.py": "import struct\n\ntry:\n    import cupy\n    import struct\nexcept ImportError:\n    cupy = None\n"},
        [],
    ),
    "a test that deletes an attribute of its own tree": (
        "deleted_attribute_read_unconditionally",
        {
            "mod.py": "limit = 5\n",
            "test_mod.py": "import ast\n\nimport mod\n\n\ndef test_own():\n    saved = mod.limit\n    delattr(mod, 'limit')\n    mod.limit = saved\n\n\n"
            "def test_other():\n    saved = ast.unparse\n    delattr(ast, 'unparse')\n    ast.unparse = saved\n",
        },
        [("test_mod.py", 14)],
    ),
    "two conditionals that test the same thing": (
        "parameter_aliasing_mutation",
        {
            "mod.py": "def fit(train, pipe):\n    if pipe:\n        x = pipe.fit(train)\n    else:\n        x = train\n"
            "    if pipe:\n        x['a'] = 1\n    return x\n\n\n"
            "def late(train, pipe):\n    if pipe:\n        x = pipe.fit(train)\n    else:\n        x = train\n"
            "    if not pipe:\n        x['a'] = 1\n    return x\n\n\n"
            "def turned(train, pipe):\n    if pipe:\n        x = train\n    pipe = None\n    pipe = pipe or x\n"
            "    if not pipe:\n        x['a'] = 1\n    return x\n"
        },
        [("mod.py", 17), ("mod.py", 27)],
    ),
    "what an empty collection cannot pass": (
        "vacuous_empty_pattern_match",
        {
            "mod.py": "def pair(low, high):\n    bounds = (low, high)\n    return all(b is not None for b in bounds)\n\n\n"
            "def first(rows):\n    return rows[0], all(r.ok for r in rows)\n\n\n"
            "def top(rows):\n    return max(r.score for r in rows), all(r.ok for r in rows)\n\n\n"
            "def named(rows):\n    assert {r.name for r in rows} == {'a', 'b'}\n    assert all(r.ok for r in rows)\n\n\n"
            "def empty_too(rows):\n    assert sorted(rows) == []\n    best = max(rows, default=None)\n    return best, all(r.ok for r in rows)\n"
        },
        [("mod.py", 22)],
    ),
    "a comment guards nothing": (
        "vacuous_empty_pattern_match",
        {"mod.py": "def covers(text, stems):\n    # nothing to do if stems is empty\n    return all(stem in text for stem in stems)\n"},
        [("mod.py", 3)],
    ),
    "a constant reached through its module": (
        "test_asserts_against_production_constant",
        {"test_mod.py": "import prod\n\n\ndef test_delay():\n    assert prod.backoff(3) == prod.BASE_DELAY * 8\n"},
        [("test_mod.py", 5)],
    ),
    "asyncio.sleep by keyword": (
        "timing_literal_in_call",
        {"mod.py": "import asyncio\n\n\nasync def wait():\n    await asyncio.sleep(delay=7)\n"},
        [("mod.py", 5)],
    ),
    "httpx functions block, its client does not": (
        "sync_blocking_in_async",
        {
            "mod.py": "import httpx\n\n\nasync def bad(url):\n    return httpx.get(url)\n\n\nasync def good(url):\n    client = httpx.AsyncClient()\n"
            "    return await client.get(url)\n\n\ndef get(url):\n    return url\n\n\nasync def own(url):\n    return get(url)\n"
        },
        [("mod.py", 5)],
    ),
    "a parameter that can be an array is changed in place": (
        "parameter_aliasing_mutation",
        {
            "mod.py": "import numpy as np\n\n\ndef shift(x: 'float | np.ndarray', step: 'float | None'):\n    y = x\n    y += 1\n    z = step\n    z += 1\n"
            "    return y, z\n"
        },
        [("mod.py", 6)],
    ),
    "an alias changed key by key": (
        "parameter_aliasing_mutation",
        {
            "mod.py": "def count(totals, key):\n    out = totals\n    out[key] += 1\n    return out\n\n\n"
            "def drop(totals, key):\n    out = totals\n    del out[key]\n    return out\n"
        },
        [("mod.py", 3), ("mod.py", 9)],
    ),
    "pathlib.Path is no request parameter": (
        "dead_endpoint_parameters",
        {
            "mod.py": "from pathlib import Path\n\nfrom fastapi import APIRouter\n\nrouter = APIRouter()\n\n\n@router.get('/items')\n"
            "def items(folder: Path = Path('data')):\n    return []\n"
        },
        [],
    ),
    "a function of this file named like a log method": (
        "broad_except_swallows",
        {
            "mod.py": "def error(text):\n    return text\n\n\ndef load(path):\n    try:\n        return read(path)\n    except Exception:\n        pass\n\n\n"
            "def store(path):\n    try:\n        return write(path)\n    except Exception:\n        error(path)\n"
        },
        [("mod.py", 8)],
    ),
    "an attribute that setattr names": (
        "getattr_unknown_attribute",
        {
            "mod.py": "class Sheet:\n    def __init__(self):\n        setattr(self, 'rows', [])\n\n\ndef show(sheet: Sheet):\n"
            "    return getattr(sheet, 'rows', None), getattr(sheet, 'other', None)\n"
        },
        [("mod.py", 7)],
    ),
    "a class inside a class is an attribute of it": (
        "getattr_unknown_attribute",
        {"mod.py": "class Sheet:\n    class Meta:\n        frozen = True\n\n\ndef show(sheet: Sheet):\n    return getattr(sheet, 'Meta', None)\n"},
        [],
    ),
    "attributes filled through vars(self)": (
        "getattr_unknown_attribute",
        {
            "mod.py": "class Sheet:\n    def __init__(self, fields):\n        vars(self).update(fields)\n\n\ndef show(sheet: Sheet):\n"
            "    return getattr(sheet, 'rows', None)\n"
        },
        [],
    ),
    "a column that only prose writes": (
        "column_no_write_path",
        {
            "sql/jobs.sql": "CREATE TABLE IF NOT EXISTS jobs (\n    id BIGINT PRIMARY KEY,\n    score REAL,\n    state TEXT\n);\n",
            "mod.py": '# UPDATE jobs SET score = 1\nREAD = \'SELECT score, state FROM jobs\'\n\n\ndef f():\n    """Runs UPDATE jobs SET state = \'x\'."""\n',
        },
        [("sql/jobs.sql", 3), ("sql/jobs.sql", 4)],
    ),
    "text on the console in the arms of a condition": (
        "console_unicode",
        {
            "mod.py": "ARROW = '\u2192'\nprint('ok' if done else '\u2717')\nprint(f'a {ARROW} b')\nprint(f'a {ARROW!a} b')\n"
            "line = 'x'\nline = line + ARROW\nprint(line)\n"
        },
        [("mod.py", 2), ("mod.py", 3)],
    ),
    "a count and a fetch through wrappers and a class": (
        "count_then_fetch_same_table",
        {
            "mod.py": "from sqlalchemy import text\n\n\nclass Queries:\n    COUNT = 'SELECT COUNT(*) FROM jobs'\n\n\ndef load(conn):\n"
            "    total = conn.execute(text(Queries.COUNT)).scalar()\n    return total, conn.execute(statement=text('SELECT * FROM jobs')).all()\n"
        },
        [("mod.py", 9)],
    ),
    "an ORDER BY that the text takes from a constant": (
        "sql_limit_without_order_by",
        {"mod.py": "ORDER = 'ORDER BY id'\nGOOD = f'SELECT a FROM t {ORDER} LIMIT 5'\nBAD = f'SELECT a FROM t {order_of(1)} LIMIT 5'\n"},
        [("mod.py", 3)],
    ),
    "an insert whose clauses are joined": (
        "write_counted_from_input",
        {
            "mod.py": "def save(cur, rows):\n    n_saved = len(rows)\n"
            "    cur.executemany('INSERT INTO t VALUES (%s) ON CONFLICT (id) ' + 'DO UPDATE SET a = 1 WHERE t.a > 1', rows)\n    return n_saved\n"
        },
        [("mod.py", 2)],
    ),
    "a message that % or .format renders before the logger sees it": (
        "lazy_log_assertion",
        {
            "mod.py": "def run(log, n):\n    log.info('reached only %d of 5' % n)\n    log.info('stopped after {} steps'.format(n))\n"
            "    log.info(msg='waited %d times', extra=n)\n",
            "test_mod.py": "def test_run(log):\n    assert 'reached only 3 of 5' in str(log.info.call_args_list)\n"
            "    assert 'stopped after 3 steps' in str(log.info.call_args_list)\n    assert 'waited 3 times' in str(log.info.call_args_list)\n",
        },
        [("test_mod.py", 4)],
    ),
    "a field written by += and by an annotated assignment": (
        "record_field_flow",
        {
            "mod.py": "def f(rec):\n    rec['total_rows'] = 1\n    rec['total_row'] += 1\n    rec['total_raws']: int = 2\n"
            "    return rec.get('total_row', 0), rec.get('total_raws', 0), rec.get('totals_rows', 0)\n"
        },
        [("mod.py", 5)],
    ),
    "a debug line does not make a silent default good": (
        "broad_except_swallows",
        {
            "mod.py": "def load(path):\n    try:\n        return read(path)\n    except Exception as exc:\n"
            "        text = 'Could not read %s'\n        logger.debug(text, exc)\n\n\n"
            "def size(path):\n    try:\n        found = read(path)\n    except Exception as exc:\n"
            "        found = None\n        logger.debug('no file: %s, %s', exc, found)\n    return found\n"
        },
        [("mod.py", 12)],
    ),
    "a label is no setting, with a name or without": (
        "default_via_or_trap",
        {"mod.py": "NO_NAME = 'none'\nSTEPS = 5\n\n\ndef show(names, steps):\n    return ', '.join(names) or NO_NAME, steps or STEPS\n"},
        [("mod.py", 6)],
    ),
    "a reading of an object known by a protocol": (
        "getattr_unknown_attribute",
        {
            "mod.py": "from __future__ import annotations\n\nfrom typing import Generic, Protocol, TypeVar\n\nT = TypeVar('T')\n\n\n"
            "class Provider(Protocol):\n    def ask(self, text): ...\n\n\nclass Local(Provider):\n    def ask(self, text):\n        return text\n\n\n"
            "class Box(Generic[T]):\n    pass\n\n\n"
            "def show(provider: Provider | None, local: Local, box: Box):\n    a = getattr(provider, 'last_cost', None)\n"
            "    b = getattr(local, 'last_price', None)\n    return a, b, getattr(box, 'content', None)\n"
        },
        [("mod.py", 23), ("mod.py", 24)],
    ),
    "an attribute that a base from another package brings": (
        "getattr_unknown_attribute",
        {
            "mod.py": "import threading\n\nfrom sklearn.base import BaseEstimator\n\n\nclass FitSteps:\n    def start(self):\n"
            "        return getattr(self, 'n_features_in_', None)\n\n\nclass Model(FitSteps, BaseEstimator):\n    pass\n\n\n"
            "class Worker(threading.Thread):\n    def stop(self):\n        return getattr(self, '_target', None)\n\n\n"
            "class QuotaError(ValueError):\n    def show(self):\n        return getattr(self, 'args', ()), getattr(self, 'reasons', ())\n"
        },
        [("mod.py", 22)],
    ),
    "a field of a dataclass that is derived from the annotated one": (
        "getattr_literal_on_known_dataclass",
        {
            "mod.py": "from dataclasses import dataclass\n\nfrom pydantic import BaseModel\n\n\n@dataclass\nclass Event:\n    at: float\n\n\n"
            "@dataclass\nclass UserEvent(Event):\n    user_id: int\n\n\n@dataclass\nclass Row(BaseModel):\n    a: int\n\n\n"
            "def show(event: Event, row: Row):\n    return getattr(event, 'user_id', None), getattr(row, 'model_extra', None)\n\n\n"
            "def typo(event: Event):\n    return getattr(event, 'user', None)\n"
        },
        [("mod.py", 26)],
    ),
    "a collection made for each number of a range": (
        "vacuous_empty_pattern_match",
        {
            "test_mod.py": "def test_all():\n    specs = [build(i) for i in range(4)]\n    assert all(spec.ok for spec in specs)\n\n\n"
            "def test_some(n):\n    specs = [build(i) for i in range(n)]\n    assert all(spec.ok for spec in specs)\n\n\n"
            "def test_few():\n    specs = [build(i) for i in range(4) if usable(i)]\n    assert all(spec.ok for spec in specs)\n"
        },
        [("test_mod.py", 8), ("test_mod.py", 13)],
    ),
    "a test function runs once": (
        "uncached_constant_cost_probe",
        {
            "tests/test_mod.py": "import subprocess\n\n\ndef has_git():\n    return subprocess.run(['git', 'version']).returncode == 0\n\n\n"
            "def test_git():\n    assert subprocess.run(['git', 'status']).returncode == 0\n",
            "mod.py": "import shutil\n\n\ndef test_tool():\n    return shutil.which('git')\n",
        },
        [("mod.py", 5), ("tests/test_mod.py", 5)],
    ),
    "a configuration value behind a longer chain": (
        "docstring_numbers_moved_to_config",
        {
            "mod.py": 'def prune(rows):\n    """Stops after 25 rows."""\n    limit = cfg().section(\'prune\').get(\'limit\')\n    return rows[:limit]\n',
        },
        [("mod.py", 1)],
    ),
}


@pytest.mark.parametrize("case", ROWS)
def test_the_scanner_judges_the_code(case: str, tmp_path: Path) -> None:
    name, files, expected = ROWS[case]
    for rel, source in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        _write(tmp_path, rel, source)
    found = getattr(code_audit, f"scan_{name}")(tmp_path)
    assert sorted((finding.file, finding.line) for finding in found) == expected
