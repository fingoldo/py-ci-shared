"""What ``black_filtered_apply`` writes is the code that was there: checked with Black itself, in process, on files that the filter once broke."""

from __future__ import annotations

import ast
import subprocess
import warnings

import pytest

black = pytest.importorskip("black")

from py_ci_shared import black_filtered_apply as bfa
from py_ci_shared.black_filtered_apply import UnsafeMergeError, filtered_apply, main

_NEL, _LINE_SEPARATOR = chr(0x85), chr(0x2028)


# Black 25, the last for Python 3.9, puts a multi-line string argument on a line of its own and leaves "# type:ignore" as it is
_BLACK_26 = pytest.mark.skipif(int(black.__version__.split(".")[0]) < 26, reason="what this Black writes differs from Black 26")


def _black(source: str) -> str:
    return black.format_str(source, mode=black.Mode(line_length=160))


def _applied(source: str) -> str:
    return filtered_apply(source, _black(source))


_BROKEN_ONCE = {
    "the closing quotes of a class docstring": 'class A:\n    """Holds a value.\n\n    """\n    def __init__(self, v):\n        self.v = v\n',
    "the closing quotes of a module docstring": '"""Tools for the import.\n\n"""\nimport os\nx  =  1\n',
    "a statement between two hunks": ('def area(w, h):\n    return w * h\n\nLIMIT = int(\'10\')\n\nQUERY = str("""select 1\nfrom t""",\n            )\n'),
    "the block of a statement": (
        'def run(ready, log):\n  log.append("start")\n  if ready:\n    log.append("ready")\n    log.append("""delete\nall""")\n  return log\n'
    ),
    "a form feed before a docstring in single quotes": "import os\n\f\nclass A:\n    '''Holds.\n    A value.'''\n    x  =  1\n",
    "a form feed in a string": "x = '''a\fb\n\f\nc'''\ny  =  1\n",
    "a next line character in a string": f"x = '''a{_NEL}b\n{_NEL}\nc'''\ny  =  1\nf = 1; g = 2\n",
    "a line separator in a comment": f"# a{_LINE_SEPARATOR}b\nx = '''a\nb'''\ny  =  1\n",
}


@pytest.mark.parametrize("name", _BROKEN_ONCE)
def test_the_result_is_the_same_code(name):
    """Each of these was written as another program or as a syntax error, with exit code 0: the hunks of a diff were taken or left one by one."""
    source = _BROKEN_ONCE[name]
    result = _applied(source)
    black.assert_equivalent(source, result)
    assert _applied(result) == result, "a second run changes the file again"


def test_what_can_be_told_apart_is_still_applied():
    result = _applied(_BROKEN_ONCE["a statement between two hunks"])
    assert 'LIMIT = int("10")\n' in result and "def area(w, h):\n    return w * h\n\nLIMIT" in result, "Black's second blank line is a refused class"
    result = _applied(_BROKEN_ONCE["the closing quotes of a module docstring"])
    assert "\nx = 1\n" in result and "\nimport os\nx" in result


@_BLACK_26
def test_a_block_that_black_indents_anew_keeps_what_the_filter_refuses():
    """The statements move to the new indentation as they were written: one line of two statements stays one line, a packed call stays packed."""
    source = (
        "def f(ready, log):\n"
        "  a = 1; b = 2\n"
        "  call(a, {'k': b, 'l': 2, })\n"
        '  log.append("""delete\n  all\nof it""")\n'
        "  # why\n"
        "  if ready:\n"
        "    return (a)\n"
        "  return log\n"
    )
    result = _applied(source)
    black.assert_equivalent(source, result)
    assert result == (
        "def f(ready, log):\n"
        "    a = 1; b = 2\n"
        "    call(a, {'k': b, 'l': 2, })\n"
        '    log.append("""delete\n  all\nof it""")\n'
        "    # why\n"
        "    if ready:\n"
        "        return a\n"
        "    return log\n"
    )
    assert _applied(result) == result


def test_a_file_that_was_never_broken_gets_what_it_always_got():
    source = "import os, sys\n\nx = {  'a':1 }\n\ny = 1; z = 2\n\nfoo(1, 2)\n\ndef f(a, b):\n\n    return (a)\n"
    assert _applied(source) == 'import os, sys\n\nx = {"a": 1}\n\ny = 1; z = 2\n\nfoo(1, 2)\n\ndef f(a, b):\n\n    return a\n'


