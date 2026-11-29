"""Shared check: a flag or identifier a document names in backticks must exist somewhere in the code.

A README that tells the reader to pass ``--grammar`` when the script only declares ``--no-grammar``, or names a
``feature_grammar_annotations`` setting that nothing defines, reads as authoritative and is wrong. glossum's
2026-09-01 audit (12-H2, 12-L1, 12-L7, 12-L8, 12-M3, 12-L6) found exactly these, each a backticked token in a
document with no occurrence anywhere in the source.

Two token shapes, both backticked, so prose in code font does not qualify:

* a long flag, ``--word`` with at least three characters after the dashes;
* a snake_case identifier with at least two underscores.

A token is reported when it occurs in none of the corpus files (source, config, tests) as a substring. Substring,
not word boundary, on purpose: a near miss is reported only when the cited string is genuinely absent.

Fenced code blocks are read (that is where command examples live); HTML comments are stripped (audit annotations
live there). Three things are not reported:

* documents the caller excludes: a changelog names symbols that have since been renamed, and a design document
  names fields that do not exist yet;
* a flag the document itself shows belonging to another tool: when a fenced line in the same document starts with
  an external command (pip, uv, git, ...) and carries the flag, the flag is that tool's for the whole document;
* anything under a caller-supplied ignore list.

Usage::

    from py_ci_shared.doc_identifier_parity import assert_doc_identifiers_exist

    def test_docs_name_real_flags_and_identifiers():
        assert_doc_identifiers_exist(REPO, exclude_docs={"CHANGELOG.md"})
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from py_ci_shared.phantom_markdown_links import tracked_markdown_files

from ._core.paths import display_root
from ._core import DEFAULT_EXCLUDE, SourceReadError, iter_files, read_source, relative_posix

__all__ = [
    "DEFAULT_CORPUS_SUFFIXES",
    "DEFAULT_EXTERNAL_COMMANDS",
    "assert_doc_identifiers_exist",
    "default_corpus_files",
    "find_absent_doc_identifiers",
]

_FLAG = re.compile(r"`(--[a-z][a-z0-9-]{2,})`")
_IDENT = re.compile(r"`([a-z][a-z0-9]*(?:_[a-z0-9]+){2,})`")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_FENCE = re.compile(r"^\s*(```|~~~)")
DEFAULT_CORPUS_SUFFIXES: tuple[str, ...] = (".py", ".pyi", ".toml", ".cfg", ".ini", ".yaml", ".yml", ".sql", ".txt", ".json", ".sh", ".ps1")
DEFAULT_EXTERNAL_COMMANDS: frozenset[str] = frozenset(
    {"pip", "pip3", "uv", "uvx", "pipx", "git", "gh", "npm", "npx", "yarn", "docker", "conda", "brew", "apt", "apt-get", "curl", "wget"}
)
_PYTHONS = frozenset({"python", "python3", "py"})
#: ``<runner> [options] <program> ...``: the runner's own flags are external, the program decides the rest.
_RUNNERS: dict[tuple[str, ...], bool] = {
    ("uv", "run"): False,
    ("poetry", "run"): False,
    ("pdm", "run"): False,
    ("hatch", "run"): False,
    ("uvx",): True,
    ("npx",): True,
    ("pipx", "run"): True,
}
#: Runner options that take a separate value (``uv run --with rich python x.py``).
_RUNNER_VALUE_OPTIONS = frozenset(
    {"--with", "--python", "-p", "--extra", "--group", "--directory", "--project", "--package", "--from", "--env-file", "--index", "--spec"}
)


def _without_html_comments(text: str) -> str:
    """*text* with every HTML comment blanked, newlines kept so line numbers still match the file."""
    return _HTML_COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def _program(words: list[str]) -> tuple[str, bool, int]:
    """``(program, runs_a_tool, index of the program word)`` for a command line, looking through runners.

    ``uv run python tool.py --x`` runs the project's own ``tool.py``, so ``--x`` is ours; ``uvx ruff --fix`` and
    ``npx prettier --write`` run a separately installed tool, whose flags are not. ``python -m pip`` is pip.
    """
    i = 0
    tool = False
    for runner, runs_tool in _RUNNERS.items():
        if tuple(words[: len(runner)]) == runner:
            i = len(runner)
            tool = runs_tool
            while i < len(words) and words[i].startswith("-"):
                i += 2 if words[i] in _RUNNER_VALUE_OPTIONS else 1
            break
    if i >= len(words):
        return (words[0] if words else ""), False, 0
    program = words[i]
    if program in _PYTHONS and i + 2 < len(words) and words[i + 1] == "-m":
        return words[i + 2], False, i + 2
    return program, tool, i


def _external_flags(lines: list[str], external: frozenset[str]) -> set[str]:
    """Flags this document shows on a fenced line that runs an external command (``pip install --x``)."""
    flags: set[str] = set()
    fenced = False
    for line in lines:
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            continue
        words = line.strip().lstrip("$> ").split()
        program, runs_tool, at = _program(words)
        if at > 0 and not (runs_tool or program in external):
            flags.update(re.findall(r"(?<![\w-])(--[a-z][a-z0-9-]{2,})", " ".join(words[:at])))  # the runner's own flags
        elif runs_tool or program in external:
            flags.update(re.findall(r"(?<![\w-])(--[a-z][a-z0-9-]{2,})", line))
    return flags


def default_corpus_files(repo_root: Path) -> list[Path]:
    """Every source or config file git would commit under *repo_root*: tracked, plus untracked-but-not-ignored.

    An ``rglob`` read every gitignored file too, and glossum keeps an 861 MB Wiktextract dump under a
    gitignored ``data/``: joining it into the corpus raised MemoryError on every run. Ignored data is not
    where a document's identifiers are defined. Untracked files still count, so a new module is found
    before it is added. The listing is ``git ls-files -z`` (non-ASCII names are not quoted away) through
    ``_core.iter_files``, which falls back to a pruned walk when git is unavailable.
    """
    return iter_files(repo_root, tuple(f"*{suffix}" for suffix in DEFAULT_CORPUS_SUFFIXES), exclude=DEFAULT_EXCLUDE)


def find_absent_doc_identifiers(
    repo_root: Path,
    *,
    doc_files: Iterable[Path] | None = None,
    corpus_files: Iterable[Path] | None = None,
    exclude_docs: Iterable[str] = (),
    ignore: Iterable[str] = (),
    external_commands: frozenset[str] = DEFAULT_EXTERNAL_COMMANDS,
) -> list[str]:
    """``doc:line: `token` ...`` for each backticked flag or identifier that occurs in no corpus file.

    *doc_files* defaults to the tracked Markdown; *corpus_files* to :func:`default_corpus_files`.
    *exclude_docs* are repo-relative POSIX paths or folder prefixes ending in ``/``.
    """
    return _absent(repo_root, doc_files=doc_files, corpus_files=corpus_files, exclude_docs=exclude_docs, ignore=ignore, external_commands=external_commands)[0]


_CORPUS_WORD = re.compile(r"[\w-]+")


# Every ASCII character that is not part of a word becomes a space; the bytes of a non-ASCII character are left alone.
_ASCII_WORD_TABLE = bytes(0x20 if b < 0x80 and not (chr(b).isalnum() or chr(b) in "_-") else b for b in range(256))


def _words(corpus: str) -> frozenset[str]:
    """Every ``[\\w-]+`` run of *corpus*. Each is a substring of it, so membership proves a token occurs there.

    The corpus is split as UTF-8 bytes at its ASCII separators (a C-speed translate and split), and only the distinct pieces that
    hold a non-ASCII character go through the regular expression: the same words as ``_CORPUS_WORD.findall(corpus)``, in half the time."""
    out: set[str] = set()
    for piece in set(corpus.encode("utf-8", "surrogatepass").translate(_ASCII_WORD_TABLE).split()):
        text = piece.decode("utf-8", "surrogatepass")
        if text.isascii():
            out.add(text)
        else:
            out.update(_CORPUS_WORD.findall(text))
    return frozenset(out)


_PARALLEL_MIN_TOKENS = 64

_WORKER_CORPUS: bytes | None = None


def _init_corpus_worker(shm_name: str, size: int) -> None:
    """Give a worker its own copy of the corpus bytes, read once from the shared-memory block the parent filled."""
    global _WORKER_CORPUS
    from multiprocessing import shared_memory

    shm = shared_memory.SharedMemory(name=shm_name)
    try:
        if shm.buf is None:
            raise RuntimeError("shared corpus block has no buffer")
        _WORKER_CORPUS = bytes(shm.buf[:size])
    finally:
        shm.close()


def _check_chunk(tokens: list[str]) -> list[tuple[str, bool]]:
    """Substring membership of each token in the corpus, searched as the UTF-8 bytes the serial test sees."""
    corpus = _WORKER_CORPUS
    if corpus is None:
        raise RuntimeError("corpus worker was not initialised")
    return [(token, token.encode("utf-8") in corpus) for token in tokens]


def _membership(tokens: list[str], corpus: str, words: frozenset[str]) -> dict[str, bool]:
    """``token in corpus`` for every distinct token. Small batches are searched in-process; large ones run in a process
    pool over one shared copy of the corpus, so the answers are the same and the wall time is divided by the cores."""
    import os

    memo: dict[str, bool] = {}
    pending: list[str] = []
    for token in dict.fromkeys(tokens):
        if token in words:
            memo[token] = True
        else:
            pending.append(token)
    # A token made only of word characters that occurs in the corpus lies inside one maximal run of them, i.e. inside one word, so
    # it is searched in the few megabytes of distinct words instead of the whole corpus (hundreds of megabytes for a large suite).
    word_only = [token for token in pending if _CORPUS_WORD.fullmatch(token)]
    if word_only:
        vocabulary = "\n".join(words)
        for token in word_only:
            memo[token] = token in vocabulary
        pending = [token for token in pending if token not in memo]
    if len(pending) < _PARALLEL_MIN_TOKENS:
        for token in pending:
            memo[token] = token in corpus
        return memo
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import shared_memory

    data = corpus.encode("utf-8")
    workers = max(1, min(os.cpu_count() or 1, len(pending)))
    per_chunk = max(1, len(pending) // (workers * 4) + 1)
    chunks = [pending[i : i + per_chunk] for i in range(0, len(pending), per_chunk)]
    shm = shared_memory.SharedMemory(create=True, size=len(data))
    try:
        if shm.buf is None:
            raise RuntimeError("shared corpus block has no buffer")
        shm.buf[: len(data)] = data
        with ProcessPoolExecutor(max_workers=workers, initializer=_init_corpus_worker, initargs=(shm.name, len(data))) as pool:
            for result in pool.map(_check_chunk, chunks):
                memo.update(result)
    finally:
        shm.close()
        shm.unlink()
    return memo


def _collect_entries(
    docs: list[Path],
    root: Path,
    skipped: set[str],
    ignored: set[str],
    external_commands: frozenset[str],
    allow_unparsed: bool,
) -> tuple[list, int]:
    """Pass 1: every checkable token in document order, unreadable documents reported in place, and the documents checked."""
    entries: list = []
    checked = 0
    for doc in docs:
        rel = relative_posix(doc.resolve(), root)
        if rel in skipped or any(rel.startswith(s) for s in skipped if s.endswith("/")):
            continue
        checked += 1
        try:
            text = read_source(doc)
        except SourceReadError as exc:
            if not allow_unparsed:
                entries.append(f"{rel}:{(exc.line if exc.line is not None else 1)}: unreadable, so its names were not checked: {exc.message}")
            continue
        lines = _without_html_comments(text).split("\n")
        foreign = _external_flags(lines, external_commands)
        for lineno, line in enumerate(lines, start=1):
            entries.extend((rel, lineno, token) for token in _FLAG.findall(line) + _IDENT.findall(line) if token not in ignored and token not in foreign)
    return entries, checked


def _report(entries: list, present: dict[str, bool]) -> list[str]:
    """Problems in document order: unreadable documents as they were found, then each token absent from the corpus."""
    problems: list[str] = []
    for entry in entries:
        if isinstance(entry, str):
            problems.append(entry)
        elif not present[entry[2]]:
            problems.append(f"{entry[0]}:{entry[1]}: `{entry[2]}` occurs nowhere in the source, config or tests")
    return problems


def _absent(
    repo_root: Path,
    *,
    doc_files: Iterable[Path] | None,
    corpus_files: Iterable[Path] | None,
    exclude_docs: Iterable[str],
    ignore: Iterable[str],
    external_commands: frozenset[str],
    allow_unparsed: bool = False,
) -> tuple[list[str], int]:
    """``(problems, documents checked)``. An unreadable document is a problem unless *allow_unparsed*, which skips it."""
    root = repo_root.resolve()
    docs = list(doc_files) if doc_files is not None else tracked_markdown_files(root)
    if corpus_files is None:
        corpus_files = default_corpus_files(root)
    # A directory named like a source file (vendored trees can hold `*.py` directories) is not corpus text (audit 41-T3).
    corpus = "\n".join(p.read_text(encoding="utf-8-sig", errors="replace") for p in corpus_files if p.is_file())
    words = _words(corpus)
    entries, checked = _collect_entries(docs, root, set(exclude_docs), set(ignore), external_commands, allow_unparsed)
    present = _membership([entry[2] for entry in entries if isinstance(entry, tuple)], corpus, words)
    return _report(entries, present), checked


def assert_doc_identifiers_exist(
    repo_root: Path,
    *,
    doc_files: Iterable[Path] | None = None,
    corpus_files: Iterable[Path] | None = None,
    exclude_docs: Iterable[str] = (),
    ignore: Iterable[str] = (),
    external_commands: frozenset[str] = DEFAULT_EXTERNAL_COMMANDS,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on any backticked flag or identifier a document names that the code does not contain, on fewer than
    *min_files* documents checked (after *exclude_docs*): no document examined is not a clean result, and on an
    unreadable document unless *allow_unparsed*."""
    import pytest

    problems, checked = _absent(
        repo_root,
        doc_files=doc_files,
        corpus_files=corpus_files,
        exclude_docs=exclude_docs,
        ignore=ignore,
        external_commands=external_commands,
        allow_unparsed=allow_unparsed,
    )
    if checked < min_files:
        problems.insert(0, f"only {checked} document(s) checked under {display_root(repo_root)}; expected at least {min_files} -- this would check nothing")
    if problems:
        pytest.fail(f"{len(problems)} name(s) in the docs that the code does not contain:\n  " + "\n  ".join(problems))
