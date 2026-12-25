"""Lines are cut where ``ast`` counts them, and a word in a comment or a docstring is no code.

``str.splitlines`` also ends a line at a form feed, NEL, U+2028 and a few control characters. Behind one of those the line number of a node named another
line: a marker was not found, or the one of the next statement was, and a report quoted the wrong text.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

import py_ci_shared
from py_ci_shared._core import parse_source, scan_python
from py_ci_shared._core.source import code_lines, code_text, comment_tokens, source_lines, spelled_out, text_lines

SRC = Path(py_ci_shared.__file__).resolve().parent
ODD = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]


def _target_line(source: str) -> int:
    return next(node.lineno for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "target")


@pytest.mark.parametrize("char", ODD, ids=[f"U+{ord(c):04X}" for c in ODD])
@pytest.mark.parametrize("place", ["comment", "string"])
def test_a_line_break_that_only_str_splitlines_knows_moves_nothing(char, place):
    source = f"# one{char}two\ntarget = 1  # here\n" if place == "comment" else f's = """one{char}two"""\ntarget = 1  # here\n'
    line = _target_line(source)
    assert text_lines(source)[line - 1] == "target = 1  # here"
    assert source_lines(source)[line - 1] == "target = 1  # here\n"
    assert dict(comment_tokens(source))[line] == "# here"
    assert code_lines(source)[line - 1] == "target = 1  \n"
    assert source.splitlines()[line - 1] != "target = 1  # here", "the control: this character is one that str.splitlines breaks at"


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"], ids=["LF", "CRLF", "CR"])
def test_every_line_ending_python_knows_ends_a_line(newline):
    source = newline.join(["# first", 's = """a', 'b"""', "target = 1  # here", ""])
    line = _target_line(source)
    assert line == 4
    assert text_lines(source) == ["# first", 's = """a', 'b"""', "target = 1  # here"]
    assert dict(comment_tokens(source)) == {1: "# first", 4: "# here"}
    assert code_lines(source)[line - 1] == f"target = 1  {newline}"


def test_text_without_a_last_line_ending_and_empty_text():
    assert text_lines("a\nb") == ["a", "b"] == text_lines("a\nb\n")
    assert text_lines("a\n\n") == ["a", ""]
    assert text_lines("") == []


def test_the_lines_of_a_scanned_file_are_those_of_its_tree(tmp_path):
    (tmp_path / "m.py").write_bytes("# page\x0cbreak \u2028 here\ntarget = 1  # here\n".encode())
    (parsed,) = scan_python(tmp_path, use_git=False)
    assert parsed.lines[_target_line(parsed.source) - 1] == "target = 1  # here"


FUNCTION = '''def ranks(x):
    """Ties get different ranks here."""
    order = x.argsort()  # TODO: rankdata
    "a string used as a comment: searchsorted"
    note = "tied"; "unique"; \u0451 = "average"  # cumsum

    def inner():
        """bincount"""
        return order
    return inner
'''


def test_code_text_has_no_comment_and_no_docstring_and_keeps_the_code():
    func = ast.parse(FUNCTION).body[0]
    text = code_text(FUNCTION, func)
    assert not re.search(r"Ties|TODO|rankdata|searchsorted|unique|cumsum|bincount", text)
    assert all(kept in text for kept in ("order = x.argsort()", 'note = "tied"', '\u0451 = "average"', "return order", "return inner"))


def test_code_text_of_several_nodes_and_of_text_that_does_not_tokenize():
    tree = ast.parse("a = 1  # one\nb = 2  # two\n")
    assert code_text("a = 1  # one\nb = 2  # two\n", *tree.body) == "a = 1\n\nb = 2"
    assert code_lines("x = '''open  # not a comment") == ("x = '''open  # not a comment",), "the comments stay where nothing can tell them"


@pytest.mark.parametrize(
    ("literal", "text"),
    [
        ('"wt" "ree"', '"wtree"'),
        ("'wt' 'ree'", "'wtree'"),
        ('"wt"  # the first half\n     "ree"', '"wtree"'),
        ('"wt" \\\n     r"ree"', '"wtree"'),
        ('"""wt""" f"""ree"""', '"""wtree"""'),
        ('"wt", "ree"', '"wt", "ree"'),
        ('"wt" + "ree"', '"wt" + "ree"'),
    ],
)
def test_code_text_joins_adjacent_literals(literal, text):
    source = f"found = ({literal})\n"
    assert code_text(source, *ast.parse(source).body) == f"found = ({text})"


def _split_by_str(tree: ast.Module, scanner: bool) -> "list[int]":
    """Lines of ``source.splitlines()``, and in the scanners of ``code_audit`` of ``path.read_text(...).splitlines()``."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "splitlines":
            text = node.func.value
            name = getattr(text, "attr", getattr(text, "id", ""))
            read = isinstance(text, ast.Call) and getattr(text.func, "attr", "") == "read_text"
            if name in {"source", "src"} or (scanner and read):
                out.append(node.lineno)
    return out


def test_no_gate_cuts_python_source_with_str_splitlines():
    found = {}
    for path in sorted(SRC.rglob("*.py")):
        lines = _split_by_str(parse_source(path)[1], "code_audit" in path.parts)
        if lines:
            found[path.relative_to(SRC).as_posix()] = lines
    assert not found, f"use ParsedFile.lines, _core.source.text_lines or code_audit._base._read_src_lines: {found}"


@pytest.mark.parametrize("code, found", [("parsed.source.splitlines()", 1), ("src.splitlines(keepends=True)", 1), ("out.splitlines()", 0), ("p.read_text().splitlines()", 1)])
def test_the_ban_sees_the_call(code, found):
    assert len(_split_by_str(ast.parse(code), scanner=True)) == found


@pytest.mark.parametrize(
    "literal, read",
    [
        (r'"\x2ftmp"', '"/tmp"'),
        (r'"\u002ftmp"', '"/tmp"'),
        (r'"\U0000002ftmp"', '"/tmp"'),
        (r'"\57tmp"', '"/tmp"'),
        (r'"\N{SOLIDUS}tmp"', '"/tmp"'),
        (r'"\\x2ftmp"', r'"\\x2ftmp"'),
        ('"/t\\\nmp"', '"/tmp"'),
        ("\uff45nviron", "environ"),
        ('"/t" "mp"', '"/t" "mp"'),
        ("plain = 1", "plain = 1"),
    ],
)
def test_spelled_out_reads_a_literal_and_a_name_as_python_does(literal, read):
    assert spelled_out(literal) == read
