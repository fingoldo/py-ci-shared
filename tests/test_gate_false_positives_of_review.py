"""Samples that a review of the gates found judged wrongly: reported without a defect, or silent over one."""

from __future__ import annotations

import ast

import pytest

from py_ci_shared import api_floor
from py_ci_shared._core.aliases import ImportAliases
from py_ci_shared.effect_assertion_parity import find_unasserted_effects
from py_ci_shared.entry_points_read_argv import find_entry_points_read_argv
from py_ci_shared.env_flag_parsing import find_env_numbers_without_answer, find_hand_parsed_env_flags
from py_ci_shared.hash_key_determinism import find_unsorted_hash_keys


def _tree(tmp_path, files):
    for rel, source in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(source, encoding="utf-8")
    return tmp_path


STORE = """import sqlite3


def save(path, value):
    con = sqlite3.connect(path)
    con.execute("insert into t values (?)", (value,))
    con.commit()


def load(path):
    return sqlite3.connect(path).execute("select * from t").fetchall()
"""
REAL = "def test_saved(tmp_path):\n    store.save(tmp_path / 'x.db', 1)\n    assert store.load(tmp_path / 'x.db') == [(1,)]\n"
FAILING = "def test_locked(monkeypatch):\n    monkeypatch.setattr(sqlite3, 'connect', locked)\n    with pytest.raises(sqlite3.OperationalError):\n        store.save('x', 1)\n"
HEAD = "import sqlite3\nimport pytest\nimport store\n\n\n"


@pytest.mark.parametrize("tests, expected", [(REAL + FAILING, 0), (FAILING, 2)])
def test_one_test_that_replaces_connect_does_not_disqualify_the_others(tmp_path, tests, expected):
    root = _tree(tmp_path, {"store.py": STORE, "tests/test_store.py": HEAD + tests})
    found = find_unasserted_effects(root, {"store.py": ["tests/test_store.py"]})
    assert len(found) == expected, found


@pytest.mark.parametrize(
    "exit_on, minimum, guarded",
    [("sys.version_info < (3, 8)", "3.9", False), ("sys.version_info < (3, 9)", "3.9", True), ("sys.version_info[0] < 3", "3.9", False), ("sys.version_info <= (3, 9)", "3.9", True)],
)
def test_an_exit_guards_only_what_the_surviving_pythons_have(exit_on, minimum, guarded):
    tree = ast.parse(f"import sys\nif {exit_on}:\n    sys.exit(1)\nnewer()\n")
    assert (4 in api_floor.guarded_lines(tree, minimum)) is guarded


@pytest.mark.parametrize(
    "source, expected",
    [
        ("from pkg import compat\ncompat.removeprefix(n, 'x')\n", 0),
        ("class Url:\n    def is_relative_to(self, o): ...\nUrl().is_relative_to('x')\n", 0),
        ("from importlib import resources\nresources.read_text('pkg', 'a.sql', 'utf-8')\n", 0),
        ("name.removeprefix('x')\n", 1),
        ("from pkg.config import ROOT\nROOT.is_relative_to(x)\n", 1),
    ],
)
def test_a_function_that_shares_the_name_of_a_new_method_is_not_it(source, expected):
    tree = ast.parse(source)
    own = {c.name: {n.name for n in c.body if isinstance(n, ast.FunctionDef)} for c in ast.walk(tree) if isinstance(c, ast.ClassDef)}
    defined = set().union(*own.values()) if own else set()
    call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute))
    assert (not api_floor._is_another_function(call, call.func, ImportAliases.from_tree(tree), own, defined)) == expected


@pytest.mark.parametrize(
    "condition", ["(a or os.environ.get('MY_F')) and b", "(a and os.environ.get('MY_F')) or b", "not ((a or os.environ.get('MY_F')) and b)"]
)
def test_a_switch_at_the_end_of_an_inner_bracket_is_seen(tmp_path, condition):
    root = _tree(tmp_path, {"m.py": f"import os\n\ndef f(a, b):\n    if {condition}:\n        return 1\n"})
    assert len(find_hand_parsed_env_flags([root / "m.py"], root, ("MY_",))) == 1


