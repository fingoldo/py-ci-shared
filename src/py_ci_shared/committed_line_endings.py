"""Line endings of what is COMMITTED: bare CR, mixed CRLF/LF, and CRLF in a text blob.

``src/pyutilz/dev/code_audit/constructor_param_overwritten.py`` was committed in pyutilz fa1aab0 (2026-09-03) with 306
bare-CR line ends, 18 CRLF and 0 LF, and stayed that way for 23 days (fixed in 60c59c3); black could not format it.
mlframe needed three "restore LF" commits on one day (7e2c512e8, 572848918, 58af3ebe0). ``lf_file_writes`` checks code
that WRITES files; nothing checked what is in the index. Two traps make the worktree the wrong place to look: on
Windows ``core.autocrlf`` turns every LF blob into CRLF on checkout (a worktree byte scan reported 2448 of glossum's
2494 files as CRLF, all artefacts), and pre-commit's ``mixed-line-ending`` hook does not see a CR-only file as mixed.

So the gate reads the index blobs (``git ls-files -s`` + ``git cat-file --batch``) and counts the endings from the
bytes. git's own verdict (``git ls-files --eol``) cannot be the filter: git calls a file with lone CRs binary, and the
seed file reads as ``i/-text``. A blob git calls binary is checked when it holds no NUL byte and decodes as UTF-8, so
images and archives stay out and a CR-damaged source file does not. ``.gitattributes`` is honoured: ``-text`` (or
``binary``) skips a file, which is how a fixture that must keep CRLF opts out. ``eol=crlf`` does not: it only sets
what a checkout writes, and git itself stores such a file with LF, so a CRLF blob under it is a finding too. One
finding per file, with the three counts; its baseline key is the rule and path, so a count change does not re-key it.

Usage in a consumer's meta test::

    from py_ci_shared.committed_line_endings import assert_committed_line_endings

    def test_committed_files_have_lf_line_endings():
        assert_committed_line_endings(REPO_ROOT)
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

from ._core.paths import display_root
from ._core import Baseline, CorpusError, EmptyScanError, Finding
from ._core.git import GitError, git_text, run_git

logger = logging.getLogger(__name__)

__all__ = ["RULE_BARE_CR", "RULE_CRLF", "RULE_MIXED", "Endings", "assert_committed_line_endings", "find_committed_line_endings", "index_endings"]

RULE_BARE_CR = "committed-bare-cr"
RULE_MIXED = "committed-mixed-endings"
RULE_CRLF = "committed-crlf"

PathLike = Union[str, Path]
_SKIPPED_MODES = frozenset({"160000", "120000"})  # a submodule commit, a symlink
_CLEAN_VERDICTS = frozenset({"lf", "none"})  # git saw only LF, or no line end at all


@dataclass(frozen=True)
class Endings:
    """Line-end counts of one index blob."""

    path: str
    crlf: int
    lf: int
    bare_cr: int


def _git(root: Path, *args: str, stdin: Optional[bytes] = None) -> bytes:
    try:
        proc = run_git(root, *args, stdin=stdin)
    except GitError as exc:
        raise CorpusError(f"cannot run git in {display_root(root)}: {exc}") from exc
    if proc.returncode != 0:
        raise CorpusError(f"git {' '.join(args[:2])} failed in {display_root(root)}: {git_text(proc.stderr).strip()}")
    return proc.stdout


def _records(raw: bytes) -> Iterator[tuple[str, str]]:
    """``(head, path)`` per NUL-terminated ``<head>\\t<path>`` record."""
    for record in raw.split(b"\0"):
        if b"\t" in record:
            head, path = record.split(b"\t", 1)
            yield head.decode("utf-8", "replace"), path.decode("utf-8", "surrogateescape")


def _text_files(root: Path, only: Optional[Sequence[str]] = None) -> dict[str, str]:
    """Index path -> git's verdict on the blob (``lf``, ``crlf``, ``mixed``, ``none``, ``-text``), for every file not marked ``-text``/``binary``.

    With *only*, just those paths are asked about (``git ls-files --eol`` stats the worktree file of each one it reports,
    which is the whole cost of the call on a large tree), in command lines that stay under the Windows limit."""
    out: dict[str, str] = {}
    if only is None:
        raws = [_git(root, "ls-files", "-z", "--eol")]
    else:
        raws = [_git(root, "ls-files", "-z", "--eol", "--", *chunk) for chunk in _pathspec_chunks(only)]
    for head, path in (record for raw in raws for record in _records(raw)):
        fields = head.split()
        index = next((f[2:] for f in fields if f.startswith("i/")), "")
        attr = " ".join(f[5:] if f.startswith("attr/") else f for f in fields if not f.startswith(("i/", "w/")))
        attrs = attr.split()
        if "-text" in attrs or "binary" in attrs:
            continue
        out[path] = index
    return out


_ARGV_BUDGET = 20000  # characters of pathspec per git call; Windows caps a command line at 32,767


def _pathspec_chunks(paths: Sequence[str]) -> Iterator[list[str]]:
    """``:(literal)<path>`` pathspecs in groups whose total length stays under :data:`_ARGV_BUDGET`."""
    chunk: list[str] = []
    size = 0
    for path in paths:
        spec = ":(literal)" + path
        if chunk and size + len(spec) + 1 > _ARGV_BUDGET:
            yield chunk
            chunk, size = [], 0
        chunk.append(spec)
        size += len(spec) + 1
    if chunk:
        yield chunk


def _blobs(root: Path) -> dict[str, str]:
    """Index path -> blob id (stage 0, or the first stage of a conflicted path); submodules and symlinks left out."""
    out: dict[str, str] = {}
    for head, path in _records(_git(root, "ls-files", "-s", "-z")):
        mode, sha, _stage = head.split()
        if mode not in _SKIPPED_MODES:
            out.setdefault(path, sha)
    return out


def _cat_blobs(root: Path, shas: list[str]) -> dict[str, bytes]:
    """Every blob in one ``git cat-file --batch`` process."""
    if not shas:
        return {}
    raw = _git(root, "cat-file", "--batch", stdin=("\n".join(shas) + "\n").encode("ascii"))
    out: dict[str, bytes] = {}
    at = 0
    while at < len(raw):
        nl = raw.index(b"\n", at)
        header = raw[at:nl].decode("ascii", "replace").split()
        at = nl + 1
        if len(header) < 3 or header[1] == "missing":
            continue
        size = int(header[2])
        out[header[0]] = raw[at : at + size]
        at += size + 1  # the blob is followed by one newline
    return out


_BLOBS_AT_ONCE = 500


def _each_blob(root: Path, blobs: Mapping[str, str]) -> "Iterator[tuple[str, Optional[bytes]]]":
    """``(path, content)`` for each path of *blobs* (path -> blob id) in path order, None for a blob git does not have.

    One batch of blobs is held at a time: all of mlframe's index is 128 MB, and the answer of git and the contents cut out of it were held together."""
    paths = sorted(blobs)
    for start in range(0, len(paths), _BLOBS_AT_ONCE):
        batch = paths[start : start + _BLOBS_AT_ONCE]
        contents = _cat_blobs(root, sorted({blobs[path] for path in batch}))
        for path in batch:
            yield path, contents.get(blobs[path])
        del contents  # before the next batch is read