@_BLACK_26
def test_a_type_comment_may_get_its_space():
    """Black writes ``# type: ignore`` for ``# type:ignore``. That is the same comment, although its words are others."""
    assert _applied("def f(b):\n    x = b['k']\n    return x  # type:ignore\n") == 'def f(b):\n    x = b["k"]\n    return x  # type: ignore\n'


@pytest.mark.parametrize(
    ("source", "formatted"),
    [
        ("x = 1  # keep\ny  =  2\nz = 3\n", "x = 1\ny = 2\nz = 3\n"),
        ("# one\nx  =  1\ny = 2\n", "x = 1\ny = 2\n"),
        ("x = 1\ny  =  2\n", "x = 1\ny = 3\n"),
    ],
    ids=["the comment of a line", "a comment line", "a value"],
)
def test_a_change_of_the_code_is_never_taken(source, formatted):
    """Not Black's doing, but nothing else may come through either: what the formatter says is compared, not believed."""
    try:
        result = filtered_apply(source, formatted)
    except UnsafeMergeError:
        return
    if result != formatted:  # Black's own text, whole, is Black's responsibility
        assert ast.dump(ast.parse(result)) == ast.dump(ast.parse(source)) and result.count("#") == source.count("#")


def test_a_file_that_this_python_cannot_parse_is_not_merged():
    source = "x = 1\nprint 'a'\nz = 3\ny = f(1, 2)\n"
    with pytest.raises(UnsafeMergeError, match="cannot parse the file"):
        filtered_apply(source, 'x = 1\nprint "a"\nz = 3\ny = f(\n    1,\n    2,\n)\n')
    assert filtered_apply(source, source) == source


def test_a_byte_order_mark_stays_where_it_is():
    pytest.importorskip("black", minversion="26", reason="Black 25, the last for Python 3.9, cannot parse a byte order mark")
    assert _black("\ufeffx  =  1\n") in ("x = 1\n", "\ufeffx = 1\n")
    assert filtered_apply("\ufeffx  =  1\n", "\ufeffx = 1\n") == filtered_apply("\ufeffx  =  1\n", "x = 1\n") == "\ufeffx = 1\n"


