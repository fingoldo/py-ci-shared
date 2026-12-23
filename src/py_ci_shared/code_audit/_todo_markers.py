"""The debt-marker scan of the ``todo_hygiene`` detector and of ``meta_test_utils``: TODO, FIXME, XXX and HACK comment lines, and whether one
carries an attribution (an assignee, a date or an at-mention).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from pathlib import Path

from .._core.corpus import DEFAULT_EXCLUDE, iter_files_pruned
from .._core.source import text_lines
from ._base import not_ignored

logger = logging.getLogger(__name__)

# Folders that hold no production code.
NOT_PRODUCTION = frozenset({"test", "tests", "__pycache__"})

MARKER_LINE_RE = re.compile(
    r"#\s*(?P<kw>TODO|FIXME|XXX|HACK)\b(?P<rest>.*)$",
    re.IGNORECASE,
)

# An attribution is one of:
#   * (assignee) — anything in parens immediately after the keyword
#   * 2026-04-28 — ISO date anywhere in the comment
#   * @assignee  — at-mention anywhere in the comment
ATTRIBUTION_RE = re.compile(r"(\([^)]+\)|\d{4}-\d{2}-\d{2}|@\w+)")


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
    out: list[tuple[Path, int, str, str]] = []
    unreadable: list[str] = []
    for py in not_ignored(package_dir, iter_files_pruned(package_dir, (".py",), excluded | frozenset(exclude_dirs))):
        if py.name in excluded:
            continue
        try:
            text = py.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            unreadable.append(f"{py}: {exc}")
            continue
        for lineno, line in enumerate(text_lines(text), start=1):
            m = MARKER_LINE_RE.search(line)
            if not m:
                continue
            out.append((py, lineno, m.group("kw").upper(), line.strip()))
    if unreadable:
        logger.warning("%d file(s) could not be read and were not scanned: %s", len(unreadable), "; ".join(unreadable))
    return out
