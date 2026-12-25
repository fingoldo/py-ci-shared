"""Samples that a review of the scanners found judged wrongly: reported without a defect, or silent over one."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.code_audit import _base
from py_ci_shared.code_audit.machine_dependent_test import scan_deleted_attribute_read_unconditionally, scan_wall_clock_assertion
from py_ci_shared.code_audit.mutable_defaults import scan_parameter_aliasing_mutation
from py_ci_shared.code_audit.nondiscriminating_test import scan_nondiscriminating_test_functions
from py_ci_shared.code_audit.resource_handle_safety import scan_resource_handle_safety
from py_ci_shared.code_audit.test_asserts_against_production_constant import scan_test_asserts_against_production_constant
from py_ci_shared.code_audit.unreachable_import_fallback import scan_unreachable_import_fallback


def _count(scan, root: Path, files: "dict[str, str]") -> int:
    for rel, source in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(source, encoding="utf-8")
    return len(scan(root))


@pytest.mark.parametrize(
    "module, expression",
    [("signal", "-signal.SIGTERM"), ("stat", "stat.S_IRUSR | stat.S_IWUSR"), ("logging", "logging.INFO + 5"), ("prod", "prod.BASE_DELAY * 2")],
)
def test_constants_of_the_standard_library_are_not_those_of_the_code_under_test(tmp_path, module, expression):
    source = f"import {module}\n\ndef test_a():\n    assert run() == {expression}\n"
    assert _count(scan_test_asserts_against_production_constant, tmp_path, {"test_a.py": source}) == (module == "prod")


@pytest.mark.parametrize(
    "body",
    [
        "    for i in range(3):\n        first = i == 0\n        if first:\n            acc = rows\n        if not first:\n            acc.append(i)\n",
        "    if flag:\n        acc = rows\n    flag = not flag\n    if not flag:\n        acc.append(2)\n",
        "    for i, part in enumerate(rows):\n        if i == 0:\n            acc = rows\n        else:\n            acc.append(part)\n",
    ],
)
def test_a_condition_that_changes_does_not_hide_a_mutation_of_the_caller(tmp_path, body):
    assert _count(scan_parameter_aliasing_mutation, tmp_path, {"m.py": f"def f(rows, flag):\n{body}"}) == 1


def test_two_arms_outside_a_loop_stay_exclusive(tmp_path):
    source = "def f(tags, run_tags):\n    if run_tags is None:\n        run_tags = tags\n    else:\n        run_tags.update(tags)\n"
    assert _count(scan_parameter_aliasing_mutation, tmp_path, {"m.py": source}) == 0


def test_an_imported_assertion_helper_counts_by_the_name_the_test_calls(tmp_path):
    source = "from helpers import check_all as assert_all\n\ndef test_a():\n    assert_all(run())\n"
    assert _count(scan_nondiscriminating_test_functions, tmp_path, {"test_a.py": source}) == 0


@pytest.mark.parametrize("clock, expected", [("clock", 0), ("time", 1), ("loop", 1)])
def test_a_fake_clock_is_not_the_wall_clock(tmp_path, clock, expected):
    source = f"import time\n\ndef test_a({clock}_=None):\n    t0 = {clock}.monotonic()\n    t1 = {clock}.monotonic()\n    assert t1 - t0 == 5\n"
    assert _count(scan_wall_clock_assertion, tmp_path, {"test_a.py": source}) == expected


@pytest.mark.parametrize(
    "compat, expected",
    [("loads = 1\n", 0), ("import sys\nif sys.version_info >= (3, 11):\n    loads = 1\n", 1), ("try:\n    from tomllib import loads\nexcept ImportError:\n    pass\n", 1)],
)
def test_a_name_bound_under_a_condition_can_be_absent(tmp_path, compat, expected):
    test = "import pkg.compat\n\ndef test_a():\n    saved = pkg.compat.loads\n    del pkg.compat.loads\n"
    files = {"pkg/__init__.py": "", "pkg/compat.py": compat, "test_a.py": test}
    assert _count(scan_deleted_attribute_read_unconditionally, tmp_path, files) == expected


def test_opening_a_web_page_under_another_name_leaks_no_handle(tmp_path):
    source = "from webbrowser import open as open_browser\n\ndef f(url):\n    open_browser(url)\n"
    assert _count(scan_resource_handle_safety, tmp_path, {"m.py": source}) == 0


@pytest.mark.parametrize("init, expected", [("VERSION = 1\n", 0), ("VERSION = 1\n_speedups = None\n", 1)])
def test_an_own_compiled_submodule_may_be_missing(tmp_path, init, expected):
    module = "from . import VERSION\n\ntry:\n    from . import _speedups\nexcept ImportError:\n    _speedups = None\n"
    assert _count(scan_unreachable_import_fallback, tmp_path, {"pkg/__init__.py": init, "pkg/mod.py": module}) == expected


def test_a_hash_sign_inside_the_reason_of_an_exemption_does_not_cut_it():
    line = "x = 1  # audit-exempt: some_check -- the C# client sends it that way"
    assert _base.is_line_exempt([line], 1, "some_check")
