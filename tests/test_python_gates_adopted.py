"""Tests for py_ci_shared.python_gates_adopted."""

from __future__ import annotations

import pytest

from py_ci_shared.python_gates_adopted import (
    RUN_BY_THE_PLUGIN,
    Declined,
    assert_code_audit_scanners_are_run_or_declined,
    assert_python_gates_are_run_or_declined,
    find_undecided_python_gates,
    find_undecided_scanners,
)
from py_ci_shared.registry import GATES, GateSpec


def _gates(*names, applies_to=("python",)):
    return [GateSpec(name, "gate", (), "1.0.0", summary=f"what {name} does", applies_to=applies_to) for name in names]


def _undecided(root, *names, declined=None):
    return [line.split(" ")[0] for line in find_undecided_python_gates(root, declined, gates=_gates(*names))]


def test_an_import_or_a_command_runs_a_module_and_a_mention_does_not(tmp_path):
    (tmp_path / "test_a.py").write_text(
        '"""See py_ci_shared.mentioned for more."""\n'
        "# py_ci_shared.commented\n"
        "from py_ci_shared.imported import x\n"
        "from py_ci_shared import by_name\n"
        'COMMAND = ["python", "-m", "py_ci_shared.started"]\n',
        encoding="utf-8",
    )
    assert _undecided(tmp_path, "mentioned", "commented", "imported", "by_name", "started") == ["mentioned", "commented"]


def test_a_hook_a_script_and_pyproject_run_a_module(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "check.sh").write_text("# python -m py_ci_shared.off\npython -m py_ci_shared.on  # py_ci_shared.also_off\n", encoding="utf-8")
    (tmp_path / ".pre-commit-config.yaml").write_text("repos:\n  - hooks:\n      - entry: python -m py_ci_shared.hooked\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[tool.py_ci_shared]\nenable = ["enabled"]\n', encoding="utf-8")
    assert _undecided(tmp_path, "off", "on", "also_off", "hooked", "enabled") == ["off", "also_off"]


def test_a_new_module_fails_with_its_name_and_what_it_does(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="brand_new is neither run nor declined: what brand_new does"):
        assert_python_gates_are_run_or_declined(tmp_path, {"old": "a report for people"}, gates=_gates("old", "brand_new"))
    assert_python_gates_are_run_or_declined(tmp_path, {"old": "a report for people"}, gates=_gates("old"))


def test_a_reason_ends_when_its_subject_appears(tmp_path):
    declined = {"database": Declined("no database server", imports=("sqlalchemy",)), "image": Declined("no container image", files=("Dockerfile*",))}
    (tmp_path / "a.py").write_text("import sqlite3\n", encoding="utf-8")
    assert find_undecided_python_gates(tmp_path, declined, gates=_gates("database", "image")) == []
    (tmp_path / "b.py").write_text("from sqlalchemy.orm import Session\n", encoding="utf-8")
    (tmp_path / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    found = find_undecided_python_gates(tmp_path, declined, gates=_gates("database", "image"))
    assert ["b.py imports sqlalchemy" in found[0], "Dockerfile is there" in found[1]] == [True, True]


def test_a_reason_without_use_is_reported(tmp_path):
    (tmp_path / "a.py").write_text("from py_ci_shared.used import x\n", encoding="utf-8")
    found = find_undecided_python_gates(tmp_path, {"used": "not wanted for us", "gone": "not wanted for us", "short": "no"}, gates=_gates("used", "short"))
    assert found == [
        "short is declined with 'no', which says nothing: write the reason",
        "used is declined and is run: remove the line",
        "gone is declined and is no module of this package: remove the line",
    ]


def test_flutter_modules_and_what_the_plugin_runs_need_no_decision(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    gates = _gates("for_dart", applies_to=("flutter",)) + _gates(*RUN_BY_THE_PLUGIN)
    assert find_undecided_python_gates(tmp_path, gates=gates) == []


def test_the_real_registry_is_compared(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    expected = [gate.name for gate in GATES if "python" in gate.applies_to and gate.name not in RUN_BY_THE_PLUGIN]
    assert [line.split(" ")[0] for line in find_undecided_python_gates(tmp_path)] == expected


def test_scanners_are_named_by_attribute_import_or_text(tmp_path):
    (tmp_path / "test_a.py").write_text(
        'from py_ci_shared import code_audit as ca\nfrom py_ci_shared.code_audit import scan_imported\nRUN = [ca.scan_called, "scan_listed"]\n', encoding="utf-8"
    )
    scanners = dict.fromkeys(("scan_imported", "scan_called", "scan_listed", "scan_left", "scan_declined"), "what it finds")
    declined = {"declined": "covered by another check"}
    assert find_undecided_scanners(tmp_path, declined, scanners=scanners) == ["scanner left is neither run nor declined: what it finds"]
    with pytest.raises(AssertionError, match="scanner left"):
        assert_code_audit_scanners_are_run_or_declined(tmp_path, declined, scanners=scanners)


def test_an_empty_folder_is_no_repository(tmp_path):
    with pytest.raises(Exception, match="0"):
        find_undecided_python_gates(tmp_path)
