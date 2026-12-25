"""A Russian sentence agrees with itself: «один из ...» has the gender of its noun, and no words stand twice in a row.

Two faults that a template makes and no reader of the template sees:

* **gender.** «ни одна из указанных симптомов»: the word before «из» was written for another noun. The first noun in the genitive
  plural after «из» gives the gender; ``pymorphy3`` finds it. Nouns of common gender and unknown words are left alone.
* **doubled words.** «каждый из которых каждый из которых»: a template and the text put into it both hold the words. One to four
  words that stand twice with only spaces between are reported, after every plural and select branch was expanded.

The texts are given by the project: :func:`arb_texts` reads a catalogue, and any mapping of a name to a text does. Without
``pymorphy3`` the gate fails and says that it could not run.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from itertools import product
from pathlib import Path
from typing import Any, Optional, Union

from ._core import read_source

__all__ = ["RussianMorphologyMissingError", "arb_texts", "assert_russian_agrees", "find_doubled_words", "find_gender_faults"]

_GENDER = {
    "один": "masc",
    "каждый": "masc",
    "любой": "masc",
    "одна": "femn",
    "каждая": "femn",
    "любая": "femn",
    "одно": "neut",
    "каждое": "neut",
    "любое": "neut",
}
_PHRASE = re.compile(rf"(?<!\w)({'|'.join(_GENDER)})\s+из((?:\s+[а-яё-]+){{1,5}})", re.IGNORECASE)
_DOUBLED = re.compile(r"(?<![\w-])((?:[\w-]+[ \u00a0]+){0,3}[\w-]+)[ \u00a0]+\1(?![\w-])", re.IGNORECASE)
_ICU = re.compile(r"\{\s*\w+\s*,\s*(?:plural|select|selectordinal)\s*,")
_BRANCH = re.compile(r"\s*(?:offset:\d+\s*)?(?:=\d+|\w+)\s*\{")
_CHOICE = re.compile(r"\{\w+:([^{}]*/[^{}]*)\}")
#: Repetitions the language has on purpose.
_MEANT = frozenset({"чуть", "еле", "едва", "очень", "много", "давно", "только", "вот"})


class RussianMorphologyMissingError(RuntimeError):
    """``pymorphy3`` is not installed, so the gender of a noun cannot be told."""


def _close(text: str, start: int) -> int:
    depth = 1
    while start < len(text) and depth:
        depth += {"{": 1, "}": -1}.get(text[start], 0)
        start += 1
    return start


def _parts(text: str) -> Iterator[list[str]]:
    """*text* as a row of alternatives: plain text has one, a plural, a select and ``{n:a/b/c}`` have several."""
    at = 0
    while True:
        icu, choice = _ICU.search(text, at), _CHOICE.search(text, at)
        first = min((m for m in (icu, choice) if m), key=lambda m: m.start(), default=None)
        if first is None:
            yield [text[at:]]
            return
        yield [text[at : first.start()]]
        if first is choice:
            yield first.group(1).split("/")
            at = first.end()
            continue
        branches, inner = [], first.end()
        while (branch := _BRANCH.match(text, inner)) is not None:
            inner = _close(text, branch.end())
            branches.extend(_expanded(text[branch.end() : inner - 1]))
        yield branches or [""]
        at = _close(text, inner)


def _expanded(text: str, limit: int = 256) -> list[str]:
    """Every whole sentence *text* can become; the first *limit* of them for a text with very many branches."""
    out = []
    for combination in product(*_parts(text)):
        out.append("".join(combination))
        if len(out) == limit:
            break
    return out


def find_doubled_words(texts: Mapping[str, str]) -> list[str]:
    """``name: what stands twice`` for every text of *texts*."""
    problems = []
    for name, text in sorted(texts.items()):
        for sentence in _expanded(text):
            found = next((m for m in _DOUBLED.finditer(sentence) if len(re.sub(r"\W", "", m.group(1))) > 3 and m.group(1).lower() not in _MEANT), None)
            if found:
                problems.append(f"{name}: «{found.group(1)}» stands twice in a row")
                break
    return problems


def _analyzer() -> Any:
    try:
        import pymorphy3
    except ImportError as exc:
        raise RussianMorphologyMissingError("russian_agreement could not run: pip install pymorphy3") from exc
    return pymorphy3.MorphAnalyzer()


def _noun_gender(words: list[str], morph: Any) -> Optional[tuple[str, str]]:
    for word in words:
        best = morph.parse(word)[0]
        if "NOUN" in best.tag and best.tag.case == "gent" and best.tag.number == "plur":
            common = any("ms-f" in parse.tag for parse in morph.parse(word))
            return None if common or best.tag.gender is None else (word, best.tag.gender)
        if best.tag.POS in ("VERB", "PREP", "CONJ"):
            return None
    return None


def find_gender_faults(texts: Mapping[str, str]) -> list[str]:
    """``name: phrase`` for every «один из ...» of *texts* whose first word has another gender than the noun."""
    problems, morph = [], None
    for name, text in sorted(texts.items()):
        for sentence in _expanded(text):
            for m in _PHRASE.finditer(sentence):
                morph = morph or _analyzer()
                noun = _noun_gender(m.group(2).split(), morph)
                if noun is not None and noun[1] != _GENDER[m.group(1).lower()]:
                    problems.append(f"{name}: «{' '.join(m.group(0).split())}»: {noun[0]} is {noun[1]}")
    return list(dict.fromkeys(problems))


def arb_texts(path: Union[str, Path]) -> dict[str, str]:
    """The messages of one ``.arb`` catalogue by key."""
    return {k: v for k, v in json.loads(read_source(Path(path))).items() if not k.startswith("@") and isinstance(v, str)}


def assert_russian_agrees(texts: Mapping[str, str], *, accepted: Optional[Mapping[str, str]] = None, min_texts: int = 1) -> None:
    """Fail on a fault of *texts*, and on fewer than *min_texts* of them. *accepted* maps the name of a text to the reason it stays."""
    if len(texts) < min_texts:
        raise AssertionError(f"russian_agreement: {len(texts)} text(s), expected at least {min_texts}")
    _analyzer()
    kept = accepted or {}
    problems = [p for p in find_gender_faults(texts) + find_doubled_words(texts) if not kept.get(p.split(": ", 1)[0], "").strip()]
    if problems:
        raise AssertionError(f"{len(problems)} Russian text(s) that do not agree:\n  " + "\n  ".join(problems))
