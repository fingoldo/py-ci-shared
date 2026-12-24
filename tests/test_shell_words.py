"""_shell_words: the arguments that a program gets from the raw words of a shell command."""

from __future__ import annotations

from typing import Optional, Union

import pytest

from py_ci_shared._shell_blocks import TOP_LEVEL, parse_shell
from py_ci_shared._shell_words import Value, Variables, WordReader, assignments, is_known, shown, unknown, without_markers


def _reader(values: "Optional[dict[str, Value]]" = None, outputs: "Optional[dict[str, str]]" = None, fixed: "Optional[dict[str, Value]]" = None) -> WordReader:
    return WordReader(Variables(values), (), lambda script: (outputs or {}).get(script, unknown(f"$({script})")), fixed)


def _words(command: str, **known: Value) -> "list[str]":
    (statement,) = parse_shell([command])
    return _reader(known).words(statement.words)


@pytest.mark.parametrize(
    ("command", "words"),
    [
        ("a b  c", ["a", "b", "c"]),
        ("a 'b c' \"d e\"", ["a", "b c", "d e"]),
        ("a b'c d'\"e\"", ["a", "bc de"]),
        ("a ''", ["a", ""]),
        ('a "" b', ["a", "", "b"]),
        ('a "x \\"y\\" $"', ["a", 'x "y" $']),
        ("a '$X' '`b`'", ["a", "$X", "`b`"]),
        ("a b\\ c", ["a", "b c"]),
        (".venv\\Scripts\\python.exe -V", [".venv/Scripts/python.exe", "-V"]),
        ("a >out 2>&1 b", ["a", "b"]),
        ("a > out b", ["a", "b"]),
        ("a 2>/dev/null b", ["a", "b"]),
        ("a &>out b", ["a", "b"]),
        ("a <in b", ["a", "b"]),
        ("a '>' b", ["a", ">", "b"]),
        ('a "x>y" b', ["a", "x>y", "b"]),
        ("a <<<'text' b", ["a", "b"]),
    ],
)
def test_quotes_and_redirections(command: str, words: "list[str]") -> None:
    assert _words(command) == words


@pytest.mark.parametrize(
    ("command", "words"),
    [
        ("a $X", ["a", "b", "c"]),
        ('a "$X"', ["a", "b c"]),
        ('a "${X}d"', ["a", "b cd"]),
        ("a $X$X", ["a", "b", "cb", "c"]),
        ("a $env:X", ["a", "b", "c"]),
        ("a $NONE b", ["a", "b"]),
        ('a "$NONE" b', ["a", "", "b"]),
        ('a "${A[@]}" b', ["a", "x y", "z", "b"]),
        ("a ${A[*]}", ["a", "x y", "z"]),
        ('a "-p${A[@]}"', ["a", "-px y", "z"]),
        ('a "${A[0]}" "$A"', ["a", "x y", "x y"]),
        ('a "${EMPTY[@]}" b', ["a", "b"]),
        ("a ${NONE:-d e}", ["a", "d", "e"]),
        ('a "${NONE:-$X}"', ["a", "b c"]),
        ("a ${X:-d}", ["a", "b", "c"]),
        ("a ${MISSING-d} ${NONE-d} ${NONE:-}", ["a", "d"]),
        ("a ${X:+set} ${NONE:+set}", ["a", "set"]),
    ],
)
def test_variables_arrays_and_defaults(command: str, words: "list[str]") -> None:
    assert _words(command, X="b c", A=["x y", "z"], EMPTY=[], NONE="") == words


@pytest.mark.parametrize(
    ("command", "text"),
    [
        ("a $X", "a $X"),
        ('a ".[$X]"', "a .[$X]"),
        ("a ${X#v}", "a $X"),
        ("a ${#X}", "a $_X"),
        ("a $((1 + 2))", "a number"),
        ("a $(date +%s)", "a $(date_s)"),
        ("a `date`", "a $(date)"),
        ("a <(sort x)", "a file"),
        ("a $1", "a $1"),
    ],
)
def test_what_only_the_running_job_knows_is_marked_and_named(command: str, text: str) -> None:
    words = _words(command)
    assert not all(map(is_known, words))
    assert shown(" ".join(words)) == text


