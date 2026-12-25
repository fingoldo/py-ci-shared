"""_shell_blocks: block membership of shell statements and the run: scripts of workflow files (audit 41-F12)."""

from __future__ import annotations

import subprocess

import pytest
from _working_bash import working_bash

from py_ci_shared._shell_blocks import TOP_LEVEL, logical_lines, parse_shell, shell_commands, value_beside, workflow_run_scripts


def _blocks(script: str) -> "dict[str, int]":
    return {s.text: s.block for s in parse_shell(script.splitlines())}


def test_if_then_else_bodies_are_distinct_and_the_condition_belongs_to_the_outer_block() -> None:
    b = _blocks("if probe; then\n  a\nelse\n  b\nfi\nc\n")
    assert b["probe"] == b["c"] == TOP_LEVEL
    assert len({b["a"], b["b"], TOP_LEVEL}) == 3


def test_one_line_forms_and_case_clauses() -> None:
    b = _blocks('if x; then a; b; fi; c\ncase "$v" in\n  p|q) d; e ;;\n  *) f ;;\nesac\ng\n')
    assert b["a"] == b["b"] != b["c"] == TOP_LEVEL
    assert b["d"] == b["e"] != b["f"]
    assert b["g"] == TOP_LEVEL


def test_groups_functions_and_subshells() -> None:
    stmts = {s.text: s for s in parse_shell("f() {\n  a\n}\nx || { b; c; }\n(d)\ne\n".splitlines())}
    assert stmts["a"].in_function and not stmts["b"].in_function
    assert stmts["b"].block == stmts["c"].block != TOP_LEVEL and stmts["c"].conditional is False
    assert stmts["d"].block != TOP_LEVEL and stmts["e"].block == TOP_LEVEL


def test_conditional_flag_follows_and_or() -> None:
    s = {x.text: x for x in parse_shell(["a && b; c || d"])}
    assert [s[k].conditional for k in "abcd"] == [False, True, False, True]


def test_heredocs_quotes_continuations_and_comments() -> None:
    texts = [s.text for s in parse_shell(["cat <<-'EOF'", "\tfi", "\tEOF", "echo 'a; b' \\", "  c  # note; hidden", 'echo "x', 'y"; last'])]
    assert texts == ["cat <<-'EOF'", "echo 'a; b' c", 'echo "x\ny"', "last"]


def test_substitutions_do_not_split() -> None:
    assert [s.text for s in parse_shell(["x=$(a; b) && y=`c; d`; (( n++ )); echo $((1+2)) 2>&1"])] == [
        "x=$(a; b)",
        "y=`c; d`",
        "(( n++ ))",
        "echo $((1+2)) 2>&1",
    ]


def test_run_scripts_of_a_workflow() -> None:
    text = (
        "steps:\n  - name: a\n    run: |\n      one\n\n      two\n    env:\n      K: v\n"
        "  - run: inline cmd\n  - run: 'quoted'\n    shell: python\n  - uses: x\n"
    )
    got = workflow_run_scripts(text)
    assert [(s.first_line, s.lines, s.shell) for s in got] == [
        (3, ["one", "", "two"], "bash"),
        (8, ["inline cmd"], "bash"),
        (9, ["quoted"], "python"),
    ]


def test_a_shell_key_of_the_next_step_is_not_this_steps_shell() -> None:
    text = "steps:\n  - name: a\n    run: one\n  - shell: python\n    run: two\n"
    assert [s.shell for s in workflow_run_scripts(text)] == ["bash", "python"]


def test_a_last_case_clause_without_double_semicolon_does_not_swallow_the_rest() -> None:
    b = _blocks('case "$v" in\n  a) one\n  ;;\n  b) two\nesac\nafter\n')
    assert b["after"] == TOP_LEVEL and b["two"] != TOP_LEVEL
    b = _blocks('case "$v" in a) x ;; b) y ;; esac; z\n')
    assert b["z"] == TOP_LEVEL


def test_a_quote_left_open_over_many_lines_joins_them_in_one_pass() -> None:
    # quadratic before: every added line rescanned the whole joined text for the open quote
    lines = ['echo "start'] + [f"line {k}" for k in range(5000)] + ['end"', "after"]
    got = list(logical_lines(lines))
    assert got[0][0] == 0 and got[0][1].endswith('end"') and got[1] == (len(lines) - 1, "after")


