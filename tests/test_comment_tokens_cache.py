"""The comments of a text are tokenized once however many texts are read in between, and the cache does not hold the texts."""

from __future__ import annotations

import gc
import tokenize

from py_ci_shared._core import source as core


def test_a_text_is_tokenized_once(monkeypatch) -> None:
    calls = []
    real = tokenize.generate_tokens
    monkeypatch.setattr(core.tokenize, "generate_tokens", lambda readline: calls.append(1) or real(readline))
    sources = [f"x = {i}  # cache probe {i}\n" for i in range(2000)]
    first = [core.comment_tokens(s) for s in sources]
    assert first[7] == ((1, "# cache probe 7"),)
    assert [core.comment_tokens(s) for s in sources] == first
    assert len(calls) == len(sources)


def test_the_cache_holds_no_source_text() -> None:
    class Text(str):
        """A text that can be found among the live objects."""

    core.comment_tokens(Text("value = 1  # held\n"))
    gc.collect()
    assert not [o for o in gc.get_objects() if type(o) is Text]


def test_the_cache_is_bounded(monkeypatch) -> None:
    monkeypatch.setattr(core, "_COMMENTS", {})
    monkeypatch.setattr(core, "_COMMENTS_MAX", 3)
    for i in range(10):
        core.comment_tokens(f"y = {i}  # bounded\n")
    assert len(core._COMMENTS) == 3
