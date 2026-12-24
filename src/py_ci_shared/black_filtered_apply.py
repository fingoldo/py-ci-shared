"""Apply Black's reformatting to a file, EXCEPT for opcodes matching excluded
classes: blank-line insertion (pure or amid other lines), arg/import-list
EXPLOSION (packed multi-item line -> one-item-per-line), and semicolon-joined
compound-statement splitting (``a = 1; b = 2`` -> one statement per line --
consuming projects keep this compact, see their pyproject.toml's E701/E702
ignore comments). Everything else Black wants to change (collapses, quote
style, blank-line removal, docstring reflow, redundant-paren removal,
whitespace reflow) is applied normally.

Shared across projects via the py-ci-shared package. See
https://github.com/fingoldo/py-ci-shared for the rationale behind the two
excluded classes (a human decision, not configurable via any stock Black
flag).

Usage:
    python -m py_ci_shared.black_filtered_apply --config pyproject.toml [--write] <file.py> [file2.py ...]
    python -m py_ci_shared.black_filtered_apply --config pyproject.toml --check <root_dir_or_file> [... ...]

--config is required (never rely on directory walk-up -- a file processed
from a scratch/CI checkout dir must not silently fall back to Black's
88-col default). ``--config=PATH`` works too. --check and --write are mutually exclusive.
Each file is piped to Black with ``--stdin-filename``, so Black's own force-exclude and
.pyi mode apply to it exactly as they would to a path argument.

Whatever is taken or left, the result is the same code: its syntax tree and its comments are
compared with the original before it is used. Where the changes of one statement cannot be
told apart line by line, that statement is taken from Black whole or left as it is.

Exit codes: 1 when --check found something or a file could not be handled (the reason is on
stderr, the other files are done), 2 when the command line cannot be run (an unknown option,
a missing --config, no file at all, a path that is not there, a --check folder without .py files).

Without --write and without --check: prints a unified diff of what WOULD
change for each listed FILE and exits 0.
With --write: rewrites each listed FILE. A file that somebody saved while Black ran is left
alone and named.
With --check <roots>: each root may be a DIRECTORY (recursively discovers *.py under it,
skipping .git/.venv/.pytest_cache/build/dist/__pycache__/legacy, plus any names in the
EXTRA_EXCLUDED_DIRS env var) or an individual .py FILE path (included as-is, no directory
walk) -- the latter is what a pre-commit hook passes (a list of changed files, not
directories). Excluded names are matched against path parts RELATIVE to the root, so a
checkout that itself lives under a directory named ``build`` is still scanned. A root that
does not exist, or a directory root holding no .py file, is an error rather than a clean run.
Reports which files still have non-excluded-class Black findings, and exits 1
if any do (0 if the tree/file-set is fully filtered-Black-clean).
"""

from __future__ import annotations

import ast
import concurrent.futures
import difflib
import io
import logging
import os
import pathlib
import re
import shlex
import subprocess
import sys
import tokenize
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from typing import NamedTuple, NoReturn, Optional

from py_ci_shared._core import CorpusError, iter_files
from py_ci_shared._core.assignments import target_parts
from py_ci_shared._core.command_line import usage_error, wrong_options
from py_ci_shared._core.rewrite import rewrite_file
from py_ci_shared._core.source import comment_tokens, parse_text, source_lines, text_lines

__all__ = [
    "DiscoveryError",
    "EXCLUDED_DIR_NAMES",
    "UnsafeMergeError",
    "discover_py_files",
    "files_black_would_change",
    "filtered_apply",
    "is_all_blank",
    "looks_like_import_or_call_list",
    "main",
    "norm",
    "process_one",
    "run_black_stdin",
]

_BOM = "\ufeff"
_BLACK_TIMEOUT_S = 600  # a hung black must not hang the hook; subprocess.TimeoutExpired then propagates as the error it is

logger = logging.getLogger(__name__)

EXCLUDED_DIR_NAMES = {".git", ".venv", ".pytest_cache", "build", "dist", "__pycache__", "legacy", "benchmarks", "_benchmarks", "profiling"}
# A consuming repo with its own dir-name to skip (rare) can add it without forking this file.
if os.environ.get("EXTRA_EXCLUDED_DIRS"):
    EXCLUDED_DIR_NAMES |= set(os.environ["EXTRA_EXCLUDED_DIRS"].split(","))


