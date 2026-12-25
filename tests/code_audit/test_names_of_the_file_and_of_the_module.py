"""A name means what the file says it means: a foreign class is not the tree's one of the same name, and a local alias is still the object it is called here."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.code_audit.column_no_write_path import scan_column_no_write_path
from py_ci_shared.code_audit.count_then_fetch_same_table import scan_count_then_fetch_same_table
from py_ci_shared.code_audit.dead_endpoint_params import scan_dead_endpoint_parameters
from py_ci_shared.code_audit.docstring_numbers_moved_to_config import scan_docstring_numbers_moved_to_config
from py_ci_shared.code_audit.effect_flag_outside_its_effect import scan_effect_flag_outside_its_effect
from py_ci_shared.code_audit.getattr_literal_on_known_dataclass import scan_getattr_literal_on_known_dataclass
from py_ci_shared.code_audit.getattr_unknown_attribute import scan_getattr_unknown_attribute
from py_ci_shared.code_audit.llm_max_tokens_cap import scan_llm_call_missing_max_tokens_cap

_GETATTR = [scan_getattr_literal_on_known_dataclass, scan_getattr_unknown_attribute]
_MODELS = "from dataclasses import dataclass\n\n\n@dataclass\nclass Message:\n    text: str\n\n\n@dataclass\nclass Other:\n    stop_reason: str\n"


def _tree(root: Path, files: "dict[str, str]", encoding: str = "utf-8") -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(text.encode(encoding))
    return root


@pytest.mark.parametrize("scan", _GETATTR)
@pytest.mark.parametrize(
    "use",
    [
        "from anthropic.types import Message as AnthropicMessage\n\n\ndef f(m: AnthropicMessage):\n    return getattr(m, 'gone', None)\n",
        "import anthropic\n\n\ndef f(m: 'anthropic.types.Message'):\n    return getattr(m, 'gone', None)\n",
        "import ort\n\n\ndef f():\n    m = ort.Message()\n    return getattr(m, 'gone', None)\n",
        "from lib import Message as LibMessage\n\n\nclass W(LibMessage):\n    def f(self):\n        return getattr(self, 'gone', None)\n",
        "import lib\nfrom models import Message\n\n\ndef f(p: Message | None = None):\n    p = lib.wrap(p)\n    return getattr(p, 'gone', None)\n",
    ],
    ids=["an alias", "a dotted name", "a constructor", "a base", "a rebound parameter"],
)
def test_an_object_from_elsewhere_is_not_judged_by_a_namesake_in_the_tree(tmp_path, scan, use):
    assert scan(_tree(tmp_path, {"models.py": _MODELS, "use.py": use})) == []


@pytest.mark.parametrize("scan", _GETATTR)
@pytest.mark.parametrize("module", ["models", "pkg.models", "app.models"])
def test_a_class_of_the_tree_is_still_judged_under_each_name_of_its_module(tmp_path, scan, module):
    use = f"from {module} import Message as Mine\n\n\ndef f(m: Mine, p: Mine | None = None):\n    p = p or None\n    return getattr(m, 'gone', None)\n"
    assert len(scan(_tree(tmp_path / "app", {"src/pkg/models.py": _MODELS, "models.py": _MODELS, "use.py": use}))) == 1


_TABLE = "CREATE TABLE runs (\n    id bigint PRIMARY KEY,\n    retries integer\n);\n"
_READER = "cur.execute('SELECT retries FROM runs')\n"


@pytest.mark.parametrize(
    "writer",
    [
        '_COLS = "id, retries"\n_INSERT = f"INSERT INTO runs ({_COLS}) VALUES (%s, %s)"\n',
        (
            "def save(cur, row):\n    values = {'retries': row.retries}\n    # one row per run\n"
            "\n    cur.execute(f\"INSERT INTO runs ({', '.join(values)}) VALUES (%s)\")\n"
        ),
        '@query("UPDATE runs SET retries = $1")\ndef finish(retries):\n    ...\n',
        'class Store:\n    @query("UPDATE runs SET retries = $1")\n    def finish(self, retries):\n        ...\n',
    ],
    ids=["two statements", "a comment between them", "a decorator", "a decorated method"],
)
def test_a_write_is_found_where_it_stands(tmp_path, writer):
    assert scan_column_no_write_path(_tree(tmp_path, {"sql/a.sql": _TABLE, "r.py": _READER, "w.py": writer})) == []


def test_a_write_in_another_function_does_not_cover_the_column(tmp_path):
    writer = "def a(row):\n    names = ['retries']\n    return names\n\n\ndef b(cur):\n    cur.execute('INSERT INTO runs (id) VALUES (1)')\n"
    assert [f.check for f in scan_column_no_write_path(_tree(tmp_path, {"sql/a.sql": _TABLE, "r.py": _READER, "w.py": writer}))] == ["column_no_write_path"]


def test_a_file_in_another_encoding_is_read_as_python_reads_it(tmp_path):
    _tree(tmp_path, {"sql/a.sql": _TABLE, "r.py": _READER})
    _tree(tmp_path, {"w.py": "# -*- coding: cp1251 -*-\nTITLE = 'привет, мир'\nQ = 'INSERT INTO runs (retries) VALUES (1)'\n"}, "cp1251")
    assert scan_column_no_write_path(tmp_path) == []


@pytest.mark.parametrize(
    "second",
    ["SELECT a\\n FROM t  -- one row per day", "/* rows */ SELECT a FROM t", "SELECT a FROM t FOR UPDATE", "SELECT a FROM t ORDER BY a"],
)
def test_a_comment_or_a_lock_does_not_make_another_row_set(tmp_path, second):
    code = f"def f(cur):\n    n = cur.execute('SELECT count(*) FROM t').fetchone()[0]\n    rows = cur.execute('{second}').fetchall()\n    return n, rows\n"
    assert len(scan_count_then_fetch_same_table(_tree(tmp_path, {"m.py": code}))) == 1


@pytest.mark.parametrize("imported", ["from app.log import LOG as logger", "from app.log import root_logger as log", "from app.log import LOG"])
def test_a_logger_under_any_name_is_a_logger(tmp_path, imported):
    name = imported.rsplit(" ", 1)[1]
    code = (
        f"{imported}\n\n\ndef run(names, verbose=False):\n    seen = set()\n    for name in names:\n"
        f"        if verbose:\n            {name}.info(name)\n        seen.add(name)\n"
    )
    found = scan_effect_flag_outside_its_effect(_tree(tmp_path, {"m.py": code}))
    assert found == []


@pytest.mark.parametrize(
    ("scan", "code"),
    [
        (
            scan_docstring_numbers_moved_to_config,
            'from app.conf import CONF as config\n\n\ndef prune(rows):\n    """Stops after 25 rows."""\n    limit = config["limit"]\n    return rows[:limit]\n',
        ),
        (
            scan_docstring_numbers_moved_to_config,
            'import app_settings as settings\n\n\ndef prune(rows):\n    """Stops after 25 rows."""\n    return rows[: settings.get("limit")]\n',
        ),
        (scan_dead_endpoint_parameters, "from app.params import QueryParam as Query\n\n\n@router.get('/x')\ndef f(a: int, limit: int = Query(10)):\n    return a\n"),
        (
            scan_llm_call_missing_max_tokens_cap,
            "from app.llm import build as get_llm_provider\n\n\ndef f(p):\n    m = get_llm_provider('x')\n    return m.generate(p)\n",
        ),
    ],
    ids=["config", "settings", "a request parameter", "a provider"],
)
def test_an_object_under_the_name_that_says_what_it_is(tmp_path, scan, code):
    assert len(scan(_tree(tmp_path, {"m.py": code}))) == 1
