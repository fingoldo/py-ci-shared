"""Guards, loops, names and conditions that are safe or used in a form the scanners did not read."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared import code_audit

_SCANNERS = code_audit.get_scanners()


def _found(check: str, tmp_path: Path, files: "dict[str, str]") -> int:
    for name, source in files.items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    return len(_SCANNERS[check](tmp_path))


_QUIET = [
    ("asymmetric_resource_guard", "class A:\n    def a(self):\n        with self.conn.transaction():\n            self.conn.execute('i')\n        return self.conn.execute('s')\n"),
    ("asymmetric_resource_guard", "class A:\n    def __init__(self):\n        self.db.execute('x')\n\n    def b(self):\n        with self._lock:\n            self.db.execute('x')\n"),
    (
        "asymmetric_except_siblings",
        (
            "class A:\n    def a(self):\n        try:\n            go()\n        except OSError:\n            try:\n                self.c.rollback()\n            except Exception:\n                pass\n\n"
            "    def b(self):\n        try:\n            go()\n        except OSError:\n            with contextlib.suppress(Exception):\n                self.c.rollback()\n"
        ),
    ),
    ("assert_in_loop_first_failure_only", "def test_a(self):\n    for row in rows():\n        with self.subTest(row=row):\n            assert row\n"),
    ("assert_in_loop_first_failure_only", "def test_a():\n    bad = 0\n    for row in rows():\n        try:\n            assert row\n        except AssertionError:\n            bad = bad + 1\n"),
    ("docstring_args_incomplete", 'def f(a, b):\n    """Do.\n\n    Args:\n      a, b: the two sides.\n    """\n'),
    ("docstring_args_incomplete", 'def f(*args, **kwargs):\n    """Do.\n\n    Args:\n        \\\\*args: one.\n        - `kwargs`(int): two.\n    """\n'),
    ("duplicate_condition", "def f():\n    if attempt():\n        return 1\n    elif attempt():\n        return 2\n"),
    (
        "dead_cli_flag",
        (
            "import argparse\n\n\nclass Show(argparse.Action):\n    def __call__(self, parser, namespace, values, option_string=None):\n        parser.exit()\n\n\n"
            "p = argparse.ArgumentParser()\np.add_argument('--list-models', action=Show, nargs=0)\np.parse_args()\n"
        ),
    ),
]


@pytest.mark.parametrize(("check", "source"), _QUIET)
def test_a_safe_form_is_not_reported(tmp_path, check, source):
    assert _found(check, tmp_path, {"test_m.py": source} if check.startswith("assert") else {"m.py": source}) == 0


def test_an_accumulator_of_an_unrelated_class_has_no_owner_elsewhere(tmp_path):
    owner = "class A:\n    def __init__(self):\n        self.errors = {}\n\n    def _inc(self, key):\n        self.errors[key] = self.errors.get(key, 0) + 1\n\n    def run(self):\n        self._inc('x')\n"
    other = "class B:\n    def __init__(self):\n        self.errors = {}\n\n    def run(self, name):\n        self.errors[name] += 1\n"
    assert _found("accumulator_helper_bypassed", tmp_path, {"a.py": owner, "b.py": other}) == 0


def test_a_callable_named_by_a_dotted_string_is_alive(tmp_path):
    source = "def create_app():\n    pass\n\n\ndef main():\n    run('app:create_app')\n\n\nmain()\n"
    assert _found("dead_public_callable", tmp_path, {"app.py": source}) == 0


@pytest.mark.parametrize(
    "source",
    ["import re as _re\nP = _re.compile(r'password=\\S+')\n", "from re import compile as rc\nP = rc(pattern=r'password=\\S+')\n", "import re\nPAT = r'password=\\S+'\nP = re.compile(PAT)\n"],
)
def test_a_credential_pattern_in_any_spelling(tmp_path, source):
    assert _found("duplicate_credential_regex", tmp_path, {"m.py": source}) == 1


def test_an_assert_in_an_async_loop_is_reported(tmp_path):
    assert _found("assert_in_loop_first_failure_only", tmp_path, {"test_m.py": "async def test_a():\n    async for row in rows():\n        assert row\n"}) == 1
