"""Scanner tests for provenance_flow, split verbatim out of the former tests/test_code_audit.py."""
from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.code_audit import (
    scan_record_field_flow,
)

from ._helpers import _write

# ---- record_field_flow ---------------------------------------------------


def test_record_field_flow_flags_defaulted_read_of_an_unwritten_key(tmp_path: Path):
    _write(tmp_path, "bad.py", """
def build(hedge):
    return {"mechanism_modality_source": hedge}


def weight(triple):
    return triple.get("mechanism_modality_sources", "unstated")
""")
    findings = scan_record_field_flow(tmp_path)
    assert [f.check for f in findings if f.severity == "P1"] == ["field_read_never_written"], findings


def test_record_field_flow_near_miss_only_ignores_a_foreign_schema_key(tmp_path: Path):
    """A key of somebody else's JSON resembles nothing this tree writes, and must not be reported."""
    _write(tmp_path, "client.py", """
def parse(response):
    return response.get("esearchresult", {})
""")
    assert scan_record_field_flow(tmp_path) == []
    assert scan_record_field_flow(tmp_path, near_miss_only=False), "the exhaustive form must still see it"


def test_record_field_flow_ignores_a_key_with_both_sides(tmp_path: Path):
    _write(tmp_path, "ok.py", """
def build():
    return {"modality_source": "code"}


def read(row):
    return row.get("modality_source", "")
""")
    assert scan_record_field_flow(tmp_path) == []


# ---- F22/F170/F171: provenance flow -------------------------------------------------


def test_record_field_flow_ignores_a_read_without_a_default(tmp_path: Path):
    _write(tmp_path, "a.py", """
def w():
    return {"modality_source": 1}


def r(d):
    return d["modality_sources"]
""")
    assert scan_record_field_flow(tmp_path) == []


def test_record_field_flow_still_flags_a_defaulted_read(tmp_path: Path):
    _write(tmp_path, "a.py", """
def w():
    return {"modality_source": 1}


def r(d):
    return d.get("modality_sources", 0)
""")
    assert len(scan_record_field_flow(tmp_path)) == 1


def test_record_field_flow_reports_a_dict_key_at_its_own_line(tmp_path: Path):
    _write(tmp_path, "a.py", """
def w():
    return {
        "modality_source": 1,
        "quote_tier": 2,
    }
""")
    findings = scan_record_field_flow(tmp_path, report_written_never_read=True)
    assert sorted(f.line for f in findings) == [3, 4]


def test_record_field_flow_skips_a_private_key():
    from py_ci_shared.code_audit.provenance_flow import _is_field_like

    assert _is_field_like("modality_source") is True
    assert _is_field_like("_secret") is False


# ---- every way to give a field ------------------------------------------------------

_WRITES_ANOTHER = "class Row:\n    modality_source = 1\n\n\ndef write(row):\n    row.modality_source = 1\n    return {'modality_source': 1}\n\n\n"
_BY_KEY = "def read(row):\n    return row.get('modality_sources', 0)\n"
_BY_ATTRIBUTE = "def read(row):\n    return getattr(row, 'modality_sources', 0)\n"

_GIVES_IT = {
    "a dict": "RECORD = {'modality_sources': 1}\n",
    "a subscript": "def fill(row):\n    row['modality_sources'] += 1\n",
    "setdefault": "def fill(row):\n    row.setdefault('modality_sources', [])\n",
    "an attribute": "def fill(row):\n    row.modality_sources: int = 1\n",
    "setattr": "def fill(row):\n    setattr(row, 'modality_sources', 1)\n",
    "a field of a class": "class Record:\n    modality_sources: int = 0\n",
    "a property": "class Record:\n    @property\n    def modality_sources(self):\n        return 1\n",
    "a keyword": "RECORD = dict(modality_sources=1)\n",
    "a column in a list": "COLUMNS = ['title', 'modality_sources']\n",
    "an option": "PARSER.add_argument('--x', dest='modality_sources')\n",
    "a word that is counted": "def kind(row):\n    return 'modality_sources' if row else 'other'\n",
    "a column of a query": "SQL = 'SELECT title, count(*) AS modality_sources FROM jobs GROUP BY title'\n",
    "a query of GraphQL": "QUERY = '{ job { title modality_sources } }'\n",
    "a query of GraphQL in an f-string": "def query(uid):\n    return f'query {{ job(id: \"{uid}\") {{ title modality_sources }} }}'\n",
    "a sample of the answer": 'PROMPT = \'Answer with JSON: {"title": "...", "modality_sources": []}\'\n',
    "a read that raises without it": "def use(row):\n    return row['modality_sources']\n",
}

_ONLY_ASKS = {
    "another read with a default": "def use(row):\n    return row.get('modality_sources', 1)\n",
    "a read that gives None": "def use(row):\n    return row.get('modality_sources')\n",
    "a test": "def use(row):\n    return 'modality_sources' in row or hasattr(row, 'modality_sources')\n",
    "a name for the key": "KEY = 'modality_sources'\n\n\ndef use(row):\n    return row.get(KEY, 1), row.pop(KEY, 1)\n",
    "prose": "def use(row):\n    '''Reads modality_sources.'''\n    log.info('no modality_sources in {title}')  # 'modality_sources'\n",
}


@pytest.mark.parametrize("read", [_BY_KEY, _BY_ATTRIBUTE], ids=["key", "attribute"])
@pytest.mark.parametrize("name", [*_GIVES_IT, *_ONLY_ASKS])
def test_record_field_flow_knows_every_way_to_give_a_field(tmp_path: Path, name: str, read: str):
    """The rule asked dicts alone whether a field is written, so `getattr(self, "k", None)` beside `self.k = v` was a P1."""
    _write(tmp_path, "read.py", _WRITES_ANOTHER + read)
    assert [f.file for f in scan_record_field_flow(tmp_path)] == ["read.py"]
    _write(tmp_path, "other.py", {**_GIVES_IT, **_ONLY_ASKS}[name])
    assert bool(scan_record_field_flow(tmp_path)) == (name in _ONLY_ASKS)


def test_record_field_flow_compares_a_key_with_keys_and_an_attribute_with_attributes(tmp_path: Path):
    """`getattr(word, "upos", "")` is no misspelling of the key in `{"pos": 1}`."""
    _write(tmp_path, "a.py", "KEYS = {'modality_source': 1}\n\n\nclass Row:\n    quote_tier = 1\n\n\n" + _BY_ATTRIBUTE + "\n\ndef other(row):\n    return row.get('quote_tiers', 0)\n")
    assert scan_record_field_flow(tmp_path) == []


@pytest.mark.parametrize(
    "mapping",
    ["os.environ", "environ", "surroundings", "ENV", "request.headers", "response.cookies", "headers", "dict(ENV)", "ENV.copy()", "(request.headers or {})"],
)
def test_record_field_flow_leaves_out_what_somebody_else_fills(tmp_path: Path, mapping: str):
    """The user of a program sets its environment, not the program."""
    start = "import os\nfrom os import environ\nfrom os import environ as surroundings\n\nENV = os.environ\nOTHER = {'PKG_MODES': 1}\n\n\n"
    _write(tmp_path, "a.py", f"{start}def mode(request, response, row):\n    headers = dict(response.headers)\n    return {mapping}.get('PKG_MODE', '')\n")
    assert scan_record_field_flow(tmp_path) == []
    for own in ("row", "dict(row)", "row.copy()", "(row or {})"):
        _write(tmp_path, "a.py", f"{start}def mode(request, response, row):\n    return {own}.get('PKG_MODE', '')\n")
        assert len(scan_record_field_flow(tmp_path)) == 1, own
