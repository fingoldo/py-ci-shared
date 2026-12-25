"""An append-only data file may gain rows, never lose them: no first-parent commit may shrink one (audit 50-T12).

autopsia commit ``62721781`` overwrote a 2849-row ``article_verdicts_checkpoint.jsonl.gz`` with a stale 1542-row copy
from another session, in one plain commit (paid LLM answers, lost). ``merge_gz_jsonl_union --verify`` compares a MERGE
with its two parents and cannot see a plain commit; this gate walks the first-parent history of a revision and compares
every changed append-only file with its first parent.

A row is a line; for ``.gz`` the lines after gunzip. A commit whose message carries the trailer
``Append-Only-Shrink: <reason>`` (non-empty) waives its shrinks. A file deleted on the chain counts as shrunk to 0 rows,
and a ``.gz`` that cannot be decompressed in a commit is reported (its rows cannot be compared).

A shallow clone (``actions/checkout`` makes one unless it gets ``fetch-depth: 0``) has no parents to compare with, so it is an error unless
*max_commits* is covered by the history that is there. A path passed by the caller that no commit ever touched is an error too.

Git runs only through ``_core.git``. Blobs are read in one ``cat-file --batch`` per commit.
"""

from __future__ import annotations

import gzip
from collections.abc import Sequence
from pathlib import Path
from typing import Optional, Union

from ._core import EmptyScanError, Finding
from ._core.git import GitError, git_output, git_text, read_blobs, run_git
from .commit_metadata import parse_trailers, read_commits

__all__ = ["DEFAULT_PATHS", "RULE", "TRAILER", "assert_append_only_log_shrink", "find_append_only_log_shrinks"]

RULE = "append-only-log-shrink"
TRAILER = "Append-Only-Shrink"
DEFAULT_PATHS: tuple[str, ...] = ("*.jsonl", "*.jsonl.gz")

PathLike = Union[str, Path]


def _rows(data: bytes, path: str) -> Optional[int]:
    """Lines of *data* (gunzipped for ``.gz``), or None when a gzip stream does not decompress."""
    if path.endswith(".gz"):
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError, ValueError):  # best-effort: the caller reports an unreadable side as a finding, never as a pass
            return None
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _commits(repo: Path, rev: str, paths: Sequence[str], max_commits: Optional[int]) -> list[tuple[str, str]]:
    """``(commit, first parent)`` for every first-parent commit that changes a path in *paths*, newest first."""
    args = ["log", "--first-parent", "--format=%H %P"]
    if max_commits is not None:
        args.append(f"--max-count={max_commits}")
    out = git_output(repo, *args, rev, "--", *paths)
    pairs: list[tuple[str, str]] = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            pairs.append((parts[0], parts[1]))
    return pairs


def _changed(repo: Path, parent: str, commit: str, paths: Sequence[str]) -> list[str]:
    out = git_text(run_git(repo, "diff", "--name-only", "--no-renames", "-z", parent, commit, "--", *paths, check=True).stdout)
    return [name for name in out.split("\0") if name]


def _waived(repo: Path, commit: str) -> bool:
    for c in read_commits(repo, f"{commit}^!"):
        if any(key.lower() == TRAILER.lower() and value.strip() for key, value in parse_trailers(c.message)):
            return True
    return False


def _subject(repo: Path, commit: str) -> str:
    for c in read_commits(repo, f"{commit}^!"):
        return c.message.strip().split("\n", 1)[0][:80]
    return ""


def _check_history(repo: Path, rev: str, paths: Sequence[str], *, covered: bool) -> None:
    """Raise when the history cannot answer: cut off by a shallow clone (unless *covered*), or without any commit for a path the caller asked for."""
    if not covered and git_output(repo, "rev-parse", "--is-shallow-repository").strip() == "true":
        raise GitError(
            f"{RULE}: this is a shallow clone, so the first commit in it has no parent to compare with. Fetch the whole history "
            "(actions/checkout: `fetch-depth: 0`), or pass a max_commits that the clone covers"
        )
    unknown = [path for path in paths if path not in DEFAULT_PATHS and not git_output(repo, "log", "--max-count=1", "--format=%H", rev, "--", path).strip()]
    if unknown:
        raise EmptyScanError(f"{RULE}: no commit of {rev} ever touched {', '.join(unknown)}; the gate would check nothing there. Correct or remove the path")


def find_append_only_log_shrinks(
    repo_root: PathLike, *, rev: str = "HEAD", paths: Sequence[str] = DEFAULT_PATHS, max_commits: Optional[int] = None
) -> list[Finding]:
    """Every first-parent commit of *rev* that leaves a file matching *paths* with fewer rows than its first parent.

    Raises ``CoreError`` when *rev* does not resolve, when a shallow clone hides older commits, and when a path other than the defaults matches nothing:
    none of them is a clean history."""
    repo = Path(repo_root)
    commits = _commits(repo, rev, paths, max_commits)
    _check_history(repo, rev, paths, covered=max_commits is not None and len(commits) == max_commits)
    out: list[Finding] = []
    for commit, parent in commits:
        names = _changed(repo, parent, commit, paths)
        if not names:
            continue
        blobs = read_blobs(repo, [f"{parent}:{name}" for name in names] + [f"{commit}:{name}" for name in names])
        before, after = blobs[: len(names)], blobs[len(names) :]
        for name, old, new in zip(names, before, after):
            if old is None:
                continue
            rows_old = _rows(old, name)
            if rows_old is None:
                out.append(Finding(name, 1, RULE, f"{name} cannot be read (not gzip) in commit {commit[:12]}; its rows cannot be compared"))
                continue
            rows_new = 0 if new is None else _rows(new, name)
            if rows_new is None:
                out.append(Finding(name, 1, RULE, f"{name} cannot be read (not gzip) in commit {commit[:12]}; its rows cannot be compared"))
                continue
            if rows_new >= rows_old or _waived(repo, commit):
                continue
            out.append(
                Finding(
                    name,
                    1,
                    RULE,
                    f"{name} shrank from {rows_old} to {rows_new} rows in commit '{_subject(repo, commit)}'; append-only data must not lose rows "
                    f"(waive with a `{TRAILER}: <reason>` trailer in the commit message)",
                )
            )
    return out


def assert_append_only_log_shrink(repo_root: PathLike, *, rev: str = "HEAD", paths: Sequence[str] = DEFAULT_PATHS, max_commits: Optional[int] = None) -> None:
    """Fail on any shrink :func:`find_append_only_log_shrinks` reports."""
    found = find_append_only_log_shrinks(repo_root, rev=rev, paths=paths, max_commits=max_commits)
    if found:
        raise AssertionError(f"{len(found)} append-only file shrink(s) in the history of {rev}:\n  " + "\n  ".join(f.render() for f in found))