def test_a_quote_closed_on_a_later_line_is_joined_and_an_escaped_quote_is_not_a_close() -> None:
    assert list(logical_lines(['echo "a', 'b"', "x"])) == [(0, 'echo "a' + chr(10) + 'b"'), (2, "x")]
    # an escaped quote inside double quotes does not close them, so the next line still joins
    assert list(logical_lines(['echo "a ' + chr(92) + '"', "next"])) == [(0, 'echo "a ' + chr(92) + '"' + chr(10) + "next")]


_OTHER_STEP = "  - uses: a\n    with:\n      ref: other\n"


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("  - with:\n      repository: o/r\n      ref: v1\n", "v1"),
        ("  - with:\n      ref: 'v1'  # why\n      # a comment\n\n      repository: o/r\n", "v1"),
        ("  - repository: o/r\n    ref: v1\n", "v1"),
        ("  - ref: v1\n    repository: o/r\n", "v1"),
        (_OTHER_STEP + "  - with:\n      repository: o/r\n", None),
        ("  - with:\n      repository: o/r\n" + _OTHER_STEP, None),
        ("  - with:\n      repository: o/r\n    ref: v1\n", None),
        ("  - with:\n      repository: o/r\n      ref:\n", None),
        ("  - with:\n      repository: o/r\n      ref: ${{ inputs.ref }}\n", "${{ inputs.ref }}"),
        ('  - with:\n      repository: o/r\n      ref: "${{ inputs.ref }}"\n', "${{ inputs.ref }}"),
    ],
)
def test_a_value_beside_a_key_comes_from_the_same_mapping(text: str, value: "str | None") -> None:
    lines = text.splitlines()
    index = next(i for i, line in enumerate(lines) if "repository:" in line)
    assert value_beside(lines, index, "ref") == value


