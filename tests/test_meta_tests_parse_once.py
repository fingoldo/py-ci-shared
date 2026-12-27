"""A meta-test that parses the corpus itself is named; a snippet and a marked single file pass."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.meta_tests_parse_once import assert_meta_tests_parse_once, find_meta_tests_parsing_by_themselves

_MODULE = """import ast
from textwrap import dedent
from ast import parse as read_tree
from py_ci_shared._core import scan_python


def corpus(paths, own_parser):
    for path in paths:
        ast.parse(path.read_text())
        read_tree(path.read_text())
        compile(path.read_text(), str(path), "exec", ast.PyCF_ONLY_AST)
    scan_python(paths)
    own_parser(paths)


def fine(path):
    ast.parse("x = 1")
    ast.parse(dedent(\"\"\"
        y = 2
    \"\"\"))
    compile("x", "f", "exec")
    ast.parse(path.read_text())  # one-parse-ok: one named file
"""


def _tests(tmp_path: Path) -> Path:
    (tmp_path / "test_it.py").write_text(_MODULE, encoding="utf-8")
    return tmp_path


def test_every_own_parse_is_named_and_the_others_pass(tmp_path):
    found = find_meta_tests_parsing_by_themselves(_tests(tmp_path), parsers=("own_parser",), use_git=False)
    assert [finding.line for finding in found] == [9, 10, 11, 12, 13]


def test_the_assert_names_the_module_and_an_exempt_one_passes(tmp_path):
    root = _tests(tmp_path)
    with pytest.raises(AssertionError, match=r"test_it\.py"):
        assert_meta_tests_parse_once(root, use_git=False)
    assert_meta_tests_parse_once(root, exempt=("test_it.py",), use_git=False)
