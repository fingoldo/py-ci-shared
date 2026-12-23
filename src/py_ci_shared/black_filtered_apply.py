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

Exit codes: 1 when --check found something, 2 when the command line cannot be run (an
unknown option, a missing --config, a --check path that is not there or holds no .py file).

Without --write and without --check: prints a unified diff of what WOULD
change for each listed FILE and exits 0.
With --write: rewrites each listed FILE in place.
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
from collections.abc import Iterable, Sequence
from typing import NoReturn, Optional

from py_ci_shared._core import CorpusError, iter_files
from py_ci_shared._core.command_line import usage_error, wrong_options

__all__ = [
    "DiscoveryError",
    "EXCLUDED_DIR_NAMES",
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


_BLACK_CMD = _split_command(os.environ["BLACK_CMD"]) if os.environ.get("BLACK_CMD") else [sys.executable, "-I", "-m", "black"]


class DiscoveryError(Exception):
    """A --check root is missing, or a directory root holds nothing to check."""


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


def run_black_stdin(src: str, config_path: str, filename: Optional[str] = None) -> str:
    """Black's output for *src*. With *filename*, Black sees the path (``--stdin-filename``): its force-exclude
    and .pyi mode apply, and an excluded file comes back unchanged."""
    cmd = [*_BLACK_CMD, "-q", "--config", config_path]
    if filename:
        # Black drops a stdin path it cannot resolve outside the project root (files.resolves_outside_root_or_cannot_stat), and a relative
        # path to a file that does not exist is not resolved on Windows: pass the absolute path so the filename decides force-exclude and .pyi.
        cmd += ["--stdin-filename", os.path.abspath(str(filename))]
    proc = subprocess.run(
        [*cmd, "-"],
        input=src.encode("utf-8"),
        capture_output=True,
        timeout=_BLACK_TIMEOUT_S,
    )
    if proc.returncode not in (0,):
        raise RuntimeError(f"black failed: {proc.stderr.decode('utf-8', 'replace')}")
    out = proc.stdout.decode("utf-8")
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
        tokens = list(tokenize.generate_tokens(io.StringIO("".join(lines)).readline))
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


def _replace_hunk(old_block, new_block, i1, j1, orig_string_state, fmt_string_state):
    """Lines to emit for a ``replace`` hunk starting at old line *i1* / new line *j1*.

    Never short-circuit on the whole replace block: it may bundle an
    explosion-like change with an unrelated adjacent one (e.g. Black
    merges a semicolon-split and a nearby quote-style fix into one
    hunk because they're on consecutive lines). Always re-diff at a
    finer grain so only the excluded sub-part gets rejected.
    """
    sub_sm = difflib.SequenceMatcher(None, old_block, new_block, autojunk=False)
    sub_out = []
    for stag, si1, si2, sj1, sj2 in sub_sm.get_opcodes():
        s_old = old_block[si1:si2]
        s_new = new_block[sj1:sj2]
        sub_out.extend(_sub_hunk(stag, s_old, s_new, (i1 + si1, i1 + si2), (j1 + sj1, j1 + sj2), orig_string_state, fmt_string_state))
    return sub_out


def filtered_apply(orig: str, formatted: str) -> str:
    """The original text with only those black changes applied that touch its changed lines, keeping unrelated formatting as it was."""
    orig_lines = orig.splitlines(keepends=True)
    fmt_lines = formatted.splitlines(keepends=True)
    orig_string_state = _triple_quote_state_before_each_line(orig_lines)
    fmt_string_state = _triple_quote_state_before_each_line(fmt_lines)
    sm = difflib.SequenceMatcher(None, orig_lines, fmt_lines, autojunk=False)
    out = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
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
    return "".join(out)


_PREFILTER_BATCH = 200


def files_black_would_change(files: list[str], config_path: str) -> list[str]:
    """Subset of *files* for which one batched ``black --check`` says "would reformat" or fails to format.

    Spawning Black once per file costs a Python start-up each (~0.4 s), which on a few thousand files outran a 15-minute job. Black run
    over many files in one process takes seconds, and a file it leaves alone cannot produce a filtered change either: the filter only
    DROPS hunks from Black's output, so identical input and output stay identical. Only the files named here need the per-file filtered
    comparison. A batch Black cannot run at all (unusable config, crash) falls back to the full list, so the check is never weaker
    than the per-file path.
    """
    flagged = []
    for i in range(0, len(files), _PREFILTER_BATCH):
        batch = files[i : i + _PREFILTER_BATCH]
        # "--" ends the options: a tracked file named "-c" or "--fast" would otherwise be read as an option and change the verdict.
        proc = subprocess.run([*_BLACK_CMD, "--check", "--config", config_path, "--", *batch], capture_output=True, timeout=_BLACK_TIMEOUT_S)
        if proc.returncode == 0:
            continue
        err = proc.stderr.decode("utf-8", "replace").replace("\r\n", "\n")
        named = set()
        for line in err.splitlines():
            for prefix in ("would reformat ", "error: cannot format "):
                if line.startswith(prefix):
                    named.add(line[len(prefix) :].split(": ", 1)[0].strip())
        by_normalised = {os.path.normpath(f): f for f in batch}
        hits = [by_normalised[os.path.normpath(n)] for n in named if os.path.normpath(n) in by_normalised]
        if proc.returncode not in (0, 1) or not hits:
            hits = batch  # black itself failed, or its report could not be matched to files: check them all, the slow way
        flagged.extend(hits)
    return flagged


def process_one(path: str, config_path: str) -> tuple[bool, str, str]:
    """Returns (changed: bool, orig: str, result: str)."""
    with open(path, "r", encoding="utf-8", newline="") as f:
        orig = f.read()
    formatted = run_black_stdin(orig, config_path, filename=path)
    result = filtered_apply(orig, formatted)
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


def _run_format(files, write, config_path):
    """Default mode: print a diff per changed file, or rewrite it with ``--write``."""
    for path in files:
        changed, orig, result = process_one(path, config_path)
        if not changed:
            print(f"UNCHANGED: {path}")
            continue
        if write:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(result)
            print(f"WROTE: {path}")
        else:
            diff = difflib.unified_diff(
                orig.splitlines(keepends=True),
                result.splitlines(keepends=True),
                fromfile=path,
                tofile=path,
            )
            sys.stdout.writelines(diff)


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