@pytest.mark.parametrize(
    "answer, expected",
    [("errors.append('MY_N=%r is no number' % raw)", 0), ("errors.append('MY_N={} is no number'.format(raw))", 0), ("return 4, 'MY_N must be whole'", 0), ("return 4", 1)],
)
def test_a_built_message_is_an_answer(tmp_path, answer, expected):
    source = f"import os\n\ndef f(errors):\n    raw = os.environ.get('MY_N')\n    try:\n        return int(raw)\n    except ValueError:\n        {answer}\n"
    root = _tree(tmp_path, {"m.py": source})
    assert len(find_env_numbers_without_answer([root / "m.py"], root, ("MY_",))) == expected


@pytest.mark.parametrize(
    "body",
    [
        "    if args is None:\n        args = parse_args()\n    print(args.x)\n",
        "    if args is not None:\n        args = [str(a) for a in args]\n    print(parser.parse_args(args))\n",
        "    from cli import get_args\n    args = args if args is not None else get_args()\n    print(args.x)\n",
        "    if isinstance(args, str):\n        args = args.split()\n    print(parser.parse_args(args))\n",
    ],
)
def test_a_command_that_parses_the_command_line_itself_sees_it(tmp_path, body):
    source = f"import argparse\nparser = argparse.ArgumentParser()\n\ndef parse_args():\n    return parser.parse_args()\n\ndef main(args=None):\n{body}\nif __name__ == '__main__':\n    main()\n"
    assert find_entry_points_read_argv(_tree(tmp_path, {"mod.py": source})) == []


@pytest.mark.parametrize(
    "body, expected",
    [
        ("    cache_key, payload = str(k), json.dumps(v)\n", 0),
        ("    name, text = k, json.dumps(v)\n    hashlib.md5(name.encode())\n", 0),
        ("    a, key = 1, json.dumps(v)\n    s.send(a)\n    hashlib.md5(key.encode())\n", 1),
    ],
)
def test_the_dump_of_an_unpacked_assignment_goes_to_its_own_name(tmp_path, body, expected):
    source = f"import hashlib\nimport json\n\ndef f(k, v, s):\n{body}"
    assert len(find_unsorted_hash_keys(_tree(tmp_path, {"m.py": source}), use_git=False)[0]) == expected


def test_a_disposition_later_in_its_line_states_the_finding_too(tmp_path):
    from py_ci_shared.tracker_summary_parity import disposition_state_problems

    round_file = "## 7-A1 (P2) a finding\n- fp_risk: low. Disposition: OPEN.\n"
    tracker = "| id | status |\n|---|---|\n| 7-A1 | RESOLVED |\n"
    root = _tree(tmp_path, {"audits/2026-01-01/7_report.md": round_file, "audits/TRACKER.md": tracker})
    assert len(disposition_state_problems(root / "audits")) == 1


def test_a_write_under_the_main_guard_is_not_one_on_import():
    from py_ci_shared.import_side_effects import import_time_env_mutations

    assert import_time_env_mutations(ast.parse("import os\nif __name__ == '__main__':\n    os.environ['A'] = ''\n")) == []


@pytest.mark.parametrize("body", ["out = np.zeros(len(X))", "y_mean = np.empty(len(X))"])
def test_a_buffer_filled_at_the_validation_rows_is_an_oof_buffer(tmp_path, body):
    from py_ci_shared.oof_buffer_zero_init import find_oof_buffer_zero_init

    name = body.split(" ")[0]
    source = f"import numpy as np\n\ndef f(X, splitter, fit):\n    {body}\n    for tr, va in splitter.split(X):\n        {name}[va] = fit(X[tr])\n    return {name}\n"
    found = find_oof_buffer_zero_init(_tree(tmp_path, {"m.py": source}), use_git=False)
    assert len(found) == 1, found


