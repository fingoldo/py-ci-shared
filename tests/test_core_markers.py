"""``_core.markers``: one rule for the ``# <name>-ok: <reason>`` comments of every gate (audits 33-F32, 42-F3, 41-U4, 49-U6, 49-U7)."""

from __future__ import annotations

import ast

import pytest

from py_ci_shared._core import markers
from py_ci_shared._core.markers import has_marker, marker_hint, marker_reason, own_lines


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("x = 1  # lf-ok: reason", "reason"),
        ("x = 1  #lf-ok: reason", "reason"),
        ("x = 1  # lf-ok : reason", "reason"),
        ("# lf-ok: reason", "reason"),
        ("x = 1  # noqa: S108  # lf-ok: reason", "reason"),
        ("x = 1  # lf-ok: reason  # noqa: S108", "reason"),
        ("x = 1  # lf-ok: #123 tracks it", "#123 tracks it"),
        ("x = 1  # lf-ok: \u043f\u0440\u0438\u0447\u0438\u043d\u0430", "\u043f\u0440\u0438\u0447\u0438\u043d\u0430"),
        ('x = "#"; open("a.sh", "w")  # lf-ok: reason', "reason"),
        ("x = 1  # lf-ok", ""),
        ("x = 1  # lf-ok:", ""),
        ("x = 1  # lf-ok: --", ""),
        ("x = 1  # lf-ok:  # noqa: S108", ""),
        ("x = 1  # lf-ok: <reason>", ""),
        ("x = 1  # lf-ok reason without a colon", ""),
        ("x = 1  # not lf-ok: it is not", None),
        ("x = 1  # half-ok: reason", None),
        ("x = 1  # lf-okay: reason", None),
        ("x = 1  # lf-ok-ish: reason", None),
        ("x = '# lf-ok: reason'", None),
        ('call("# lf-ok: reason")', None),
        ('x = "#"; open("a.sh", "w")  # unrelated', None),
        ("no comment at all", None),
    ],
)
def test_the_reason_of_a_marker_that_opens_a_comment(line, expected):
    assert marker_reason([line], "lf-ok", 1) == expected
    assert has_marker([line], "lf-ok", 1) is bool(expected)
    assert has_marker([line], "lf-ok", 1, bare=True) is (expected is not None)


@pytest.mark.parametrize("spelling", ["lf-ok", "lf-ok:", "# lf-ok", "# lf-ok:"])
def test_a_gate_may_spell_its_marker_in_any_of_the_forms_in_use(spelling):
    assert marker_reason(["x = 1  # lf-ok: why"], spelling, 1) == "why"
    assert marker_hint(spelling, None) == "; or mark it `# lf-ok: <reason>`"


def test_the_comment_lines_above_count_and_the_comment_of_another_statement_does_not():
    """49-U6: ``a = Thread()  # thread-ok: joined below`` accepted the thread on the next line as well."""
    lines = ["a = f()  # x-ok: about a", "b = f()", "# x-ok: about c", "# in two lines", "c = f()", "", "# x-ok: a blank line ends the block", "", "d = f()"]
    assert [has_marker(lines, "x-ok", n) for n in (1, 2, 5, 9)] == [True, False, True, False]


def test_a_marker_counts_on_every_line_of_the_judged_code():
    lines = ["f(", "    a,  # x-ok: why", ")", "g()"]
    assert has_marker(lines, "x-ok", 1, 3)
    assert not has_marker(lines, "x-ok", 1)
    assert not has_marker(lines, "x-ok", 4)


def test_the_longest_of_several_reasons_is_returned():
    assert marker_reason(["# x-ok:", "# x-ok: short", "# x-ok: the longer reason", "f()"], "x-ok", 4) == "the longer reason"


def test_lines_outside_the_text_are_no_error():
    assert not has_marker([], "x-ok", 1)
    assert not has_marker(["f()  # x-ok: why"], "x-ok", 0)
    assert not has_marker(["f()  # x-ok: why"], "x-ok", 5)


def test_a_marker_inside_a_multi_line_string_is_not_a_comment():
    """Audit 42-F3: a docstring or fixture string mentioning the marker must not suppress a finding."""
    lines = ['x = """a', "# foo-ok: y", '"""', "y = 1  # foo-ok: real"]
    assert has_marker(lines, "foo-ok:", 2) is False
    assert has_marker(lines, "foo-ok:", 1, 3) is False
    assert has_marker(lines, "foo-ok:", 4) is True


def test_a_comment_after_the_closing_quotes_is_still_a_comment():
    assert has_marker(['x = """a', 'b"""  # foo-ok: real'], "foo-ok:", 2) is True