# Override how `black` is invoked via the BLACK_CMD env var (space-separated),
# e.g. BLACK_CMD="uvx black" for projects that run Black through uv's tool
# cache rather than a pip-installed environment. Defaults to `python -m black`.
def _split_command(value: str, *, windows: bool = os.name == "nt") -> list[str]:
    """*value* as an argument list. POSIX mode is wrong on Windows: a backslash escapes there, so C:\tools\black.exe would become C:toolsblack.exe."""
    parts = shlex.split(value, posix=not windows)
    if windows:
        # posix=False keeps the quotes that protect a path with spaces; the executable must not start with them.
        parts = [part[1:-1] if len(part) >= 2 and part[0] == part[-1] == '"' else part for part in parts]
    return parts


# -I ignores PYTHONUTF8: without -X utf8 the names that Black prints come in the code page of the machine.
_BLACK_CMD = _split_command(os.environ["BLACK_CMD"]) if os.environ.get("BLACK_CMD") else [sys.executable, "-I", "-X", "utf8", "-m", "black"]


class DiscoveryError(Exception):
    """A --check root is missing, or a directory root holds nothing to check."""


class UnsafeMergeError(RuntimeError):
    """The wanted part of Black's changes cannot be told from the rest without changing what the code does."""


def _relative_parts(p: pathlib.Path):
    """Parts of an explicit file path that the exclusion applies to: relative to the CWD when the path is under it."""
    if p.is_absolute():
        try:
            return p.resolve().relative_to(pathlib.Path.cwd().resolve()).parts
        except ValueError as exc:
            logger.debug("path is outside the working directory, kept as given: %s", type(exc).__name__)
            return p.parts[-1:]
    return p.parts


def discover_py_files(roots: Iterable[str | os.PathLike[str]]) -> list[str]:
    """Accepts a mix of directory roots (recursively walked) and individual .py file paths
    (included as-is) -- the latter is what pre-commit passes (a list of changed files, not
    directories), so --check must handle both, not just the directory-walk case the CLI was
    originally documented for.

    Raises :class:`DiscoveryError` for a root that does not exist and for a directory root
    with no .py file under it: both would otherwise print "All 0 files ... clean".
    """
    files = []
    for root in roots:
        p = pathlib.Path(root)
        if p.is_file():
            if p.suffix == ".py" and not any(part in EXCLUDED_DIR_NAMES for part in _relative_parts(p)):
                files.append(str(p))
            continue
        try:
            found = iter_files(p, ("*.py",), exclude=EXCLUDED_DIR_NAMES)
        except CorpusError as exc:
            raise DiscoveryError(str(exc)) from exc
        if not found:
            raise DiscoveryError(f"no .py files under {p} (after excluding {sorted(EXCLUDED_DIR_NAMES)}); nothing would be checked")
        files.extend(str(sub) for sub in found)
    return sorted(files)


def run_black_stdin(src: str, config_path: str, filename: Optional[str] = None, *, encoding: str = "utf-8") -> str:
    """Black's output for *src*. With *filename*, Black sees the path (``--stdin-filename``): its force-exclude
    and .pyi mode apply, and an excluded file comes back unchanged. *encoding* is the one that *src* itself names: Black reads the bytes by that name."""
    cmd = [*_BLACK_CMD, "-q", "--config", config_path]
    if filename:
        # Black drops a stdin path it cannot resolve outside the project root (files.resolves_outside_root_or_cannot_stat), and a relative
        # path to a file that does not exist is not resolved on Windows: pass the absolute path so the filename decides force-exclude and .pyi.
        cmd += ["--stdin-filename", os.path.abspath(str(filename))]
    proc = subprocess.run(
        [*cmd, "-"],
        input=src.encode(encoding),
        capture_output=True,
        timeout=_BLACK_TIMEOUT_S,
    )
    if proc.returncode not in (0,):
        raise RuntimeError(f"black failed: {proc.stderr.decode('utf-8', 'replace')}")
    out = proc.stdout.decode(encoding)
    if filename and ((not out and src) or out.replace("\r\n", "\n") == src.replace("\r\n", "\n")):
        # Force-excluded: Black echoes the source (through a text-mode stdout, so CRLF on Windows) or prints nothing.
        return src
    return out


def _swap_single_to_double_quotes(s: str) -> str:
    """Best-effort normalize simple 'x' string literals to "x" so quote-style
    changes (which Black applies independently of explosion/collapse) don't
    mask an explosion/collapse comparison. Skips triple-quoted strings and
    literals that already contain a double quote (Black wouldn't requote
    those either, so leaving them alone is correct)."""

    def repl(m):
        inner = m.group(1)
        if '"' in inner:
            return m.group(0)
        return '"' + inner + '"'

    return re.sub(r"'((?:[^'\\]|\\.)*)'", repl, s)