def test_a_parameter_that_got_another_value_before_it_is_stored_is_rewritten(tmp_path):
    from py_ci_shared.ml_api_contracts import find_ml_api_contracts

    source = "class R(BaseEstimator):\n    def __init__(self, n=1, epochs=None):\n        if epochs is not None:\n            n = epochs\n        self.n = n\n        self.epochs = epochs\n"
    found = find_ml_api_contracts(_tree(tmp_path, {"m.py": source}), use_git=False)
    assert len(found) == 1, found


def test_a_root_inside_a_package_still_finds_the_modules_the_tests_import(tmp_path):
    from py_ci_shared.import_time_global_side_effects import find_import_time_global_side_effects

    files = {
        "src/pkg/__init__.py": "",
        "src/pkg/sub/__init__.py": "",
        "src/pkg/sub/bench.py": "import logging\nlogging.disable(logging.WARNING)\n",
        "tests/test_a.py": "import pkg.sub.bench\n",
    }
    root = _tree(tmp_path, files)
    assert len(find_import_time_global_side_effects(root / "src/pkg/sub", imported_by=root / "tests", use_git=False)) == 1


@pytest.mark.parametrize(
    "module, patch, expected",
    [
        ("def now():\n    import time\n    return time.time()\n", "monkeypatch.setattr(facade, 'time', 1, raising=False)", 1),
        ("x = 1\n", "mock.patch('pkg.facade.time', create=True)", 1),
        ("x = 1\n", "monkeypatch.setattr(facade, 'time', 1)", 0),
        ("def now():\n    return time.time()\n", "monkeypatch.setattr(facade, 'time', 1, raising=False)", 0),
        ("def __getattr__(n):\n    return 1\n", "monkeypatch.setattr(facade, 'time', 1, raising=False)", 0),
    ],
)
def test_a_silenced_patch_of_a_name_the_module_lacks_is_reported(tmp_path, module, patch, expected):
    from py_ci_shared.patch_target_read_at_call import find_inert_patches

    test = f"from unittest import mock\nfrom pkg import facade\n\ndef test_a(monkeypatch):\n    {patch}\n"
    root = _tree(tmp_path, {"src/pkg/__init__.py": "", "src/pkg/facade.py": module, "tests/test_a.py": test})
    found = find_inert_patches([root / "tests"], [root / "src"], use_git=False)
    assert len(found) == expected, found


@pytest.mark.parametrize("imported, expected", [(True, 1), (False, 0)])
def test_an_imported_module_that_hides_the_gpu_is_reported(tmp_path, imported, expected):
    from py_ci_shared.import_time_global_side_effects import find_import_time_global_side_effects

    files = {"src/bench.py": "import os\nos.environ['CUDA_VISIBLE_DEVICES'] = ''\nos.environ['TQDM_DISABLE'] = '1'\n", "tests/test_a.py": "import bench\n"}
    root = _tree(tmp_path, files)
    found = find_import_time_global_side_effects(root / "src", imported_by=root / "tests" if imported else None, use_git=False)
    assert len(found) == expected, found


def test_a_quoted_disposition_in_a_finding_is_an_example(tmp_path):
    from py_ci_shared.tracker_summary_parity import disposition_state_problems

    round_file = "## 7-A1 (P2) a finding\n- Evidence: the line `fp_risk: low. Disposition: OPEN.` returns None.\n- **Disposition:** RESOLVED.\n"
    tracker = "| id | status |\n|---|---|\n| 7-A1 | RESOLVED |\n"
    assert disposition_state_problems(_tree(tmp_path, {"audits/2026-01-01/7_report.md": round_file, "audits/TRACKER.md": tracker}) / "audits") == []


def test_a_glob_over_a_folder_that_cannot_be_listed_fails(tmp_path, monkeypatch):
    import os

    from py_ci_shared._core import CorpusError
    from py_ci_shared._core.config import _expand

    _tree(tmp_path, {"src/a.py": "", "src/locked/b.py": ""})
    real = os.scandir

    def scandir(path="."):
        if str(path).endswith("locked"):
            raise PermissionError(13, "denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(CorpusError):
        _expand(tmp_path, "src/**/*.py")
