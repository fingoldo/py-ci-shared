"""A rendered document holds nothing that only a program or a reader of another language understands.

Give it a document as the real route renders it, HTML or Markdown, in each language. Reported in what can be read:

* an identifier of an ontology (``HP:0002027``), a word of the code (``lower_dose``, ``RATE_LIMIT``), and ``None``, ``null``,
  ``True``, ``[]`` or ``{}`` alone in a cell or a line;
* ``lang`` of the page in one script and most of its letters in another;
* in a language with an alphabet of its own, a cell or line without a letter of it that has a small Latin word of three letters
  or more. *foreign* holds the texts that belong there, a heading in Latin or the title of a source;
* in a printed document, words that only a screen has, given as *screen_words* ("click", "tab").

What stands in ``<script>``, ``<style>``, ``<code>``, ``<cite>`` and ``<q>`` or in an element with its own ``lang`` is left alone.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from html.parser import HTMLParser
from typing import NamedTuple, Optional

__all__ = ["RenderedText", "assert_rendered_text_is_readable", "unreadable_texts"]

_SCRIPTS = {
    "Cyrillic": (re.compile("[\u0400-\u04ff]"), frozenset("ru uk be bg sr mk kk ky mn tg".split())),
    "Greek": (re.compile("[\u0370-\u03ff]"), frozenset(["el"])),
    "Hebrew": (re.compile("[\u0590-\u05ff]"), frozenset(["he", "yi"])),
    "Arabic": (re.compile("[\u0600-\u06ff]"), frozenset("ar fa ur ps".split())),
    "Latin": (re.compile("[A-Za-z\u00c0-\u024f]"), frozenset()),
}
_NOT_FOR_PEOPLE = (
    (re.compile(r"\b[A-Z][A-Za-z]+:\d{3,}\b"), "an identifier"),
    (re.compile(r"\b(?:[a-z][a-z0-9]*(?:_[a-z0-9]+)+|[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)\b"), "a word of the code"),
    (re.compile(r"\A\s*(?:None|null|undefined|NaN|True|False|\[\]|\{\})\s*\Z"), "a value and not a text"),
)
_ADDRESS = re.compile(r"\S*(?:://|@|www\.)\S*")
_SMALL_LATIN = re.compile(r"(?<![\w.-])[a-z]{3,}(?![\w-])")
_LEFT_ALONE = frozenset("script style code pre cite q template svg".split())
_VOID = frozenset("area base br col embed hr img input link meta source track wbr".split())
_CELLS = frozenset("address article caption dd div dt figcaption footer h1 h2 h3 h4 h5 h6 header label legend li main p section summary td th title".split())
_MARKDOWN = re.compile(r"`[^`]*`|!?\[([^\]]*)\]\([^)]*\)|^\s*(?:#+|[-*+>]|\d+\.)\s+|[*~]{1,3}|\|?\s*:?-{3,}:?\s*\|?", re.MULTILINE)


class RenderedText(NamedTuple):
    """One text of a document and what is wrong with it."""

    text: str
    problem: str


class _Cells(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.language = ""
        self.cells: list[str] = [""]
        self._skipped: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        own = dict(attrs).get("lang")
        if tag == "html":
            self.language = own or ""
        elif tag not in _VOID and (self._skipped or tag in _LEFT_ALONE or own):
            self._skipped.append(tag)
        if tag in _CELLS or tag == "br":
            self.cells.append("")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._skipped:
            while self._skipped.pop() != tag:
                continue
        if tag in _CELLS:
            self.cells.append("")

    def handle_data(self, data: str) -> None:
        if not self._skipped:
            self.cells[-1] += data


def _cells(document: str) -> tuple[str, list[str]]:
    if re.search(r"<\w+[^>]*>", document) and "</" in document:
        parser = _Cells()
        parser.feed(document)
        parser.close()
        language, cells = parser.language, parser.cells
    else:
        plain = "\n".join(_MARKDOWN.sub(lambda m: m.group(1) or "", line) for line in document.splitlines())
        language, cells = "", [cell for line in plain.splitlines() for cell in line.split("|")]
    return language, [text for cell in cells if (text := " ".join(cell.split()))]


def _script_of(language: str) -> str:
    code = re.split(r"[-_]", language.lower())[0]
    return next((script for script, (_, languages) in _SCRIPTS.items() if code in languages), "Latin")


def unreadable_texts(document: str, language: str, *, foreign: Iterable[str] = (), screen_words: Iterable[str] = ()) -> list[RenderedText]:
    """Every text of *document*, written for readers of *language*, that they cannot read."""
    declared, cells = _cells(document)
    return list(_problems(cells, declared, language, {" ".join(text.split()) for text in foreign}, list(screen_words)))


def _problems(cells: list[str], declared: str, language: str, foreign: set[str], screen_words: list[str]) -> Iterator[RenderedText]:
    script = _script_of(language)
    everything = _ADDRESS.sub(" ", " ".join(cell for cell in cells if cell not in foreign))
    letters = {name: len(pattern.findall(everything)) for name, (pattern, _) in _SCRIPTS.items()}
    if declared and _script_of(declared) != max(letters, key=lambda name: letters[name]) and sum(letters.values()):
        yield RenderedText(f'lang="{declared}"', f"most letters of the page are {max(letters, key=lambda name: letters[name])}")
    on_screen = re.compile(rf"\b(?:{'|'.join(map(re.escape, screen_words)) or '(?!)'})\b", re.IGNORECASE)
    for cell in dict.fromkeys(cells):
        words = _ADDRESS.sub(" ", cell)
        for pattern, what in _NOT_FOR_PEOPLE:
            if found := pattern.search(words):
                yield RenderedText(cell, f"{what}: {found.group(0).strip()}")
        if found := on_screen.search(words):
            yield RenderedText(cell, f"a word of the screen on paper: {found.group(0)}")
        if script != "Latin" and cell not in foreign and not _SCRIPTS[script][0].search(words) and (found := _SMALL_LATIN.search(words)):
            yield RenderedText(cell, f"not in {language!r}: {found.group(0)}")


def assert_rendered_text_is_readable(document: str, language: str, *, foreign: Iterable[str] = (), screen_words: Iterable[str] = ()) -> None:
    """Fail on each text of *document* that a reader of *language* cannot read, and on a document without a text."""
    if not _cells(document)[1]:
        raise AssertionError("the document has no text, so nothing was read")
    problems = unreadable_texts(document, language, foreign=foreign, screen_words=screen_words)
    if problems:
        raise AssertionError(f"{len(problems)} text(s) nobody can read:\n  " + "\n  ".join(f"{p.text[:120]!r}: {p.problem}" for p in problems[:80]))