# Triple-quoted alternatives are listed FIRST so a leading `"""`/`'''` (optionally r-prefixed,
# as in a CUDA RawKernel source literal) is matched as one atomic multi-line span rather than the
# single-quote alternatives matching its first two quote characters as an empty string. Their
# content is intentionally allowed to cross newlines and contain arbitrary punctuation -- unlike
# the single-quote case below, a triple-quoted string's start/end delimiter is unambiguous, so
# there is no risk of scanning past it into unrelated code.
#
# The single- or double-quoted alternatives are restricted to NOT cross a newline (the
# [^"\\\n] / [^'\\\n] classes exclude \n explicitly -- character classes match it by default).
# Without that exclusion, an apostrophe in a comment (e.g. "# don't do this") has no closing
# quote on its own line, so the regex would keep scanning past the newline looking for one and
# could match all the way to an UNRELATED quote several lines down, "protecting" (and so
# preserving verbatim, unstripped) a huge, wrong span of comments/code as if it were one string
# literal's content -- confirmed against pyutilz's own source during this fix's own regression
# testing.
#
# A prior version of this regex had no triple-quoted alternative at all (the header comment
# claimed they were "handled separately", which was never actually implemented). Multi-line
# raw-string call arguments (e.g. ``cp.RawKernel(r"""...""", "name")``) then had their internal
# whitespace/commas stripped as if structural, which garbled the before/after comparison enough
# that a genuine call-arg-list explosion of that RawKernel(...) call went undetected and got
# silently APPLIED instead of rejected -- confirmed against mlframe's own
# _plugin_mi_classif_batch_cuda_resident during this fix's regression testing.
_STRING_LITERAL_RE = re.compile(r'r?"""(?:.|\n)*?"""' r"|r?'''(?:.|\n)*?'''" r'|"(?:[^"\\\n]|\\.)*"' r"|'(?:[^'\\\n]|\\.)*'")


def norm(s: str) -> str:
    """Normalize a line for explosion/collapse comparison: strip whitespace, commas, parens,
    and semicolons -- EXCEPT inside string literals, where a comma/paren/space is real content,
    not structural formatting. Without this exclusion, two blocks whose string CONTENTS differ
    (e.g. ``foo("a, b")`` vs ``foo("a", "b")``) but happen to normalize to the same bag of
    characters once literal commas are also stripped could be misclassified as an explosion/
    collapse of the SAME call and have a genuine Black fix silently rejected (or the reverse: a
    real explosion masked by string content padding out the character counts to match).
    ';' is stripped too (outside strings) so semicolon-joined compound statements (``a = 1; b =
    2``, explicitly kept as intentional compact style) normalize the same as Black's
    one-statement-per-line split, and get caught by the explosion detector below like any other
    packed line.
    """
    s = _swap_single_to_double_quotes(s)
    out = []
    pos = 0
    for m in _STRING_LITERAL_RE.finditer(s):
        out.append(re.sub(r"[\s,();]+", "", s[pos : m.start()]))
        out.append(m.group(0))  # string literal kept verbatim, including internal punctuation
        pos = m.end()
    out.append(re.sub(r"[\s,();]+", "", s[pos:]))
    return "".join(out)


def is_all_blank(lines: Sequence[str]) -> bool:
    """True when ``lines`` is non-empty and every line is empty or whitespace."""
    return all(line.strip() == "" for line in lines) and len(lines) > 0


def _parity_state(lines):
    state = []
    inside = False
    for line in lines:
        state.append(inside)
        n = line.count('"""') + line.count("'''")
        if n % 2:
            inside = not inside
    state.append(inside)
    return state


_FSTRING_START = getattr(tokenize, "FSTRING_START", None)
_FSTRING_END = getattr(tokenize, "FSTRING_END", None)


def _tokens(rows: Sequence[str]) -> "Iterator[tokenize.TokenInfo]":
    """The tokens of *rows*, one row of the tokenizer for each of them whatever ends it (the tokenizer itself does not know a lone CR)."""
    return tokenize.generate_tokens(iter([row.rstrip("\r\n") + "\n" if row.endswith("\r") else row for row in rows]).__next__)


