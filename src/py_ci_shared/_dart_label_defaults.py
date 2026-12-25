"""English in the default of a parameter or in a constant, for ``dart_scanners.scan_hardcoded_ui_strings``."""

from __future__ import annotations

import re
from collections.abc import Iterator

__all__ = ["label_defaults"]

_NAMED = r"\b(\w*(?:[Ll]abel|[Mm]essage|[Tt]itle|[Tt]ext|[Hh]int|[Qq]uestion|[Hh]tml))"
_DEFAULT = re.compile(rf"""(?:\bthis\.|\bString\??\s+|\bconst\s+)(?<!\w){_NAMED}\s*=\s*(?P<quote>\'\'\'|\"\"\"|['"])(?P<text>.*?)(?P=quote)""", re.DOTALL)
_WORDS = re.compile(r"[A-Z][a-z]+(?:[ ,]+[A-Za-z]|\s*(?:\.\.\.|\u2026))")
_NOT_SHOWN = re.compile(r"(?:Error|Exception|[Ll]og)(?:Label|Message|Title|Text)$")


def label_defaults(source: str) -> Iterator[tuple[int, str, str]]:
    """Offset, name and text of every ``this.loadMoreLabel = 'Load more'``; *source* has no comments."""
    for m in _DEFAULT.finditer(source):
        if _WORDS.search(m.group("text")) and not _NOT_SHOWN.search(m.group(1)):
            yield m.start(), m.group(1), m.group("text")