#: Scripts whose lines are easy to read wrongly. Each calls ``say`` for every command that a reader could lose or invent.
_SCRIPTS = {
    "apostrophe in a comment": "say one\n# the requirement's marker\nsay two\n",
    "apostrophe in a comment behind a command": "say one # it's one\nsay two\n",
    "two apostrophes in two comments": "# it's\nsay one\n# isn't it\nsay two\n",
    "a quote in a comment": 'say one # "open\nsay two\n',
    "a comment that ends in a backslash": "say one # a \\\nsay two\n",
    "a heredoc operator in a comment": "say one # cat <<EOF\nsay two\n",
    "a heredoc operator in a string": 'say "usage: x <<EOF"\nsay two\n',
    "a hash inside a word": "say a#b\nsay two\n",
    "a hash in a quoted word": "say 'a # b'\nsay \"c # d\"\n",
    "length and prefix": 'X=abc\nsay ${#X} ${X#a} "${X##*b}"\nsay two\n',
    "the number of arguments": "say $#\nsay two\n",
    "arithmetic with a shift": "n=2\nsay $((1 << n))\nsay two\n",
    "arithmetic with a base": "say $((16#ff)) x\nsay two\n",
    "a here-string": 'cat <<<"it\'s" >/dev/null\nsay two\n',
    "a heredoc": "cat >/dev/null <<EOF\nit's\nsay no\nEOF\nsay two\n",
    "a heredoc with a dash": "cat >/dev/null <<-EOF\n\tit's\n\tEOF\nsay two\n",
    "a heredoc with a number in its name": "cat >/dev/null <<EOF1\nit's\nEOF1\nsay two\n",
    "a heredoc with a dash in its name": "cat >/dev/null <<END-OF\nit's\nEND-OF\nsay two\n",
    "a heredoc with a quoted name of two words": "cat >/dev/null <<'THE END'\nit's\nTHE END\nsay two\n",
    "two heredocs": "cat >/dev/null <<A; cat >/dev/null <<B\nit's a\nA\nit's b\nB\nsay two\n",
    "a heredoc in a quoted substitution": "say \"$(cat <<'EOF'\nit's\nEOF\n)\"\nsay two\n",
    "a heredoc whose line goes on": "cat <<EOF \\\n  >/dev/null\nit's\nEOF\nsay two\n",
    "a heredoc in front of a pipe": "cat <<EOF | cat >/dev/null\nit's\nEOF\nsay two\n",
    "a string over two lines": "say 'a\n# b'\nsay two\n",
    "a string over two lines with a substitution": 'say "$(echo "a b"\necho c)"\nsay two\n',
    "a comment in a quoted substitution": 'say "$(echo a # it\'s\n)"\nsay two\n',
    "a comment in a substitution": "say $(echo a # it's\n)\nsay two\n",
    "a hash in a nested quote": 'say "$(printf "%s # %s" a b)"\nsay two\n',
    "a hash in a nested quote over two lines": 'say "$(printf "%s # %s" a b |\n cat)"\nsay two\n',
    "a continued word": "say one\\\n#two\nsay three\n",
    "a continued line": "say one \\\n  two\nsay three\n",
    "a continued string": 'say "one \\\n  two"\nsay three\n',
    "a backslash in single quotes": "say 'one \\\ntwo'\nsay three\n",
    "two backslashes at the end": "say one\\\\\nsay two\n",
    "ansi quotes": "say $'it\\'s'\nsay two\n",
    "an escaped quote": "say it\\'s\nsay two\n",
    "an array over several lines": 'A=(\n  --frozen  # it\'s\n  --extra dev\n)\nsay "${A[@]}"\nsay two\n',
    "an array that grows": 'A=(-q)\nA+=(\n  --extra\n  dev\n)\nsay "${A[@]}"\n',
    "an array of strings": 'A=("a b"\n\'c # d\')\nsay "${A[@]}"\nsay two\n',
    "a subshell over lines": "(\n  say one  # it's\n)\nsay two\n",
    "a comment behind a bracket": "(say one)# it's\nsay two\n",
    "a comment behind a semicolon": "say one;# it's\nsay two\n",
    "a comment behind an and": "say one &&# it's\nsay two\n",
    "process substitution": 'cat <(echo "it\'s") >/dev/null\nsay two\n',
    "a group": "{ say one; } # it's\nsay two\n",
    "a case": "case x in\n  x) say one ;; # it's\nesac\nsay two\n",
    "empty lines": "\n\nsay one\n\n   # it's\n\nsay two\n",
    "a comment at the very end": "say one\n# it's",
}