def _triple_quote_state_before_each_line(lines):
    """For each line in ``lines`` (plus one entry for the end of the file), whether we are INSIDE a
    multi-line string at that line's start.

    Read from the tokenizer's STRING spans, so a delimiter that is itself string content
    (``Q = '<three double quotes>'``) does not flip the state: a file-wide delimiter-parity toggle read that line as
    opening a string, marked every later line as inside one, and so rejected every later fix while
    --check passed unformatted code. A file that does not tokenize falls back to the parity toggle.
    Global (file-wide) state is still what a hunk is judged by: a single hunk may hold the end of one
    string and the start of another.
    """
    state = [False] * (len(lines) + 1)
    try:
        tokens = list(_tokens(lines))
    except (tokenize.TokenError, SyntaxError, IndentationError) as exc:
        logger.debug("could not tokenize for triple-quote state, using parity fallback: %s", type(exc).__name__)
        return _parity_state(lines)
    spans = []
    fstring_starts = []
    for tok in tokens:
        if tok.type == tokenize.STRING and tok.start[0] < tok.end[0]:
            spans.append((tok.start[0], tok.end[0]))
        elif _FSTRING_START is not None and tok.type == _FSTRING_START:
            fstring_starts.append(tok.start[0])
        elif _FSTRING_END is not None and tok.type == _FSTRING_END and fstring_starts:
            start = fstring_starts.pop()
            if start < tok.end[0]:
                spans.append((start, tok.end[0]))
    for start_row, end_row in spans:
        # Lines are 1-based in tokens; the lines after the opening one, up to and including the closing one, start inside.
        for row in range(start_row + 1, min(end_row, len(lines)) + 1):
            state[row - 1] = True
    return state


def _touches_multiline_string(lines, state_before_block, state_after_block=None):
    """True if ``lines`` (a slice starting where ``state_before_block`` applies) starts inside a
    multi-line string, or ends inside one (the line after it starts inside) -- either way a fragment
    whose string boundaries cannot be resolved from this slice alone. Without *state_after_block*
    (older callers) an odd local delimiter count stands in for "ends inside".
    """
    if state_before_block:
        return True
    if state_after_block is not None:
        return bool(state_after_block)
    text = "".join(lines)
    return (text.count('"""') + text.count("'''")) % 2 == 1


def looks_like_import_or_call_list(old_block: Sequence[str], new_block: Sequence[str]) -> Optional[str]:
    """True if old_block and new_block are the SAME tokens (ignoring whitespace/
    commas/parens) but spread over a DIFFERENT number of lines -- the arg/import
    explosion (or collapse) pattern. Returns 'explode' / 'collapse' / None.
    """
    old_txt = norm("".join(old_block))
    new_txt = norm("".join(new_block))
    if old_txt != new_txt or old_txt == "":
        return None
    if len(new_block) > len(old_block):
        return "explode"
    if len(new_block) < len(old_block):
        return "collapse"
    return None


def _sub_hunk(stag, s_old, s_new, orig_span, fmt_span, orig_string_state, fmt_string_state):
    """Lines to emit for one fine-grained opcode of a replace hunk (*orig_span*/*fmt_span* are absolute line index pairs)."""
    if stag == "equal":
        return list(s_new)
    if stag == "insert" and is_all_blank(s_new):
        return []
    if stag == "delete" and is_all_blank(s_old):
        return []
    if _touches_multiline_string(s_old, orig_string_state[orig_span[0]], orig_string_state[orig_span[1]]) or _touches_multiline_string(
        s_new, fmt_string_state[fmt_span[0]], fmt_string_state[fmt_span[1]]
    ):
        # A fragment of a multi-line triple-quoted string; norm() cannot reliably
        # classify it (see _touches_multiline_string). Reject conservatively rather
        # than risk silently applying a misclassified explosion.
        return list(s_old)
    if looks_like_import_or_call_list(s_old, s_new) == "explode":
        return list(s_old)
    return list(s_new)


class _WronglyAlignedError(Exception):
    """The two texts were laid beside each other wrongly, so no hunk of them says what Black changed."""


def _opcodes(old: Sequence[str], new: Sequence[str]) -> "list[tuple[str, int, int, int, int]]":
    """The steps from *old* to *new*. Black takes no statement away and adds none. A step that does says that a blank line which Black inserts was matched with
    one further down. The statement between them looks deleted then, which is always taken, and the hunk with its new form is no exploded call any more."""
    steps: "list[tuple[str, int, int, int, int]]" = [(str(t), a, b, c, d) for t, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()]
    lone = (old[i1:i2] or new[j1:j2] for tag, i1, i2, j1, j2 in steps if tag in ("delete", "insert"))
    if any(norm("".join(block)) for block in lone):  # a comma or a bracket on its own line may come and go
        raise _WronglyAlignedError
    return steps


def _replace_hunk(old_block, new_block, i1, j1, orig_string_state, fmt_string_state):
    """Lines to emit for a ``replace`` hunk starting at old line *i1* / new line *j1*.

    Never short-circuit on the whole replace block: it may bundle an
    explosion-like change with an unrelated adjacent one (e.g. Black
    merges a semicolon-split and a nearby quote-style fix into one
    hunk because they're on consecutive lines). Always re-diff at a
    finer grain so only the excluded sub-part gets rejected.
    """
    sub_out = []
    for stag, si1, si2, sj1, sj2 in _opcodes(old_block, new_block):
        s_old = old_block[si1:si2]
        s_new = new_block[sj1:sj2]
        sub_out.extend(_sub_hunk(stag, s_old, s_new, (i1 + si1, i1 + si2), (j1 + sj1, j1 + sj2), orig_string_state, fmt_string_state))
    return sub_out


