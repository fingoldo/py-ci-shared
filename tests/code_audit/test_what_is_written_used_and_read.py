"""Writes of a column, imports and names that are used, and runs that read nothing."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from py_ci_shared.code_audit import cli
from py_ci_shared.code_audit.column_no_write_path import _written_names
from py_ci_shared.code_audit.comment_names_missing_symbol import scan_comment_names_missing_symbol
from py_ci_shared.code_audit.dead_import import scan_possibly_dead_import
from py_ci_shared.code_audit.guard_decidable_from_constants import scan_guard_decidable_from_constants


@pytest.mark.parametrize(
    "statement",
    [
        "s.execute(insert(runs).values(retries=n))",
        "s.add(Run(retries=n))",
        "COPY runs (id, retries) FROM STDIN",
        "NEW.retries := 1",
        "INSERT OR REPLACE INTO runs (retries) VALUES (1)",
        "REPLACE INTO runs (retries) VALUES (1)",
    ],
)
def test_every_form_that_writes_a_column(statement):
    assert "retries" in _written_names([statement])


@pytest.mark.parametrize(
    "source",
    [
        "from a import Foo\n\n\ndef f(x: 'Foo | None') -> None:\n    pass\n",
        "import os; HOME = os.getcwd()\n",
        "from a import foo\n__all__ = []\n__all__.extend(['foo'])\n",
        "from a import foo\nif x:\n    __all__ = ['foo']\nelse:\n    __all__ = ['foo']\n",
        "from a import foo as foo\n",
    ],
)
def test_an_import_that_is_used_is_not_dead(tmp_path: Path, source: str):
    (tmp_path / "m.py").write_text(source, encoding="utf-8")
    assert scan_possibly_dead_import(tmp_path) == []


def test_a_comment_may_name_what_an_object_or_a_parameter_holds(tmp_path: Path):
    source = "class A:\n    # `_run()` does it\n    def __init__(self, run):\n        self._run = run\n\n\ndef f(_cb):\n    # `_cb()` is called\n    _cb()\n"
    (tmp_path / "m.py").write_text(source, encoding="utf-8")
    assert scan_comment_names_missing_symbol(tmp_path) == []


@pytest.mark.parametrize("patch", ["monkeypatch.setattr('m._ENABLED', False)", "patch('m._ENABLED', False)", "patch.object(m, '_ENABLED', False)"])
def test_a_constant_that_a_test_patches_can_be_reached(tmp_path: Path, patch: str):
    (tmp_path / "m.py").write_text("_ENABLED = True\n\n\ndef f():\n    if not _ENABLED:\n        return None\n    return 1\n", encoding="utf-8")
    (tmp_path / "test_m.py").write_text(f"def test_f(monkeypatch):\n    {patch}\n", encoding="utf-8")
    assert scan_guard_decidable_from_constants(tmp_path) == []


@pytest.fixture
def usual_recursion_limit():
    """How deep the parser goes follows the recursion limit, which a plugin of the running pytest may have raised."""
    before = sys.getrecursionlimit()
    sys.setrecursionlimit(1000)
    yield
    sys.setrecursionlimit(before)


def test_the_command_line_does_not_pass_over_an_empty_folder(tmp_path: Path, capsys):
    with pytest.raises(SystemExit) as raised:
        cli.main([str(tmp_path)])
    assert raised.value.code == 2 and "no python file" in capsys.readouterr().err


def test_one_very_long_expression_does_not_end_the_run(tmp_path: Path, capsys, usual_recursion_limit):
    (tmp_path / "table.py").write_text("SQL = (" + "'row, ' + " * 3100 + "'x')\n", encoding="utf-8")
    status = cli.main([str(tmp_path), "--check", "bare_except"])
    out = capsys.readouterr().out
    # an interpreter with more stack parses the file and finds nothing; one that cannot must name it
    assert "table.py" in out or (status == 0 and "No findings" in out)
