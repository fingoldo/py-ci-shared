"""Tests for py_ci_shared.entry_points_read_argv."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import CorpusError, EmptyScanError, UnparsedFilesError
from py_ci_shared.entry_points_read_argv import RULE, assert_entry_points_read_argv, find_entry_points_read_argv

_START = '\nif __name__ == "__main__":\n    {}\n'
_DEAF = "def main(argv=None):\n    return argv == ['--check']\n"


def _tree(tmp_path: Path, **files: str) -> Path:
    for name, text in files.items():
        path = tmp_path / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _found(root: Path, **options: object) -> "list[tuple[str, int]]":
    return [(f.path, f.line) for f in find_entry_points_read_argv(root, use_git=False, **options)]  # type: ignore[arg-type]


REPORTED = {
    "compares the list": "def main(argv=None):\n    return argv == ['--check']\n",
    "looks a word up": "def main(argv=None):\n    return '--check' in (argv or ())\n",
    "an empty list for None": "def main(argv=None):\n    return parser().parse_args(argv or [])\n",
    "an empty list first": "def main(argv=None):\n    argv = argv or []\n    return parser().parse_args(argv)\n",
    "an empty list for None by a condition": "def main(argv=None):\n    return parser().parse_args(list(argv) if argv is not None else [])\n",
    "an empty default": "def main(argv=()):\n    return parser().parse_args(argv)\n",
    "a keyword": "def main(*, args=None):\n    return len(args or [])\n",
    "only logs it": "def main(argv=None):\n    logger.info('started with %s', argv)\n    return bool(argv)\n",
    "a deaf helper": "def main(argv=None):\n    return run(argv)\n\ndef run(words):\n    return words == ['--check']\n",
    "helpers in a circle": "def main(argv=None):\n    return run(argv)\n\ndef run(words):\n    return words or main(words)\n",
    "a coroutine": "async def main(argv=None):\n    return argv == ['--check']\n",
}

NOT_REPORTED = {
    "parse_args": "def main(argv=None):\n    return parser().parse_args(argv)\n",
    "parse_args by keyword, into the same name": "def main(args=None):\n    args = parser().parse_known_args(args=args)\n    return args\n",
    "a list of it, and None for None": "def main(argv=None):\n    return parser().parse_args(list(argv) if argv is not None else None)\n",
    "None first": "def main(argv=None):\n    return parser().parse_args(args=None if None is argv else [*argv])\n",
    "a list of it by a truth test": "def main(argv=None):\n    return parser().parse_args(list(argv) if argv else None)\n",
    "a list of it by and": "def main(argv=None):\n    return parser().parse_args(argv and list(argv))\n",
    "a condition that asks something else": "def main(argv=None):\n    return parser().parse_args(['--quiet'] if QUIET else argv)\n",
    "a list of it under its own name": "def main(argv=None):\n    argv = None if not argv else list(argv)\n    return parser().parse_args(argv)\n",
    "a list of it under another name": "def main(argv=None):\n    words = list(argv) if argv is not None else None\n    return parser().parse_args(words)\n",
    "sys.argv": "import sys\n\ndef main(argv=None):\n    argv = sys.argv[1:] if argv is None else argv\n    return argv == ['--check']\n",
    "sys.argv under another name": "from sys import argv as typed\n\ndef main(argv=None):\n    return (argv or typed[1:]) == ['--check']\n",
    "a helper that reads sys.argv": "import sys\n\ndef typed():\n    return sys.argv[1:]\n\ndef main(argv=None):\n    return (argv or typed()) == ['--check']\n",
    "a helper that parses": "def main(argv=None):\n    return run(argv)\n\ndef run(words):\n    return parser().parse_args(words)\n",
    "a function from elsewhere": "from tools import run\n\ndef main(argv=None):\n    return run(argv)\n",
    "a parameter nobody uses": "def main(argv=None):\n    return 0\n",
    "no such parameter": "def main(paths=None):\n    return paths or ['src']\n",
    "a decorator": "@command()\ndef main(args=None):\n    return args == ['x']\n",
    "a marker": "def main(argv=None):  # argv-ok: the hook runner starts it without options\n    return argv == ['--check']\n",
}


@pytest.mark.parametrize("name", sorted(REPORTED))
def test_a_command_that_never_sees_its_options_is_reported(tmp_path, name):
    source = REPORTED[name]
    assert _found(_tree(tmp_path, tool=source + _START.format("raise SystemExit(main())"))) == [("tool.py", 1)]


@pytest.mark.parametrize("name", sorted(NOT_REPORTED))
def test_a_command_that_sees_its_options_is_not_reported(tmp_path, name):
    assert _found(_tree(tmp_path, tool=NOT_REPORTED[name] + _START.format("raise SystemExit(main())"))) == []


@pytest.mark.parametrize("start", ["main()", "sys.exit(main())", "asyncio.run(main())", "main(None)", "main(argv=None)", "code = main()"])
def test_every_way_to_start_it_without_options_counts(tmp_path, start):
    assert _found(_tree(tmp_path, tool=_DEAF + _START.format(start))) == [("tool.py", 1)]


@pytest.mark.parametrize("start", ["main(sys.argv[1:])", "main(['--check'])", "other()", "print(main)"])
def test_a_start_with_options_or_none_at_all_does_not(tmp_path, start):
    assert _found(_tree(tmp_path, tool=_DEAF + _START.format(start))) == []
    assert _found(_tree(tmp_path, tool=_DEAF + "\nmain()\n")) == []  # runs at import time, which is another gate's business


_STARTS = [("from .cli import main", "main"), ("from pkg.cli import main", "main"), ("from . import cli", "cli.main"), ("import pkg.cli as cli", "cli.main")]


@pytest.mark.parametrize("line, name", _STARTS)
def test_a_main_module_that_imports_its_function(tmp_path, line, name):
    _tree(tmp_path, **{"src/pkg/__init__": "", "src/pkg/cli": _DEAF, "src/pkg/__main__": f"{line}\n\nraise SystemExit({name}())\n"})
    assert _found(tmp_path) == [("src/pkg/cli.py", 1)]


SCRIPTS = '[project]\nname = "pkg"\n\n[project.scripts]\n'


@pytest.mark.parametrize("target", ["pkg.cli:main", "pkg:main", "pkg.cli:main [extra]"])
@pytest.mark.parametrize("root", [".", "src"])
def test_a_console_script_is_an_entry_point(tmp_path, target, root):
    _tree(tmp_path, **{"src/pkg/__init__": "from .cli import main\n", "src/pkg/cli": _DEAF})
    (tmp_path / "pyproject.toml").write_text(f'{SCRIPTS}pkg = "{target}"\n', encoding="utf-8")
    assert [path for path, _ in _found(tmp_path / root)] == [("src/" if root == "." else "") + "pkg/cli.py"]


def test_the_table_of_another_pyproject_can_be_named(tmp_path):
    _tree(tmp_path, **{"pkg/cli": _DEAF})
    (tmp_path / "other.toml").write_text(f'{SCRIPTS}pkg = "pkg.cli:main"\ngone = "absent.module:main"\n', encoding="utf-8")
    assert _found(tmp_path) == []
    assert _found(tmp_path, pyproject=tmp_path / "other.toml") == [("pkg/cli.py", 1)]
    (tmp_path / "other.toml").write_text("[project\n", encoding="utf-8")
    with pytest.raises(CorpusError, match=r"other\.toml"):
        _found(tmp_path, pyproject=tmp_path / "other.toml")


def test_the_message_names_the_function_and_what_to_do(tmp_path):
    _tree(tmp_path, tool=_DEAF + _START.format("main()"))
    with pytest.raises(AssertionError) as failed:
        assert_entry_points_read_argv(tmp_path, use_git=False)
    text = str(failed.value)
    assert f"tool.py:1: [{RULE}] main() is started without an argument" in text and "hand argv to parse_args" in text and "# argv-ok: <reason>" in text


def test_a_file_that_cannot_be_parsed_and_an_empty_corpus_fail(tmp_path):
    with pytest.raises(EmptyScanError):
        _found(tmp_path)
    _tree(tmp_path, bad="def (:\n", good="x = 1\n")
    with pytest.raises(UnparsedFilesError, match=r"bad\.py"):
        _found(tmp_path)
    assert _found(tmp_path, allow_unparsed=True) == []