def _filter(orig_lines: Sequence[str], fmt_lines: Sequence[str]) -> "list[str]":
    """*orig_lines* with the hunks of *fmt_lines* that are of no excluded class. Each hunk is judged alone, so the outcome need not be Python."""
    orig_string_state = _triple_quote_state_before_each_line(orig_lines)
    fmt_string_state = _triple_quote_state_before_each_line(fmt_lines)
    out: "list[str]" = []
    for tag, i1, i2, j1, j2 in _opcodes(orig_lines, fmt_lines):
        old_block = orig_lines[i1:i2]
        new_block = fmt_lines[j1:j2]
        if tag == "equal":
            out.extend(new_block)
        elif tag == "insert":
            # pure blank-line insertion -> reject (keep nothing, i.e. don't insert)
            if not is_all_blank(new_block):
                out.extend(new_block)
        elif tag == "replace":
            out.extend(_replace_hunk(old_block, new_block, i1, j1, orig_string_state, fmt_string_state))
        # "delete" emits nothing: a blank-line removal is accepted, and so is a non-blank deletion with nothing replacing it
    return out


def _filtered_piece(old: Sequence[str], new: Sequence[str]) -> "list[str]":
    """:func:`_filter` for a part of a file. A part that cannot be judged stays as it is."""
    try:
        return _filter(old, new)
    except _WronglyAlignedError:  # best-effort: the caller has a second version of this part, and checks the whole text
        return list(old)


class _Code(NamedTuple):
    """What a text says, apart from its layout."""

    tree: ast.Module
    comments: "Counter[str]"


#: What a comment is made of. Black adds a space after ``#`` and in ``type:ignore``, and puts the comments of two lines that it joins behind each other.
_COMMENT_WORD = re.compile(r"\w+|[^\w\s#]")


def _code(source: str) -> _Code:
    return _Code(parse_text(source), Counter(word for _, comment in comment_tokens(source) for word in _COMMENT_WORD.findall(comment)))


def _says(code: _Code, source: str) -> bool:
    """Whether *source* is the same code as the text that *code* was read from: the same tree, and no comment lost or doubled."""
    try:
        other = _code(source)
    except (SyntaxError, tokenize.TokenError):  # best-effort: a text that does not parse is not the same code
        return False
    return other.comments == code.comments and _same_tree(other.tree, code.tree)


def _standalone_text(node: ast.AST) -> Optional[str]:
    """The lines of a string that is a statement of its own, without the white space around them: Black indents a docstring anew."""
    value = node.value if isinstance(node, ast.Expr) else None
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return "\n".join(line.strip() for line in text_lines(value.value)).strip()
    return None


def _field(node: ast.AST, name: str) -> object:
    value = getattr(node, name, None)
    if isinstance(node, ast.Delete) and name == "targets":
        return [part for target in node.targets for part in target_parts(target)]
    return value


def _same_tree(one: ast.AST, other: ast.AST) -> bool:
    """Whether two trees are equal but for what Black may change: white space in a docstring, the prefix ``u``, the parentheses of ``del (a, b)``."""
    pairs: "list[tuple[object, object]]" = [(one, other)]
    while pairs:
        a, b = pairs.pop()
        if type(a) is not type(b):
            return False
        if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            pairs.extend(zip(a, b))
        elif isinstance(a, ast.AST) and isinstance(b, ast.AST) and _standalone_text(a) == _standalone_text(b):
            if _standalone_text(a) is None:
                pairs.extend((_field(a, name), _field(b, name)) for name in a._fields if name != "kind")
        elif a != b:
            return False
    return True


#: Tokens that start no logical line.
_LAYOUT_TOKENS = frozenset({tokenize.INDENT, tokenize.DEDENT, tokenize.NL, tokenize.COMMENT, tokenize.ENDMARKER})


def _statements(nodes: Iterable[ast.AST]) -> "Iterator[ast.stmt]":
    """Every statement at any depth, in the order of the text."""
    for node in nodes:
        if isinstance(node, ast.stmt):
            yield node
        for block in ("cases", "body", "handlers", "orelse", "finalbody"):
            yield from _statements(getattr(node, block, ()))