def _decodes_as_text(data: bytes) -> bool:
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        logger.debug("file is not UTF-8 text: %s", type(exc).__name__)
        return False
    return True


def index_endings(root: PathLike, *, skip_clean: bool = False) -> list[Endings]:
    """Line-end counts of every text file in the index of the git repo at *root*, sorted by path.

    With *skip_clean* a blob git itself reports as ``lf`` or ``none`` is not read and gets zero counts: git calls any blob with
    a lone CR binary, so such a blob has no bare CR, no CRLF and nothing a finding is made of. Most of a tree is such files, and
    reading them is the whole cost of the scan."""
    base = Path(root)
    if not base.is_dir():
        raise CorpusError(f"corpus root does not exist: {base}")
    verdict = _text_files(base)  # path -> git's eol verdict on the index blob
    ids = {path: sha for path, sha in _blobs(base).items() if path in verdict}
    unread = {path for path in ids if skip_clean and verdict[path] in _CLEAN_VERDICTS}
    out = [Endings(path, 0, 0, 0) for path in unread]
    for path, content in _each_blob(base, {path: sha for path, sha in ids.items() if path not in unread}):
        data = content or b""
        if verdict[path] == "-text" and not _decodes_as_text(data):
            continue
        crlf = data.count(b"\r\n")
        out.append(Endings(path, crlf, data.count(b"\n") - crlf, data.count(b"\r") - crlf))
    return sorted(out, key=lambda endings: endings.path)


def _grep_blobs(root: Path, *pattern_args: str) -> Optional[set[str]]:
    """Index paths whose blob has a line matching the pattern (``git grep --cached -l``, binary blobs searched as text); None when git cannot say."""
    try:
        proc = run_git(root, "grep", "--cached", "-l", "-z", "-a", *pattern_args)
    except GitError as exc:
        logger.debug("git grep unavailable, reading every blob: %s", exc)
        return None
    if proc.returncode not in (0, 1):  # 1 = no match
        logger.debug("git grep failed (exit %s), reading every blob", proc.returncode)
        return None
    return {record.decode("utf-8", "surrogateescape") for record in proc.stdout.split(b"\0") if record}


def _text_attribute_unset(root: Path, paths: list[str]) -> Optional[set[str]]:
    """Paths whose ``text`` attribute is unset (``-text``, ``binary``): the ones ``ls-files --eol`` reports as ``attr/-text``."""
    proc = run_git(root, "check-attr", "-z", "--stdin", "text", stdin=b"".join(p.encode("utf-8", "surrogateescape") + b"\0" for p in paths))
    if proc.returncode != 0:
        return None
    fields = proc.stdout.split(b"\0")
    return {fields[i].decode("utf-8", "surrogateescape") for i in range(0, len(fields) - 2, 3) if fields[i + 2] == b"unset"}


