"""The quick way to the comments of a text that parses gives what the tokenizer gives."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from py_ci_shared._core import source as source_module
from py_ci_shared._core.source import comment_tokens

HERE = Path(__file__).resolve().parent

pytestmark = pytest.mark.skipif(sys.version_info >= (3, 12), reason="the tokenizer is quick there, and an f-string may hold the quotes that surround it")

SHAPES = {
    "a hash in a string": "x = '# no'  # yes\n",
    "an escaped quote": "x = 'it\\'s # no'  # yes\n",
    "a raw string that ends in two backslashes": "x = r'\\\\'  # yes\n",
    "a triple string with quotes": 'x = """a "quoted" # no\n\\""" # no\n"""  # yes\n# more\n',
    "single triple": "x = '''it's # no\n''\\''' '''  # yes\n",
    "an empty string beside another": "x = '' \"# no\" ''  # yes\n",
    "a string over two lines": "x = 'a \\\n# no'  # yes\n",
    "quotes in a comment": '# it\'s """ open\ny = 1  # yes\n',
    "a lone CR": "a = 1  # one\rb = 2  # two\r\nc = 3  # three\n",
    "a form feed": "a = 1\n\x0c# after\nb = '\x0c'  # yes",
    "an f-string": "x = f'{a!r:>{w}} # no {b[\"k\"]}'  # yes\n",
    "a prefix": "x = rb'\\' # no'  # yes\n",
    "nothing": "",
}


def _both(text: str) -> "tuple[list[tuple[int, str]], list[tuple[int, str]]]":
    compile(text, "<text>", "exec", dont_inherit=True)  # the quick way is for text that parses
    return list(source_module._comments_by_pattern(text)), list(source_module._comments_by_tokens(text))


@pytest.mark.parametrize("name", SHAPES)
def test_the_pattern_finds_the_comments_of_the_tokenizer(name: str) -> None:
    quick, exact = _both(SHAPES[name])
    assert quick == exact
    assert bool(exact) is (name != "nothing")


def test_both_ways_agree_on_every_test_module_here() -> None:
    files = sorted(HERE.glob("test_c*.py"))
    assert len(files) > 50
    for path in files:
        quick, exact = _both(path.read_text(encoding="utf-8"))
        assert quick == exact, path.name


def test_a_text_that_does_not_tokenize_is_still_an_error() -> None:
    with pytest.raises((SyntaxError, source_module.tokenize.TokenError)):
        comment_tokens("x = (  # open\n")