def _place(statement: ast.stmt) -> "tuple[int, int]":
    """Row and column where *statement* starts, its first decorator included."""
    decorators: "list[ast.expr]" = getattr(statement, "decorator_list", [])
    return min([statement.lineno, *(decorator.lineno for decorator in decorators)]) - 1, statement.col_offset


class _Layout:
    """Where the logical lines of a text stand, and which statement starts which of them."""

    def __init__(self, rows: Sequence[str], tree: ast.Module) -> None:
        self.rows = rows
        self.lines: "list[tuple[int, int, int]]" = []  # first row, the row behind the last one, column
        start: "Optional[tuple[int, int]]" = None
        for token in _tokens(rows):
            if start is None and token.type not in _LAYOUT_TOKENS:
                start = token.start
            if start is not None and token.type == tokenize.NEWLINE:
                self.lines.append((start[0] - 1, token.start[0], start[1]))
                start = None
        numbers = {(row, column): number for number, (row, _, column) in enumerate(self.lines)}
        self.statements = [numbers.get(_place(statement)) for statement in _statements(tree.body)]

    def span(self, lines: range) -> "tuple[int, int, int]":
        """First row, the row behind the last one, and the column of the first of *lines*."""
        first, _, column = self.lines[lines[0]]
        return first, self.lines[lines[-1]][1], column


def _shared_lines(old: _Layout, new: _Layout) -> "Iterator[tuple[range, range]]":
    """The logical lines of both texts that belong together.

    A statement that starts a line in both is a sure mark. Between two marks the lines go one by one when both texts have as many (a decorator, ``else:``),
    and all together otherwise (``a = 1; b = 2``)."""
    marks = [(a, b) for a, b in zip(old.statements, new.statements) if a is not None and b is not None]
    for (a, c), (b, d) in zip([(0, 0), *marks], [*marks, (len(old.lines), len(new.lines))]):
        if b - a == d - c:
            yield from ((range(a + i, a + i + 1), range(c + i, c + i + 1)) for i in range(b - a))
        else:
            yield range(a, b), range(c, d)


class _Piece(NamedTuple):
    """One logical line, or what stands between two of them."""

    wanted: "list[str]"  # as the filter leaves it
    sure: "list[str]"  # a form that says the same whatever becomes of the other pieces


def _indentation(row: str) -> str:
    return row[: len(row) - len(row.lstrip(" \t\f"))]


def _moved(rows: Sequence[str], column: int) -> "list[str]":
    """The logical line *rows* starting at *column*. A row inside a string stays, and so does one that is further left than the first."""
    lead = _indentation(rows[0])
    inside = _triple_quote_state_before_each_line(rows)
    return [" " * column + row[len(lead) :] if row.startswith(lead) and row.strip() and not within else row for row, within in zip(rows, inside)]


def _line_piece(old_rows: Sequence[str], new_rows: Sequence[str], column: Optional[int], single: bool) -> _Piece:
    """*column* is the new one of a line that Black indents in another way, *single* whether *old_rows* are one logical line."""
    sure = list(old_rows)
    if column is not None:
        sure = _moved(old_rows, column) if single else list(new_rows)
    return _Piece(_filtered_piece(sure, new_rows), sure)


def _pieces(old: _Layout, new: _Layout) -> "Iterator[_Piece]":
    """Both texts side by side, cut so that no hunk can reach from one statement into the next."""
    row = new_row = 0
    after_moved = False
    for mine, theirs in _shared_lines(old, new):
        first, end, column = old.span(mine)
        new_first, new_end, new_column = new.span(theirs)
        moved = column != new_column
        between, new_between = old.rows[row:first], new.rows[new_row:new_first]
        yield _Piece(_filtered_piece(between, new_between), list(new_between if moved or after_moved else between))
        yield _line_piece(old.rows[first:end], new.rows[new_first:new_end], new_column if moved else None, len(mine) == 1)
        row, new_row, after_moved = end, new_end, moved
    rest, new_rest = old.rows[row:], new.rows[new_row:]
    yield _Piece(_filtered_piece(rest, new_rest), list(new_rest if after_moved else rest))


