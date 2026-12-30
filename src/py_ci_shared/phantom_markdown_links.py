"""Shared check: every markdown-link target in a repo's .md files resolves
to a real file.

Generalizes a 2026-07-22 audit finding (llm_bench): README.md linked to
``docs/architecture.md`` before that file existed -- a dead link a reader
hits immediately, and nothing caught it going stale either way (the doc
existing then later being renamed/removed is the same failure shape).

Deliberately scoped to markdown-LINK syntax (``[text](path)``) only, not
bare filename mentions in prose (e.g. "see round_runner.py") -- bare
mentions are extremely common as plain module-naming in comments/
docstrings/READMEs and produce a very high false-positive rate (test
fixture literals, illustrative examples) without a much more
sophisticated context model. An explicit markdown link is a low-noise,
unambiguous claim that its target resolves.

Usage (in a consuming repo's test suite)::

    from pathlib import Path
    from py_ci_shared.phantom_markdown_links import assert_no_phantom_markdown_links

    def test_no_phantom_markdown_links():
        assert_no_phantom_markdown_links(md_files=Path(__file__).resolve().parents[2].glob("*.md"),
                                          repo_root=Path(__file__).resolve().parents[2])

Deliberately dependency-light: ``pytest`` is imported lazily, matching
this package's other modules.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Union
from urllib.parse import unquote

from ._core import SourceError, exists_exact_case, read_source, relative_posix
from ._core.folders import Listing
from ._core.source import text_lines
from ._core.visit_cache import facts_of_files

__all__ = ["assert_no_phantom_markdown_links", "find_phantom_markdown_links", "tracked_markdown_files"]

# An inline link or image: [text](target) / ![alt](target), the target optionally in <...> and optionally followed
# by a "title". Text may hold one level of nested brackets (a badge image inside a link).
_MD_LINK_RE = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*(<[^>\n]*>|[^\s()]+(?:\([^\s()]*\)[^\s()]*)*)(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)")
# A reference definition: [id]: target "title"
_MD_REF_DEF_RE = re.compile(r"^ {0,3}\[(?!\^)[^\]]+\]:\s*(<[^>\n]*>|\S+)")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_CODE_SPAN_RE = re.compile(r"(`+)(?:(?!\1).)+?\1")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def _is_external(target: str) -> bool:
    return bool(_SCHEME_RE.match(target)) or target.startswith("//")


_HTML_ATTR_RE = re.compile(r"""<(?:img|a|source|video|audio|link|script|iframe)\b[^>]*?\b(?:src|href)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)


def _paragraph_targets(start: int, lines: "list[str]") -> "list[tuple[int, str]]":
    """Targets of one paragraph (consecutive prose lines): the link text may wrap over lines, so the regex runs over the joined text and each hit
    is placed on the line its target starts on. HTML ``<img src>`` / ``<a href>`` attributes are read per line."""
    text = "\n".join(lines)
    out: list[tuple[int, str]] = [(start + text.count("\n", 0, m.start(1)), m.group(1)) for m in _MD_LINK_RE.finditer(text)]
    for offset, line in enumerate(lines):
        out.extend((start + offset, m.group(1) if m.group(1) is not None else m.group(2)) for m in _HTML_ATTR_RE.finditer(line))
        ref = _MD_REF_DEF_RE.match(line)
        if ref:
            out.append((start + offset, ref.group(1)))
    return out


def _link_targets(source: str) -> "list[tuple[int, str]]":
    """``(line, target)`` for every inline link, image, HTML ``src``/``href`` and reference definition outside fenced code and code spans."""
    out: list[tuple[int, str]] = []
    fence: "str | None" = None
    para: list[str] = []
    para_start = 1

    def flush() -> None:
        if para:
            out.extend(_paragraph_targets(para_start, para))
            para.clear()

    for lineno, line in enumerate(text_lines(source), start=1):
        opener = _FENCE_RE.match(line)
        if fence is not None:
            if opener and opener.group(1)[0] == fence[0] and len(opener.group(1)) >= len(fence) and not line.strip()[len(opener.group(1)) :].strip():
                fence = None
            continue
        if opener:
            flush()
            fence = opener.group(1)
            continue
        if not line.strip():
            flush()
            continue
        if not para:
            para_start = lineno
        para.append(_CODE_SPAN_RE.sub(lambda m: " " * len(m.group(0)), line))
    flush()
    return sorted(out)