def _cr_candidate_endings(root: Path) -> Optional[tuple[list[Endings], int]]:
    """``(endings of the blobs that hold a CR, number of text files examined)`` without reading the other blobs; None when this route is not safe.

    A blob without a CR byte has no bare CR and no CRLF, so it can never be a finding: ``git grep --cached`` finds the few
    blobs that have one (2.7 s over 37,000 files), and only those are asked for their attributes' verdict and read. The
    count of examined files (the ``min_files`` floor) is every blob whose ``text`` attribute is not unset, less the blobs
    with a NUL byte that the reading route skips as not text. It differs from the reading route only for a blob without a
    NUL byte or CR that is not valid UTF-8 and that git counts as binary for its control characters."""
    staged = _git(root, "ls-files", "-s", "-z")
    blobs: dict[str, str] = {}
    for head, path in _records(staged):
        mode, sha, stage = head.split()
        if stage != "0":
            return None  # a conflicted path: let the reading route pick its stage
        if mode not in _SKIPPED_MODES:
            blobs[path] = sha
    unset = _text_attribute_unset(root, list(blobs))
    if unset is None:
        return None
    examined = [path for path in blobs if path not in unset]
    holding_cr = _grep_blobs(root, "-F", "-e", "\r")
    if holding_cr is None:
        return None
    candidates = sorted(path for path in examined if path in holding_cr)
    n_candidates = len(candidates)
    if len(candidates) > 64 and len(candidates) * 4 > len(examined):
        return None  # most files hold a CR: reading them all is no slower
    holding_nul = _grep_blobs(root, "-P", "-e", r"\x00")
    if holding_nul is None:
        return None
    verdict = _text_files(root, candidates)
    candidates = [path for path in candidates if path in verdict]
    out: list[Endings] = []
    for path, content in _each_blob(root, {path: blobs[path] for path in candidates}):
        blob = content or b""
        if verdict[path] == "-text" and not _decodes_as_text(blob):
            continue
        crlf = blob.count(b"\r\n")
        out.append(Endings(path, crlf, blob.count(b"\n") - crlf, blob.count(b"\r") - crlf))
    others = len(examined) - n_candidates
    skipped_nul = sum(1 for path in holding_nul if path in blobs and path not in unset and path not in holding_cr)
    return out, others - skipped_nul + len(out)


def _finding(e: Endings) -> Optional[Finding]:
    counts = f"{e.bare_cr} bare CR, {e.crlf} CRLF, {e.lf} LF"
    if e.bare_cr:
        rule, why = RULE_BARE_CR, "a bare CR ends a line for some tools and not others (black rejects the file)"
    elif e.crlf and e.lf:
        rule, why = RULE_MIXED, "mixed line endings"
    elif e.crlf:
        rule, why = RULE_CRLF, "CRLF committed in a text blob (core.autocrlf or a text attribute would have stored LF)"
    else:
        return None
    fix = "convert it to LF and commit it, or mark the path -text in .gitattributes when it must keep its bytes"
    return Finding(e.path, 1, rule, f"{why}; the committed blob has {counts}. {fix}", key=f"{rule}::{e.path}")


def find_committed_line_endings(root: PathLike, *, min_files: int = 1) -> list[Finding]:
    """One finding per committed text file with a bare CR, mixed endings, or CRLF.

    Raises ``CorpusError`` outside a git repository and ``EmptyScanError`` when fewer than *min_files* text files are
    in the index: a gate that reads nothing must not pass."""
    base = Path(root)
    if not base.is_dir():
        raise CorpusError(f"corpus root does not exist: {base}")
    fast = _cr_candidate_endings(base)
    if fast is None:
        endings = index_endings(root, skip_clean=True)
        examined = len(endings)
    else:
        endings, examined = fast
    if examined < min_files:
        raise EmptyScanError(f"only {examined} committed text file(s) under {display_root(root)}; expected at least {min_files}")
    return [f for f in (_finding(e) for e in endings) if f is not None]


def assert_committed_line_endings(root: PathLike, *, baseline_path: Optional[PathLike] = None, refresh: bool = False, min_files: int = 1) -> None:
    """Fail on any finding, or with *baseline_path* on one the (shrink-only) baseline does not accept."""
    found = find_committed_line_endings(root, min_files=min_files)
    guidance = "commit the file with LF line endings (a -text .gitattributes line for a file that must keep other bytes)"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="committed_line_endings", refresh_command="PY_CI_SHARED_REFRESH=committed_line_endings")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} committed file(s) with wrong line endings; {guidance}:\n  " + "\n  ".join(f.render() for f in found))
