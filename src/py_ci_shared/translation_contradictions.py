"""A translation says the same as its original: a comparison points the same way, and a term of the project keeps its word.

Key parity and plurals do not notice «слабее» under "stronger". Two rules over the pairs of two catalogues:

* **direction.** A text whose comparative words all point up in one language and all point down in the other
  (:data:`DIRECTIONS`: weaker, stronger, lower, higher, worse, better, less and more reliable). A bare "more" or «более» is not
  counted, it belongs to the adjective behind it.
* **terms.** The project gives ``{"red flag": ("красн", "тревожн")}``: where the original has the term, the translation has one of
  the words. One direction only; the reverse needs its own list, because a language has more synonyms than a project thinks of.

A text that is right and does not fit has its key in *accepted* with the reason.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Optional, Union

from ._core import read_source

__all__ = ["DIRECTIONS", "assert_translations_agree", "find_contradicting_translations"]

#: ``language -> (words that point up, words that point down)``, as regular expressions.
DIRECTIONS: Mapping[str, tuple[str, str]] = {
    "en": (r"\b(?:stronger|higher|better|more reliable|more likely)\b", r"\b(?:weaker|lower|worse|less reliable|less likely)\b"),
    "ru": (r"(?<!\w)(?:сильнее|выше|лучше|над[её]жнее|вероятнее)(?!\w)", r"(?<!\w)(?:слабее|ниже|хуже|менее над[её]жн\w*|менее вероятн\w*)(?!\w)"),
}


def _messages(path: Path) -> dict[str, str]:
    return {k: v for k, v in json.loads(read_source(path)).items() if not k.startswith("@") and isinstance(v, str)}


def _direction(text: str, language: str) -> int:
    """1 when every comparison points up, -1 when every one points down, 0 for none or both."""
    up, down = (len(re.findall(p, text, re.IGNORECASE)) for p in DIRECTIONS.get(language, (r"(?!)", r"(?!)")))
    return 0 if bool(up) == bool(down) else 1 if up else -1


def find_contradicting_translations(
    original: tuple[str, Mapping[str, str]], translated: tuple[str, Mapping[str, str]], *, terms: Optional[Mapping[str, Sequence[str]]] = None
) -> list[str]:
    """``key: what differs`` over two ``(language, {key: text})``. *terms* maps a term of the original to the words one of which the other needs."""
    (language, texts), (other_language, other_texts) = original, translated
    problems = []
    for key in sorted(texts.keys() & other_texts.keys()):
        text, other = texts[key], other_texts[key]
        if _direction(text, language) * _direction(other, other_language) < 0:
            problems.append(f"{key}: the comparison points one way in {language} and the other in {other_language}: {text!r} / {other!r}")
        for term, words in (terms or {}).items():
            if re.search(rf"\b{term}", text, re.IGNORECASE) and not any(re.search(w, other, re.IGNORECASE) for w in words):
                problems.append(f"{key}: {language} has '{term}', {other_language} has none of {', '.join(words)}: {other!r}")
    return problems


def assert_translations_agree(
    catalogues: Mapping[str, Union[str, Path]],
    *,
    template_locale: str = "en",
    terms: Optional[Mapping[str, Mapping[str, Sequence[str]]]] = None,
    accepted: Optional[Mapping[str, str]] = None,
    min_pairs: int = 1,
) -> None:
    """Compare every ``.arb`` of *catalogues* with the one of *template_locale*. *terms* is given per language."""
    texts = {language: _messages(Path(path)) for language, path in catalogues.items()}
    template = texts.pop(template_locale)
    pairs = sum(len(template.keys() & other.keys()) for other in texts.values())
    if pairs < min_pairs:
        raise AssertionError(f"translation_contradictions: {pairs} pair(s) of texts, expected at least {min_pairs}")
    found: list[str] = []
    for language, other in texts.items():
        found += find_contradicting_translations((template_locale, template), (language, other), terms=(terms or {}).get(language))
    kept = accepted or {}
    problems = [p for p in found if not kept.get(p.split(":", 1)[0], "").strip()]
    stale = sorted(set(kept) - {p.split(":", 1)[0] for p in found})
    problems += [f"{key}: is accepted and has no fault any more" for key in stale]
    if problems:
        raise AssertionError(f"{len(problems)} translation(s) that say something else:\n  " + "\n  ".join(problems))