def _local_path(target: str) -> "str | None":
    """The file part of a relative target (``<>`` removed, ``#fragment``/``?query`` dropped, ``%20`` decoded), or
    ``None`` for an external link or a same-page anchor."""
    target = target.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1].strip()
    if not target or target.startswith("#") or _is_external(target):
        return None
    target = re.split(r"[#?]", target, maxsplit=1)[0]
    return unquote(target) if target else None


def tracked_markdown_files(repo_root: Path) -> list[Path]:
    """Every ``.md`` file git tracks under ``repo_root``: the repository's own prose, and nothing else.

    A ``rglob("*.md")`` also walks whatever sits in the checkout untracked, and a local virtualenv
    is full of third-party markdown whose relative links point at files its packaging never shipped:
    glossum's check failed on ``.venv/Lib/site-packages/nltk-*.dist-info/licenses/README.md`` the
    first time a ``.venv`` appeared beside it. An untracked file is not something a reader of the
    repository can follow a link from, so it is not the check's subject.
    """
    from .repo_hygiene import tracked_files

    return [repo_root / rel for rel in tracked_files(repo_root) if rel.endswith(".md")]


def _local_links(path: Path) -> "Union[list[tuple[int, str, str]], str]":
    """``(line, target, path that it names)`` of every link of one document to a file of the repository, or where and why the document cannot be read."""
    try:
        source = read_source(path)
    except SourceError as exc:
        return f"{(exc.line if exc.line is not None else 1)}: {exc.kind}: {exc.message}"
    return [(lineno, raw, local) for lineno, raw in _link_targets(source) if (local := _local_path(raw)) is not None]


def find_phantom_markdown_links(md_files: Iterable[Path], repo_root: Path) -> list[str]:
    """Return ``"<rel_path>:<line>: dead markdown-link target '<target>'"`` for every link target that does not
    resolve the way a markdown renderer resolves it: relative to the referencing file's own directory, or, for a
    target starting with ``/``, relative to ``repo_root``.

    Covered: inline links and images (any extension, directories too), ``<...>`` targets, titles, reference-style
    definitions; a ``#fragment`` or ``?query`` is dropped before the file is checked. Skipped: external links (any
    ``scheme:``), same-page anchors, and anything inside fenced code blocks or code spans. An unreadable file is
    reported, not skipped.
    """
    violations: list[str] = []
    files, there = list(md_files), Listing()
    for path, links in zip(files, facts_of_files(files, _local_links, repo_root)):
        rel = relative_posix(path, repo_root)
        if isinstance(links, str):
            violations.append(f"{rel}:{links}")
            continue
        for lineno, raw, local in links:
            base = repo_root if local.startswith("/") else path.parent
            resolved = base / local.lstrip("/")
            if exists_exact_case(resolved, base, there=there):
                continue
            violations.append(f"{rel}:{lineno}: dead markdown-link target {raw.strip('<>')!r}")
    return violations


def assert_no_phantom_markdown_links(md_files: Iterable[Path], repo_root: Path, *, min_files: int = 1) -> None:
    """Fail if any markdown-link target in ``md_files`` doesn't resolve, or if fewer than ``min_files`` files could
    be read (a scan that lost its subject).
    Call this directly as the body of a ``test_*`` function -- no
    baseline/refresh mechanism, since a dead link is unconditionally
    wrong (there's no legitimate "grandfathered" dead link)."""
    import pytest

    md_files = list(md_files)
    violations = find_phantom_markdown_links(md_files, repo_root)
    unreadable = {v.split(":", 1)[0] for v in violations if ": unreadable: " in v}
    read = len(set(md_files)) - len(unreadable)
    if read < min_files:
        violations.append(f"only {read} markdown file(s) read; expected at least {min_files}. The scan lost its subject.")
    if violations:
        msg = "\n  ".join(violations)
        pytest.fail(f"Dead markdown-link target(s):\n  {msg}")