# ---- the command line ----


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A folder with a configuration; Black runs in this process, on the text that the tool gives it."""
    (tmp_path / "pyproject.toml").write_text("[tool.black]\nline-length = 160\n", encoding="utf-8")

    def run(src, _config, filename=None, *, encoding="utf-8"):
        try:
            return _black(src)
        except Exception as exc:
            raise RuntimeError(f"black failed: {exc}") from exc

    monkeypatch.setattr(bfa, "run_black_stdin", run)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _exit_code(*args: str) -> int:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            main(["--config", "pyproject.toml", *args])
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def test_one_bad_file_does_not_hide_the_ones_behind_it(repo, capsys):
    for name, text in {"a.py": "x  =  1\n", "b.py": "def f(:\n", "c.py": "y  =  1\n"}.items():
        (repo / name).write_text(text, encoding="utf-8")
    assert _exit_code("--write", "a.py", "b.py", "c.py") == 1
    printed = capsys.readouterr()
    assert (repo / "a.py").read_text(encoding="utf-8") == "x = 1\n" and (repo / "c.py").read_text(encoding="utf-8") == "y = 1\n"
    assert "ERROR: b.py: " in printed.err and printed.out.count("WROTE") == 2


@pytest.mark.parametrize(("args", "said"), [((), "no file to format"), (("folder",), "not a file: folder"), (("gone.py",), "not a file: gone.py")])
def test_nothing_to_format_is_no_success(repo, capsys, args, said):
    (repo / "folder").mkdir()
    assert _exit_code("--write", *args) == 2
    assert said in capsys.readouterr().err


def test_an_edit_saved_while_black_ran_is_kept(repo, monkeypatch, capsys):
    shared = repo / "shared.py"
    shared.write_text("x  =  1\n", encoding="utf-8")
    saved = "x  =  1\n\n\ndef added():\n    return 1\n"

    def run(src, _config, filename=None, *, encoding="utf-8"):
        shared.write_text(saved, encoding="utf-8")
        return _black(src)

    monkeypatch.setattr(bfa, "run_black_stdin", run)
    assert _exit_code("--write", "shared.py") == 1
    assert shared.read_text(encoding="utf-8") == saved
    assert "ERROR: shared.py: FileChangedError" in capsys.readouterr().err


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_write_is_followed_by_a_clean_check(repo, capsys, newline):
    broken = repo / "broken.py"
    broken.write_bytes(_BROKEN_ONCE["the block of a statement"].replace("\n", newline).encode("utf-8"))
    assert _exit_code("--write", "broken.py") == 0
    assert _exit_code("--check", "broken.py") == 0, capsys.readouterr().out
    raw = broken.read_bytes()
    assert raw.count(b"\r\n") == (raw.count(b"\n") if newline == "\r\n" else 0)


def test_a_file_is_written_in_the_encoding_that_it_names(tmp_path):
    """With Black in a process of its own: it reads the bytes by the ``coding`` line, which the tool once ignored."""
    (tmp_path / "pyproject.toml").write_text("[tool.black]\nline-length = 160\n", encoding="utf-8")
    word = "".join(map(chr, (0x441, 0x43B, 0x43E, 0x432, 0x43E)))
    path = tmp_path / "old.py"
    path.write_bytes(f"# -*- coding: cp1251 -*-\nx  =  '{word}'\n".encode("cp1251"))
    main(["--config", str(tmp_path / "pyproject.toml"), "--write", str(path)])
    assert path.read_bytes() == f'# -*- coding: cp1251 -*-\nx = "{word}"\n'.encode("cp1251")


def test_check_judges_a_file_whose_name_is_not_ascii(tmp_path, capsys):
    """Black printed the name in the code page of the machine, no file matched it, and the folder was called clean."""
    (tmp_path / "pyproject.toml").write_text("[tool.black]\nline-length = 160\n", encoding="utf-8")
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "packed.py").write_text("a = 1; b = 2\n", encoding="utf-8")
    name = "".join(map(chr, (0x438, 0x43C, 0x44F))) + ".py"
    (package / name).write_text("x  =  'a'\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["--config", str(tmp_path / "pyproject.toml"), "--check", str(package)])
    printed = capsys.readouterr().out
    assert exc.value.code == 1 and "1/2 files" in printed and name in printed


def test_a_name_that_matches_no_file_has_the_whole_batch_checked(tmp_path, monkeypatch):
    import subprocess

    said = b"would reformat a.py\nwould reformat \xef\xbf\xbd\xef\xbf\xbd.py\n"
    monkeypatch.setattr(bfa.subprocess, "run", lambda cmd, **_: subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=said))
    assert bfa.files_black_would_change(["a.py", "b.py", "c.py"], "pyproject.toml") == ["a.py", "b.py", "c.py"]
    said = b"would reformat a.py\n"
    monkeypatch.setattr(bfa.subprocess, "run", lambda cmd, **_: subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=said))
    assert bfa.files_black_would_change(["a.py", "b.py", "c.py"], "pyproject.toml") == ["a.py"]


@pytest.mark.parametrize(
    "source",
    [
        "def f(a, b):\n    import os\n    if a: return 1\n\n    if b: return 2\n",
        "def f(a, b):\n    import os\n    a = 1; b = 2\n\n    foo(a, b,)\n",
        "import os\ndef f(): return 1\n\ndef g(): return 2\n",
    ],
    ids=["one-line ifs", "a semicolon and a trailing comma", "one-line functions"],
)
def test_a_blank_line_that_black_inserts_opens_no_way_for_an_excluded_change(tmp_path, source):
    """Each of the two statements alone was refused. Together Black's blank line matched the one between them, and both were split."""
    pytest.importorskip("black")
    config = tmp_path / "pyproject.toml"
    config.write_text("[tool.black]\nline-length = 160\n", encoding="utf-8")
    path = tmp_path / "a.py"
    path.write_text(source, encoding="utf-8")
    bfa.main(["--config", str(config), "--write", str(path)])
    assert path.read_text(encoding="utf-8") == source


def test_a_batch_fits_into_one_command_line_and_one_that_cannot_start_is_checked_file_by_file(monkeypatch, capsys):
    names = [f"{'long_folder_name/' * 14}{number:03}.py" for number in range(300)]
    lengths = []

    def run(cmd, **_):
        lengths.append(sum(len(word) + 3 for word in cmd))
        if len(lengths) == 1:
            raise FileNotFoundError(2, "The filename or extension is too long")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(bfa.subprocess, "run", run)
    flagged = bfa.files_black_would_change(names, "pyproject.toml")
    assert len(lengths) > 2 and max(lengths) < 32_000
    assert flagged == names[: len(flagged)] and 0 < len(flagged) < 200 and "each is checked alone" in capsys.readouterr().err
