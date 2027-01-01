"""Tests for py_ci_shared.missing_input_stops."""

from __future__ import annotations

import pytest

from py_ci_shared.missing_input_stops import assert_missing_inputs_stop, find_missing_inputs_read_as_empty


def _found(tmp_path, source):
    (tmp_path / "a.py").write_text(source, encoding="utf-8")
    return [finding.rule for finding in find_missing_inputs_read_as_empty(tmp_path, use_git=False)]


_EMPTY = [
    "def f(p):\n    if not p.exists():\n        return []\n    return p.read_text()\n",
    "def f(p):\n    return load(p) if p.is_file() else {}\n",
    "def f(p):\n    return 0 if not p.exists() else len(p.read_text())\n",
    "def f(p):\n    if p.exists():\n        return load(p)\n    return set(), set()\n",
    "def f(p):\n    rows = []\n    if not p.exists():\n        return rows\n    rows.append(load(p))\n    return rows\n",
    "def f(p):\n    if os.path.exists(p):\n        rows = load(p)\n    else:\n        rows = {}\n    return rows\n",
    "def f(ps):\n    for p in ps:\n        if not p.exists():\n            print('absent')\n            continue\n        yield p.read_text()\n",
    "def f(p):\n    if not p.exists():\n        return\n    yield p.read_text()\n",
]


@pytest.mark.parametrize("source", _EMPTY)
def test_a_missing_file_answered_with_nothing(tmp_path, source):
    assert _found(tmp_path, source) == ["absent-is-empty"]


def test_a_reason_above_the_branch(tmp_path):
    assert _found(tmp_path, _EMPTY[0].replace("    if not", "    # absent-ok: the first run writes it\n    if not")) == []


@pytest.mark.parametrize(
    ("source", "rule"),
    [
        ("def f(p, out):\n    if Path(p).exists():\n        out.update(load(p))\n    return out\n", "absent-is-skipped"),
        ("def f(p):\n    try:\n        return p.read_text()\n    except OSError:\n        return ''\n", "unreadable-is-empty"),
        ("def f(p):\n    try:\n        return p.read_text()\n    except (ValueError, FileNotFoundError):\n        pass\n", "unreadable-is-empty"),
    ],
)
def test_a_file_that_leaves_no_trace(tmp_path, source, rule):
    assert _found(tmp_path, source) == [rule]


@pytest.mark.parametrize(
    "source",
    [
        "def f(p):\n    if not p.exists():\n        raise FileNotFoundError(p)\n    return load(p)\n",
        "def f(p):\n    if not p.exists():\n        return None\n    return load(p)\n",
        "def f(p):\n    rows = []\n    rows.append(1)\n    if not p.exists():\n        return rows\n    return load(p)\n",
        "OUT = Path('o')\ndef f(path=OUT):\n    return load(path) if path.exists() else []\ndef g(rows):\n    OUT.write_text(rows)\n",
        "def f(d):\n    for p in d.iterdir():\n        if not p.is_file():\n            continue\n        yield p\n",
        "def f(p):\n    try:\n        return p.read_text()\n    except OSError as exc:\n        log.warning('unreadable: %s', exc)\n        return ''\n",
        "def f(p):\n    return load(p) if p.exists() else []  # absent-ok: a cache\n",
    ],
)
def test_near_misses(tmp_path, source):
    assert _found(tmp_path, source) == []


def test_a_marker_needs_a_reason_and_the_message_names_the_repair(tmp_path):
    (tmp_path / "a.py").write_text("def f(p):\n    return load(p) if p.exists() else []  # absent-ok:\n", encoding="utf-8")
    with pytest.raises(AssertionError, match=r"raise InputsMissing(?s:.*)a\.py"):
        assert_missing_inputs_stop(tmp_path, remedy="raise InputsMissing", use_git=False)
