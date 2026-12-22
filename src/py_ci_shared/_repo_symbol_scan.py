"""The names a repository's Python source defines, for ``meta_test_utils._repo_symbols``, with an on-disk memo per file.

``_repo_symbols`` costs a parse of every ``.py`` file of the repository plus three per-type node-index passes, and every pytest-xdist worker that
asks pays it again (58 s per worker on a 3,763-file repository). The answer for one file depends on that file alone, so it is remembered per
``(path, mtime_ns, size)`` in a JSON file under the user cache directory and the next process reads it instead of parsing.

An entry is written only for a file already older than ``_SETTLED_NS`` when it was read (the rule git applies to its index): a file rewritten
within the timestamp granularity keeps its old mtime and size and would otherwise be served stale. The memo carries ``SCAN_VERSION``; a change of
what is collected (or of the file layout) bumps it and every older entry is ignored. The memo is an optimisation: any read or write failure falls back to parsing.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Optional

from ._core.baseline import replace_file
from ._core.errors import SourceError
from ._core.node_index import _walk
from ._core.source import parse_source

logger = logging.getLogger(__name__)

#: Bump when the set of names collected per file changes, or the store layout does.
SCAN_VERSION = 1
_SETTLED_NS = 3_000_000_000
_STORE_FILE = "repo-symbols.json"
_ENV_DIR = "PY_CI_SHARED_SYMBOL_CACHE_DIR"

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def cache_dir() -> Path:
    """The per-user memo directory (``PY_CI_SHARED_SYMBOL_CACHE_DIR`` overrides it); not created here."""
    override = os.environ.get(_ENV_DIR)
    return Path(override) if override else Path.home() / ".cache" / "py-ci-shared"


def tree_names(tree: ast.AST) -> "set[str]":
    """Function and class names, names bound by a ``Store`` context, and string constants that are identifiers: one walk of *tree*."""
    names: "set[str]" = set()
    add = names.add
    for node in _walk(tree):
        if isinstance(node, _DEFS):
            add(node.name)
        elif isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Store):
                add(node.id)
        elif isinstance(node, ast.Constant):
            value = node.value
            if isinstance(value, str) and value.isidentifier():
                add(value)
    return names


def _load(directory: Path) -> "dict[str, list]":
    try:
        with open(directory / _STORE_FILE, "r", encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError):  # best-effort: a missing or damaged memo only costs the parse it was saving
        return {}
    if not isinstance(document, dict) or document.get("version") != SCAN_VERSION or not isinstance(document.get("files"), dict):
        return {}
    return {path: entry for path, entry in document["files"].items() if isinstance(entry, list) and len(entry) == 3}


def _save(directory: Path, entries: "dict[str, list]") -> None:
    """Merge *entries* into the memo on disk and replace it atomically (temp file in the same directory, fsync, replace); a failure only costs the next run its parse."""
    tmp: Optional[str] = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        merged = _load(directory)  # another worker may have written meanwhile: keep its entries
        merged.update(entries)
        fd, tmp = tempfile.mkstemp(prefix=f".{_STORE_FILE}.", suffix=".tmp", dir=str(directory))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"version": SCAN_VERSION, "files": merged}, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        replace_file(tmp, directory / _STORE_FILE)
        tmp = None
    except (OSError, ValueError) as exc:
        logger.warning("repo-symbols memo not written (%s); the next run parses again", exc)
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:  # swallow-ok: the temp file is already gone
                pass


def scan_symbols(py_files: "Iterable[Path]") -> "tuple[frozenset[str], list[str]]":
    """``(names, unreadable)`` over *py_files*: what ``_repo_symbols`` returns and the ``"path: reason"`` lines of the files that could not be read or parsed."""
    directory = cache_dir()
    stored = _load(directory)
    fresh: "dict[str, list]" = {}
    names: "set[str]" = set()
    unreadable: "list[str]" = []
    now = time.time_ns()
    for py in py_files:
        spath = os.fspath(py)
        try:
            st = os.stat(spath)
        except OSError:
            st = None
        if st is not None:
            hit = stored.get(spath)
            # The names are checked here and not in _load, which reads every repository's entries: a damaged one costs a parse, never a crash.
            if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size and isinstance(hit[2], list) and set(map(type, hit[2])) <= {str}:
                names.update(hit[2])
                continue
        try:
            found = tree_names(parse_source(py)[1])
        except (SourceError, SyntaxError, ValueError, OSError) as exc:
            unreadable.append(f"{py}: {exc}")
            continue
        names.update(found)
        if st is not None and now - st.st_mtime_ns > _SETTLED_NS:
            fresh[spath] = [st.st_mtime_ns, st.st_size, sorted(found)]
    if fresh:
        _save(directory, fresh)
    return frozenset(names), unreadable
