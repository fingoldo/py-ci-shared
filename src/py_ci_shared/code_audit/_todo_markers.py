"""The debt-marker scan of the ``todo_hygiene`` detector and of ``meta_test_utils``: TODO, FIXME, XXX and HACK comment lines, and whether one
carries an attribution (an assignee, a date or an at-mention).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from pathlib import Path

from .._core.corpus import DEFAULT_EXCLUDE, iter_files_pruned
from .._core.source import SourceReadError, read_bytes_cached, text_lines
from .._core.visit_cache import facts_of_files
from ._base import not_ignored

logger = logging.getLogger(__name__)

# Folders that hold no production code.
NOT_PRODUCTION = frozenset({"test", "tests", "__pycache__"})

MARKER_LINE_RE = re.compile(
    r"#\s*(?P<kw>TODO|FIXME|XXX|HACK)\b(?P<rest>.*)$",
    re.IGNORECASE,
)

#: The same for a whole file, most of which have none.
_ANY_MARKER = re.compile(r"#\s*(?:TODO|FIXME|XXX|HACK)\b", re.IGNORECASE)

# An attribution is one of:
#   * (assignee) — anything in parens immediately after the keyword
#   * 2026-04-28 — ISO date anywhere in the comment
#   * @assignee  — at-mention anywhere in the comment
ATTRIBUTION_RE = re.compile(r"(\([^)]+\)|\d{4}-\d{2}-\d{2}|@\w+)")


def _markers_in(py: Path) -> "list[tuple[int, str, str]] | str":
    """``(lineno, keyword, line)`` for each marker line of the file, or why it cannot be read."""
    try:
        text = read_bytes_cached(py).decode("utf-8")
    except (OSError, UnicodeDecodeError, SourceReadError) as exc:
        return f"{py}: {exc}"
    if not _ANY_MARKER.search(text):
        return []
    found = ((lineno, MARKER_LINE_RE.search(line), line) for lineno, line in enumerate(text_lines(text), start=1))
    return [(lineno, marker.group("kw").upper(), line.strip()) for lineno, marker, line in found if marker]


def scan_todo_markers(
    package_dir: Path,
    *,
    extra_excludes: Iterable[str] = (),
    exclude_dirs: Iterable[str] = DEFAULT_EXCLUDE,
) -> list[tuple[Path, int, str, str]]:
    """Every debt-marker comment line under *package_dir*, as ``(path, lineno, marker_kw_uppercase, full_line_stripped)``.

    Tests below *package_dir* are left out, and so is every folder or file whose name is in *extra_excludes* and every folder in *exclude_dirs*. Where
    *package_dir* itself lies does not matter: in a checkout below a folder called ``tests`` nothing was read."""
    excluded = NOT_PRODUCTION | frozenset(extra_excludes)
    files = not_ignored(package_dir, iter_files_pruned(package_dir, (".py",), excluded | frozenset(exclude_dirs)))
    files = [py for py in files if py.name not in excluded]
    of_files = facts_of_files(files, _markers_in, package_dir)
    unreadable = [found for found in of_files if isinstance(found, str)]
    if unreadable:
        logger.warning("%d file(s) could not be read and were not scanned: %s", len(unreadable), "; ".join(unreadable))
    return [(py, *marker) for py, found in zip(files, of_files) if not isinstance(found, str) for marker in found]
