"""Scanned text becomes a syntax tree only in ``_core.source``, which keeps the compiler's own warnings out of it.

``ast.parse`` prints a warning for an invalid escape such as ``"\\d"``. Where a test run turns warnings into errors it raises ``SyntaxError`` instead, and a
gate that parsed by itself then called a valid file unparsable, or a quoted annotation no annotation.
"""

from __future__ import annotations

import ast
import warnings
from pathlib import Path

import pytest

from py_ci_shared._core import ImportAliases, parse_file
from py_ci_shared._core.shared_helpers import union_members

SRC = Path(__file__).resolve().parents[1] / "src" / "py_ci_shared"
DOOR = "_core/source.py"


def _parsers(tree: ast.Module) -> "list[int]":
    """The lines that name ``ast.parse`` or the builtin ``compile``."""
    aliases = ImportAliases.from_tree(tree)
    named = [(node.lineno, aliases.qualified_name(node)) for node in ast.walk(tree) if isinstance(node, (ast.Name, ast.Attribute))]
    return sorted(line for line, name in named if name in ("ast.parse", "compile"))


def test_only_the_shared_reader_parses():
    found = {path.relative_to(SRC).as_posix(): _parsers(parse_file(path)) for path in sorted(SRC.rglob("*.py"))}
    assert found.pop(DOOR), "the door has moved"
    assert {rel: lines for rel, lines in found.items() if lines} == {}, "use parse_text, quiet_parse or parse_expression of _core.source"


def test_the_check_sees_every_spelling():
    source = "import ast as a\nfrom ast import parse as p\nimport re\na.parse(s)\np(s)\ncompile(s, f, 'exec')\nre.compile(s)\nrow.parse(s)\n"
    assert _parsers(ast.parse(source)) == [4, 5, 6]


@pytest.mark.parametrize("action", ["always", "error"])
def test_an_invalid_escape_in_a_quoted_annotation_is_neither_printed_nor_an_error(action):
    annotation = ast.Constant(r"Literal['\d'] | None")
    with warnings.catch_warnings(record=True) as said:
        warnings.simplefilter(action)
        members = union_members(annotation, ImportAliases.from_tree(ast.parse("")))
    assert len(members) == 2 and members[1] == "None"
    assert said == []
