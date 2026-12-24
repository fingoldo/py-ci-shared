"""Tests for py_ci_shared.flutter_gates_adopted."""

from __future__ import annotations

import subprocess

import pytest

from py_ci_shared.flutter_gates_adopted import assert_flutter_gates_are_run_or_declined, fitting_gates, gates_neither_run_nor_declined
from py_ci_shared.registry import GATES


def _repo(tmp_path, **files):
    (tmp_path / "pubspec.yaml").write_text("name: a\n", encoding="utf-8")
    (tmp_path / "tool").mkdir(exist_ok=True)
    (tmp_path / "tool" / "check_it.py").write_text("from py_ci_shared.dart_scanners import scan_file_size\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def test_only_what_has_a_subject(tmp_path):
    names = {gate.name for gate in fitting_gates(_repo(tmp_path))}
    assert {"dart_scanners", "dart_untested_members"} <= names
    assert not {"arb_checks", "nginx_location_headers", "order_losing_filters"} & names
    (tmp_path / "app_en.arb").write_text("{}", encoding="utf-8")
    assert "arb_checks" in {gate.name for gate in fitting_gates(tmp_path)}


def test_run_or_declined(tmp_path):
    root = _repo(tmp_path)
    left = [gate.name for gate in fitting_gates(root) if gate.name != "dart_scanners"]
    declined = dict.fromkeys(left, "a reason")
    assert_flutter_gates_are_run_or_declined(root, declined)
    assert [line.split(" ")[0] for line in gates_neither_run_nor_declined(root, {})] == left
    with pytest.raises(AssertionError, match=f"{left[0]} is neither run nor declined"):
        assert_flutter_gates_are_run_or_declined(root, {**declined, left[0]: " "})
    assert gates_neither_run_nor_declined(root, {**declined, "dart_scanners": "x", "no_such": "x"}) == [
        "dart_scanners is declined and is run",
        "no_such is declined and is no module of this package",
    ]


def test_no_flutter_repository(tmp_path):
    with pytest.raises(AssertionError, match="nothing was compared"):
        assert_flutter_gates_are_run_or_declined(tmp_path)


def test_every_entry_of_the_registry_says_what_it_is_for():
    assert {kind for gate in GATES for kind in gate.applies_to} == {"python", "flutter"}
    assert all("flutter" in gate.applies_to for gate in GATES if gate.subject)