def _by_statement(code: _Code, orig_lines: Sequence[str], fmt_lines: Sequence[str]) -> str:
    """The filtered text put together piece by piece: as many pieces as the filter wants them as leave the code as it is, the others in their sure form."""
    old, new = _Layout(orig_lines, code.tree), _Layout(fmt_lines, parse_text("".join(fmt_lines)))
    pieces = list(_pieces(old, new)) if len(old.statements) == len(new.statements) else []
    taken = [piece.sure for piece in pieces]
    if not _says(code, _joined(taken)):
        raise UnsafeMergeError("Black's changes cannot be told apart here; format the file with Black alone, or leave it out")
    groups = [[number for number, piece in enumerate(pieces) if piece.wanted != piece.sure]]
    while groups:
        group = groups.pop()
        trial = list(taken)
        for number in group:
            trial[number] = pieces[number].wanted
        if _says(code, _joined(trial)):
            taken = trial
        elif len(group) > 1:
            groups += [group[len(group) // 2 :], group[: len(group) // 2]]
    return _joined(taken)


def _joined(parts: "Iterable[Sequence[str]]") -> str:
    return "".join(row for part in parts for row in part)


def filtered_apply(orig: str, formatted: str) -> str:
    """The original text with every change of *formatted*, Black's version of it, that is of no excluded class.

    The result is the same code as *orig*. Hunk by hunk it need not be: the closing quotes of a string can be in one hunk and the rest of it in another that is
    refused, and a hunk can hold a line of the statement before. Then the two texts are walked statement by statement. :class:`UnsafeMergeError` when that does
    not help either."""
    if orig.startswith(_BOM):
        return _BOM + filtered_apply(orig[1:], formatted[1:] if formatted.startswith(_BOM) else formatted)
    orig_lines, fmt_lines = source_lines(orig), source_lines(formatted)
    try:
        result = "".join(_filter(orig_lines, fmt_lines))
    except _WronglyAlignedError:  # best-effort: the walk by statements below does not need the hunks
        result = ""
    if result in (orig, formatted):
        return result
    try:
        code = _code(orig)
    except (SyntaxError, tokenize.TokenError) as exc:
        version = ".".join(map(str, sys.version_info[:2]))
        raise UnsafeMergeError(f"Python {version} cannot parse the file, so nothing shows that the filtered text is the same code: {exc}") from exc
    return result if _says(code, result) else _by_statement(code, orig_lines, fmt_lines)


_PREFILTER_BATCH = 200
#: Windows takes 32,767 characters in one command line.
_PREFILTER_CHARACTERS = 24_000


def _batches(files: list[str]) -> Iterator[list[str]]:
    """*files* in groups that fit into one command line each."""
    batch: list[str] = []
    length = 0
    for name in files:
        if batch and (len(batch) == _PREFILTER_BATCH or length + len(name) + 3 > _PREFILTER_CHARACTERS):
            yield batch
            batch, length = [], 0
        batch.append(name)
        length += len(name) + 3  # a space, and the quotes around a name with one
    if batch:
        yield batch


def _flagged_in(batch: list[str], config_path: str) -> list[str]:
    """The files of one *batch* that Black would change; all of them when Black could not say."""
    # "--" ends the options: a tracked file named "-c" or "--fast" would otherwise be read as an option and change the verdict.
    try:
        proc = subprocess.run([*_BLACK_CMD, "--check", "--config", config_path, "--", *batch], capture_output=True, timeout=_BLACK_TIMEOUT_S)
    except OSError as exc:
        sys.stderr.write(f"black could not be started for {len(batch)} files at once, so each is checked alone: {exc}\n")
        return batch
    if proc.returncode == 0:
        return []
    err = proc.stderr.decode("utf-8", "replace").replace("\r\n", "\n")
    named = set()
    for line in err.splitlines():
        for prefix in ("would reformat ", "error: cannot format "):
            if line.startswith(prefix):
                named.add(line[len(prefix) :].split(": ", 1)[0].strip())
    by_normalised = {os.path.normpath(f): f for f in batch}
    hits = [by_normalised[os.path.normpath(n)] for n in named if os.path.normpath(n) in by_normalised]
    if proc.returncode not in (0, 1) or not hits or len(hits) < len(named):
        hits = batch  # black itself failed, or a name in its report belongs to no file: check them all, the slow way
    return hits


def files_black_would_change(files: list[str], config_path: str) -> list[str]:
    """Subset of *files* for which one batched ``black --check`` says "would reformat" or fails to format.

    Spawning Black once per file costs a Python start-up each (~0.4 s), which on a few thousand files outran a 15-minute job. Black run
    over many files in one process takes seconds, and a file it leaves alone cannot produce a filtered change either: the filter only
    DROPS hunks from Black's output, so identical input and output stay identical. Only the files named here need the per-file filtered
    comparison. A batch Black cannot run at all (unusable config, crash) falls back to the full list, so the check is never weaker
    than the per-file path.
    """
    return [name for batch in _batches(files) for name in _flagged_in(batch, config_path)]


def _encoding_of(content: bytes) -> str:
    """The encoding that the file names in its first two lines, or UTF-8. A byte order mark stays a character of the text."""
    encoding, _ = tokenize.detect_encoding(io.BytesIO(content).readline)
    return "utf-8" if encoding == "utf-8-sig" else encoding


def _filtered(path: str, content: bytes, config_path: str) -> "tuple[str, str]":
    encoding = _encoding_of(content)
    orig = content.decode(encoding)
    return orig, filtered_apply(orig, run_black_stdin(orig, config_path, filename=path, encoding=encoding))


def process_one(path: str, config_path: str) -> tuple[bool, str, str]:
    """Returns (changed: bool, orig: str, result: str)."""
    orig, result = _filtered(path, pathlib.Path(path).read_bytes(), config_path)
    return result != orig, orig, result


def _refuse(message: str) -> NoReturn:
    raise SystemExit(usage_error("black_filtered_apply", message))


def _pop_config(args):
    config_path = None
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--config":
            if i + 1 >= len(args):
                _refuse("--config needs a value: --config <path-to-pyproject.toml>")
            config_path = args[i + 1]
            i += 2
            continue
        if a.startswith("--config="):
            config_path = a.split("=", 1)[1]
        else:
            rest.append(a)
        i += 1
    return config_path, rest


def _differs_or_unreadable(path, config_path):
    """True when the filtered result differs from the file, or the file could not be checked."""
    try:
        changed, _, _ = process_one(path, config_path)
    except Exception as e:
        # Broadened from RuntimeError-only: process_one's own file read (encoding="utf-8")
        # can raise UnicodeDecodeError, and any other per-file I/O/subprocess hiccup should
        # not abort the whole --check run -- report it and keep going, same as the
        # RuntimeError case black itself raises.
        print(f"ERROR: {path}: {type(e).__name__}: {e}", file=sys.stderr)
        changed = True
    return changed


def _run_check(args, config_path):
    """``--check`` mode: report files with non-excluded-class Black findings and exit 1 if any."""
    if not args:
        _refuse("--check needs at least one directory or file to check")
    try:
        files = discover_py_files(args)
    except DiscoveryError as exc:
        _refuse(f"--check: {exc}")

    candidates = files_black_would_change(files, config_path)
    # One Black process per candidate, run side by side: the threads only wait on subprocesses.
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(8, os.cpu_count() or 1))) as pool:
        verdicts = list(pool.map(lambda path: _differs_or_unreadable(path, config_path), candidates))
    changed_files = [path for path, changed in zip(candidates, verdicts) if changed]
    if changed_files:
        print(f"{len(changed_files)}/{len(files)} files have non-excluded-class Black findings:")
        for p in changed_files:
            print(f"  {p}")
        raise SystemExit(1)
    print(f"All {len(files)} files are filtered-Black-clean.")