def test_the_known_part_of_a_word_stays_readable() -> None:
    (word,) = _words('"pandas==$VERSION"')
    assert without_markers(word) == "pandas==" and shown(word) == "pandas==$VERSION" and not is_known(word)


def test_the_output_of_a_substitution_is_split_like_a_variable() -> None:
    reader = _reader(outputs={"ls dist": "a.whl b.whl"})
    assert reader.words(["$(ls dist)", '"$(ls dist)"', "x-$(ls dist)"]) == ["a.whl", "b.whl", "a.whl b.whl", "x-a.whl", "b.whl"]


def test_what_the_runner_sets_wins_over_the_script() -> None:
    assert _reader({"PWD": "a"}, fixed={"PWD": "/work"}).words(["$PWD/x"]) == ["/work/x"]


def test_the_commands_inside_a_dropped_redirection_are_run_all_the_same() -> None:
    asked: "list[str]" = []

    def output(script: str) -> str:
        asked.append(script)
        return ""

    assert WordReader(Variables(), (), output).words(["cat", "<", "<(sort x)", ">$(name)"]) == ["cat"]
    assert asked == ["sort x", "name"]


@pytest.mark.parametrize(
    ("command", "found", "rest"),
    [
        ("A=1 B='2 3' cmd C=4", [("A", False, "1"), ("B", False, "'2 3'")], ["cmd", "C=4"]),
        ("A+=x", [("A", True, "x")], []),
        ("A=(a 'b c')", [("A", False, ["a", "'b c'"])], []),
        ("A=()", [("A", False, [])], []),
        ("A+=(-c file)", [("A", True, ["-c", "file"])], []),
        ("export A=1 B", [("A", False, "1")], []),
        ("local -a A=(--x y)", [("A", False, ["--x", "y"])], []),
        ("declare -r -x A=1", [("A", False, "1")], []),
        ("cmd A=1", [], ["cmd", "A=1"]),
        ("A[2]=x cmd", [("A", False, "x")], ["cmd"]),
    ],
)
def test_the_assignments_in_front_of_a_command(command: str, found: "list[tuple[str, bool, Union[str, list[str]]]]", rest: "list[str]") -> None:
    (statement,) = parse_shell([command])
    assert assignments(statement.words) == (found, rest)


def test_a_variable_that_one_branch_sets_is_known_only_where_every_branch_agrees() -> None:
    held = Variables({"X": "a", "Y": "a"})
    held.set("X", "b", block=3)
    held.set("Y", "a", block=3)
    assert held.value("X") is None and held.value("X", within=(3,)) == "b"
    assert held.value("Y") == "a"
    held.set("X", "c", TOP_LEVEL)
    assert held.value("X") == "c"
    with pytest.raises(KeyError):
        held.value("Z")


def test_a_variable_set_only_in_a_branch_is_unknown_behind_it() -> None:
    held = Variables()
    held.set("X", "b", block=3)
    assert held.value("X") is None and held.value("X", within=(2, 3)) == "b"


def test_an_array_that_a_branch_fills_or_grows_holds_every_element_it_can_have() -> None:
    held = Variables({"O": [], "A": ["-q"]})
    held.set("O", ["--override", "file"], block=1)
    held.set("A", ["-q", "-c", "file"], block=1)  # A+=(-c file) holds what was there before
    assert held.value("O") == ["--override", "file"]
    assert held.value("A") == ["-q", "-c", "file"]


def test_a_copy_of_the_variables_does_not_change_the_original() -> None:
    held = Variables({"X": "a"})
    copy = held.copy()
    copy.set("X", "b")
    copy.set("Y", "c", block=2)
    assert held.value("X") == "a"
    with pytest.raises(KeyError):
        held.value("Y")