def test_text_that_is_not_python_keeps_the_line_rule():
    assert has_marker(["run: echo '", "  # foo-ok: y"], "foo-ok:", 2) is True
    assert has_marker(["- it's prose  # foo-ok: y"], "foo-ok:", 1) is True
    assert has_marker(["- run: echo '# foo-ok: y'"], "foo-ok:", 1) is False


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("long a = 0; // width-ok: a lane id", "a lane id"),
        ("long a = 0; /* width-ok: a lane id */ long b = 0;", "a lane id"),
        ("long a = 0; // width-ok:", ""),
        ("/* width-ok: */", ""),
        ("long a = 0; // see width-ok: elsewhere", None),
        ("#define N 4 # width-ok: not a comment in C", None),
    ],
)
def test_a_kernel_opens_its_comments_with_slashes(line, expected):
    assert marker_reason([line], "width-ok", 1, comment="//") == expected
    assert has_marker([line, "long c = 0;"], "width-ok", 2, comment="//") is (bool(expected) and line.startswith("/"))


def test_the_hint_names_the_marker_or_what_it_lacks():
    assert marker_hint("x-ok:", None, comment="//") == "; or mark it `// x-ok: <reason>`"
    assert "the # x-ok marker needs a reason" in marker_hint("x-ok", "")


def test_a_line_without_the_marker_is_never_tokenized(monkeypatch):
    """The search for the comment runs only on lines that contain the marker text: a config of millions of lines paid it on every line."""
    read: list[int] = []
    real = markers._comment

    def spy(lines, number, comment):
        """Record which lines reach the search, then delegate."""
        read.append(number)
        return real(lines, number, comment)

    monkeypatch.setattr(markers, "_comment", spy)
    lines = ["a = 1  # note", 'b = "x"', "c = 2  # lf-ok: why", "d = 3"]
    assert [has_marker(lines, "lf-ok", n) for n in range(1, 5)] == [False, False, True, False]
    assert read == [3]


def _lines_of(source: str, kind: type) -> "tuple[int, int]":
    return own_lines(next(n for n in ast.walk(ast.parse(source)) if isinstance(n, kind)))


def test_own_lines_of_an_expression_is_all_of_it_and_of_a_block_its_head():
    assert _lines_of("x = f(\n    1,\n)\n", ast.Call) == (1, 3)
    assert _lines_of("f = lambda: (\n    1\n)\n", ast.Lambda) == (1, 3)
    assert _lines_of("@d\n@e(\n    1\n)\ndef f(\n    a,\n):\n    # about f\n    return a\n", ast.FunctionDef) == (1, 8)
    assert _lines_of("def f(): return 1\n", ast.FunctionDef) == (1, 1)
    assert _lines_of("class C(\n    B,\n):\n    x = 1\n", ast.ClassDef) == (1, 3)
    assert _lines_of("if (\n    a\n):\n    b()\n    c()\n", ast.If) == (1, 3)


def test_own_lines_of_an_except_clause_reach_the_first_line_of_the_handler():
    source = "try:\n    f()\nexcept (\n    ValueError\n):\n    # why\n    pass\n    g()\n"
    assert _lines_of(source, ast.ExceptHandler) == (3, 7)


def test_a_marker_in_a_later_line_of_a_c_comment_is_read():
    block = ["/* The matrix is small.", " * width-ok: fits in cache", " */", "long c = 0;"]
    assert marker_reason(block, "width-ok", 2, comment="//") == "fits in cache"
    assert has_marker(block, "width-ok", 4, comment="//"), "the whole comment stands directly above the code"
    assert has_marker(["/* width-ok: host rounds", "   up to a power of two */", "long c = 0;"], "width-ok", 3, comment="//")
    assert has_marker(["long c = 0; /* first", "width-ok: a lane id */"], "width-ok", 1, 2, comment="//")


@pytest.mark.parametrize(
    "lines",
    [
        ["/* one */", "width-ok: this is code", "long c = 0;"],
        ["// see /* the note", "width-ok: this is code", "long c = 0;"],
        ["/* first", "width-ok: speaks for a */ long a = 0;", "long c = 0;"],
        ["/* first", "see width-ok: elsewhere */", "long c = 0;"],
        ["/* width-ok: far away", "*/", "long a = 0;", "long c = 0;"],
    ],
    ids=["closed", "line-comment", "code-behind", "not-at-the-start", "not-above"],
)
def test_what_is_not_the_comment_above_does_not_count(lines):
    assert not has_marker(lines, "width-ok", len(lines), comment="//")