def _format_file(path, write, config_path):
    """Print the diff of one file, or rewrite it with *write*."""
    content = pathlib.Path(path).read_bytes()
    orig, result = _filtered(path, content, config_path)
    if result == orig:
        print(f"UNCHANGED: {path}")
    elif write:
        rewrite_file(path, content, result.encode(_encoding_of(content)))
        print(f"WROTE: {path}")
    else:
        sys.stdout.writelines(difflib.unified_diff(source_lines(orig), source_lines(result), fromfile=path, tofile=path))


def _run_format(files, write, config_path):
    """Default mode: print a diff per changed file, or rewrite it with ``--write``. A file that cannot be handled is named, and the others are still done."""
    if not files:
        _refuse("no file to format: name at least one .py file")
    missing = [path for path in files if not os.path.isfile(path)]
    if missing:
        _refuse(f"not a file: {', '.join(missing)} (only --check takes folders)")
    failed = False
    for path in files:
        try:
            _format_file(path, write, config_path)
        except Exception as exc:  # noqa: PERF203 - whatever stops one file, the state of the ones behind it must not stay unknown
            print(f"ERROR: {path}: {type(exc).__name__}: {exc}", file=sys.stderr)
            failed = True
    if failed:
        raise SystemExit(1)


def main(argv: Optional[Sequence[str]] = None) -> None:
    """Command line entry point: format the given files with black, keeping only the changes on lines that differ (``--check`` only reports)."""
    args = list(sys.argv[1:] if argv is None else argv)
    write = "--write" in args
    check = "--check" in args
    if write and check:
        _refuse("--check and --write are mutually exclusive: --check never rewrites files")
    args = [a for a in args if a not in ("--write", "--check")]
    config_path, args = _pop_config(args)
    wrong = wrong_options(args)
    if wrong:
        _refuse(wrong)
    if not config_path:
        _refuse("--config <path-to-pyproject.toml> is required")

    if check:
        _run_check(args, config_path)
        return
    _run_format(args, write, config_path)


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    main()