@pytest.fixture(scope="module")
def said(tmp_path_factory: pytest.TempPathFactory) -> "dict[str, int]":
    """How many times the real bash runs ``say`` in each script."""
    folder = tmp_path_factory.mktemp("scripts")
    for number, text in enumerate(_SCRIPTS.values()):
        (folder / f"{number}.sh").write_bytes(text.encode())
    driver = f'say() {{ echo "SAID $script"; }}\nfor script in {{0..{len(_SCRIPTS) - 1}}}; do ( . "./$script.sh" ) 2>/dev/null; done\n'
    (folder / "driver.sh").write_bytes(driver.encode())
    done = subprocess.run([working_bash(), "driver.sh"], cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    lines = done.stdout.splitlines()
    return {name: lines.count(f"SAID {number}") for number, name in enumerate(_SCRIPTS)}


def _bash_major() -> int:
    done = subprocess.run([working_bash(), "-c", "echo ${BASH_VERSINFO[0]}"], capture_output=True, text=True, timeout=60)
    return int(done.stdout.strip())


@pytest.mark.parametrize("name", _SCRIPTS)
def test_the_reader_finds_the_commands_that_bash_runs(name: str, said: "dict[str, int]") -> None:
    if name.endswith("in a quoted substitution") and _bash_major() < 4:
        pytest.skip("bash 3.2, which macOS ships, misreads a quote inside $( ) inside quotes")
    found = [statement for statement in parse_shell(_SCRIPTS[name].splitlines()) if statement.words[:1] == ("say",)]
    assert len(found) == said[name] > 0


def test_an_apostrophe_in_a_comment_does_not_hide_the_rest_of_the_script() -> None:
    script = ["pip install -e .  # the project's own", "# it isn't pinned", "git clone https://example.org/x.git", "exit 0"]
    assert [(s.line, s.text) for s in parse_shell(script)] == [(0, "pip install -e ."), (2, "git clone https://example.org/x.git"), (3, "exit 0")]


@pytest.mark.parametrize(
    ("script", "handled"),
    [
        ("a || b; c", ["a"]),
        ("a && b || c\nd", ["a", "b"]),
        ("{ a; b; } || c\nd", ["a", "b"]),
        ("( a; b ) || c; d", ["a", "b"]),
        ("if a; then b; else c; fi\nd", ["a"]),
        ("if a; then b; fi || c\nd", ["a", "b"]),
        ("if a && b; then c; elif d; then e; fi; f", ["a", "b", "d"]),
        ("while a; do b; done; c", ["a"]),
        ("until a; do b; done", ["a"]),
        ("! a; b", ["! a"]),
        ("a | b || c; d", ["a", "b"]),
        ("a ||\nb\nc", ["a"]),
        ("a\nb || c", ["b"]),
        ("case x in\n  y) a || b ;;\n  z) c ;;\nesac\nd", ["a"]),
        ("f() {\n  a || b\n  c\n}\nf\nd", ["a"]),
        ("a; b & c || d", ["c"]),
    ],
)
def test_a_command_whose_failure_the_script_handles(script: str, handled: "list[str]") -> None:
    assert [statement.text for statement in parse_shell(script.split("\n")) if statement.handled] == handled


@pytest.mark.parametrize(
    ("script", "functions"),
    [
        (
            "f() {\n  a\n}\nb\nfunction g { c; }\nfunction h() { d; }\ni () { e; (j); }\nk() ( l )\nm",
            {"a": "f", "b": "", "c": "g", "d": "h", "e": "i", "j": "i", "l": "k", "m": ""},
        ),
        ("f() { g() { a; }; b; }; c", {"a": "g", "b": "f", "c": ""}),
        ("f()\n{\n  a\n}\nb", {"a": "f", "b": ""}),
    ],
)
def test_a_command_knows_the_function_around_it(script: str, functions: "dict[str, str]") -> None:
    assert {statement.text: statement.function for statement in parse_shell(script.split("\n"))} == functions


def test_an_empty_array_is_no_function_and_its_elements_are_words_of_one_command() -> None:
    first, second, third = parse_shell(["O=()", "O=(--override 'a b')  # it's optional", 'pip install "${O[@]}" .'])
    assert first.words == ("O=()",) and not first.in_function
    assert second.words == ("O=(--override", "'a b'")
    assert third.words == ("pip", "install", '"${O[@]}"', ".") and not third.in_function


@pytest.mark.parametrize(
    ("command", "words"),
    [
        ('x="$(cmd "a b")" y', ('x="$(cmd "a b")"', "y")),
        ("echo ${X:-a b} c", ("echo", "${X:-a b}", "c")),
        ("echo ${{ a && b }} c", ("echo", "${{ a && b }}", "c")),
        ("echo ${{ a || 'b c' }}", ("echo", "${{ a || 'b c' }}")),
        ("cmd 2>&1 >out", ("cmd", "2>&1", ">out")),
        ("cmd <(a; b) c", ("cmd", "<(a; b)", "c")),
    ],
)
def test_what_belongs_to_one_word(command: str, words: "tuple[str, ...]") -> None:
    assert [statement.words for statement in parse_shell([command])] == [words]


def test_a_command_knows_its_heredoc_and_the_brackets_around_it() -> None:
    script = ["(", "  cd x", "  python - <<'PY'", "import a", "PY", ")", "if b; then { c; }; fi"]
    cd, python, condition, c = parse_shell(script)
    assert python.heredoc == "import a" and not cd.heredoc
    assert cd.subshells == cd.within == python.subshells and len(cd.within) == 1
    assert condition.within == () and len(c.within) == 2 and c.subshells == ()


def test_the_commands_behind_a_comment_with_a_quote_are_seen_inside_a_string_too() -> None:
    script = ["bash -c 'one", '# it"s open', "two'", "three"]
    assert [words[0] for _, words in shell_commands(script)] == ["bash", "one", "two", "three"]
