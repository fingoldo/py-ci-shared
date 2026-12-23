"""The consumer repo list (``configs/consumers.toml``) and a read-only shallow checkout of it for scheduled jobs.

Usage::

    python -m py_ci_shared._consumers checkout configs/consumers.toml --dest "$RUNNER_TEMP/consumers" \\
        --repos-file "$RUNNER_TEMP/consumers/repos.toml" [--corpus-only]

The token comes from ``CONSUMER_READ_TOKEN``. A private repo without a token is skipped with a GitHub ``::warning::``
annotation (the job stays green but says so loudly; ``--fail-on-skipped-private`` makes it exit 1, which the scheduled consumer-pins job uses); a clone that should work (a public repo, or any repo while a
token is set) and fails is an error, exit 1. The written repos file is the ``[[repo]]`` form
:func:`py_ci_shared.adoption_matrix.load_repo_list` reads.
"""

from __future__ import annotations
from ._core.console import write_text

import argparse
import base64
import logging
import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ._core import CoreError, read_source
from ._core.git import GitError, git_text, run_git
from ._toml_compat import tomllib
from ._core.shared_helpers import toml_quoted as _toml_str

logger = logging.getLogger(__name__)

__all__ = ["TOKEN_ENV", "CheckoutResult", "Consumer", "checkout", "checkout_age", "load_consumers", "main", "not_checked_markdown", "write_repos_file"]

TOKEN_ENV = "CONSUMER_READ_TOKEN"


@dataclass(frozen=True)
class Consumer:
    """One consumer repo: ``repo`` is ``owner/name`` on GitHub, ``branch`` the one its CI runs on."""

    name: str
    repo: str
    branch: str
    private: bool = True
    corpus: bool = False
    #: Workflows (by name) whose tag-push runs ci_health also reads, report only (46-T6). Empty for every consumer but this repo.
    tag_workflows: tuple[str, ...] = ()

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo}.git"


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


@dataclass
class CheckoutResult:
    """What :func:`checkout` did: repos on disk, repos skipped for want of a token, clones that failed."""

    cloned: list[tuple[Consumer, Path]]
    skipped: list[Consumer]
    failed: list[tuple[Consumer, str]]


def load_consumers(path: Path) -> list[Consumer]:
    """The ``[[consumer]]`` tables of *path*; a table without ``name``, ``repo`` or ``branch`` raises ``CoreError``."""
    data = tomllib.loads(read_source(Path(path)))
    out: list[Consumer] = []
    for i, table in enumerate(data.get("consumer", []) or []):
        missing = [k for k in ("name", "repo", "branch") if not table.get(k)]
        if missing:
            raise CoreError(f"{path}: consumer #{i + 1} lacks {missing}")
        if str(table["repo"]).count("/") != 1:
            raise CoreError(f"{path}: consumer {table['name']!r}: repo must be owner/name, got {table['repo']!r}")
        # `name` becomes a directory under the checkout root and `repo` becomes part of a URL and an API path, so neither may carry
        # a separator, a "..", a "?" or a "#": a value such as "../../x" would clone outside the root, "a/b?x" would change the query.
        if not _NAME.fullmatch(str(table["name"])):
            raise CoreError(f"{path}: consumer #{i + 1}: name must be letters, digits, dot, dash or underscore and start with a letter or digit")
        if not _REPO.fullmatch(str(table["repo"])) or {".", ".."} & set(str(table["repo"]).split("/")):
            raise CoreError(f"{path}: consumer {table['name']!r}: repo must be owner/name with letters, digits, dot, dash or underscore only")
        tag_workflows = table.get("tag_workflows", []) or []
        if not isinstance(tag_workflows, list) or not all(isinstance(x, str) for x in tag_workflows):
            raise CoreError(f"{path}: consumer {table['name']!r}: tag_workflows must be a list of workflow names")
        out.append(
            Consumer(
                name=str(table["name"]),
                repo=str(table["repo"]),
                branch=str(table["branch"]),
                private=bool(table.get("private", True)),
                corpus=bool(table.get("corpus", False)),
                tag_workflows=tuple(tag_workflows),
            )
        )
    names = [c.name for c in out]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise CoreError(f"{path}: duplicate consumer names {dupes}")
    return out


def checkout_age(root: Path) -> str:
    """Which commit the checkout at *root* stands on: ``bc6f462 of 2026-11-01, 6518 commits behind origin/master of 2026-12-21``; empty outside git.

    What a tool reads in a sibling clone is as old as that clone. An audit called a repository free of fixes, and its clone was 6,518 commits behind.
    Only the refs that are here are read: nothing is fetched."""

    def ask(*args: str) -> str:
        try:
            proc = run_git(root, *args)
        except GitError as exc:
            logger.debug("git could not say how old a checkout is: %s", type(exc).__name__)
            return ""
        return git_text(proc.stdout).strip() if proc.returncode == 0 else ""

    head = ask("log", "-1", "--format=%h of %cs", "HEAD")
    upstream = ask("symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD") if head else ""
    behind = int(ask("rev-list", "--count", f"HEAD..{upstream}") or 0) if upstream else 0
    if not behind:
        return head
    return f"{head}, {behind} commit{'s' if behind > 1 else ''} behind {upstream} of {ask('log', '-1', '--format=%cs', upstream)}"


def _git_clone(consumer: Consumer, dest: Path, token: Optional[str]) -> Optional[str]:
    """Clone *consumer* shallowly into *dest*; the error text, or None on success. The token never reaches argv.

    Through the ``_core`` git runner: git's own error text is decoded as UTF-8, so on a cp1251 console a non-ASCII
    destination no longer turned "fatal: destination path ... already exists" into a reader-thread
    ``UnicodeDecodeError`` and a bare "git clone exited 128" (audit 2026-10-03 K-13)."""
    extra = {"GIT_TERMINAL_PROMPT": "0"}
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        n = int(os.environ.get("GIT_CONFIG_COUNT", "0") or 0)  # append to, never replace, config passed the same way
        extra.update({"GIT_CONFIG_COUNT": str(n + 1), f"GIT_CONFIG_KEY_{n}": "http.https://github.com/.extraheader"})
        extra[f"GIT_CONFIG_VALUE_{n}"] = f"AUTHORIZATION: basic {basic}"
    args = ["clone", "--quiet", "--depth", "1", "--single-branch", "--branch", consumer.branch, consumer.url, str(dest)]
    try:
        proc = run_git(None, *args, env=extra, timeout=600)
    except GitError as exc:
        logger.debug("git clone of a consumer failed: %s", type(exc).__name__)
        return str(exc)
    if proc.returncode != 0:
        return (git_text(proc.stderr) or git_text(proc.stdout)).strip() or f"git clone exited {proc.returncode}"
    return None


def checkout(
    consumers: Sequence[Consumer],
    dest: Path,
    *,
    token: Optional[str],
    clone: Optional[Callable[[Consumer, Path, Optional[str]], Optional[str]]] = None,
) -> CheckoutResult:
    """Clone every consumer under ``dest/<name>``; skip private ones when *token* is empty (see the module doc)."""
    run = clone if clone is not None else _git_clone
    result = CheckoutResult([], [], [])
    dest.mkdir(parents=True, exist_ok=True)
    for consumer in consumers:
        if consumer.private and not token:
            result.skipped.append(consumer)
            continue
        target = dest / consumer.name
        if target.resolve().parent != dest.resolve():  # load_consumers already rejects such names; this guards a hand-built Consumer
            result.failed.append((consumer, f"refusing to clone outside {dest}: {consumer.name!r}"))
            continue
        error = run(consumer, target, token or None)
        if error is None:
            result.cloned.append((consumer, target))
        else:
            result.failed.append((consumer, error))
    return result


def write_repos_file(path: Path, cloned: Sequence[tuple[Consumer, Path]], skipped: Sequence[Consumer] = ()) -> None:
    """Write the ``[[repo]]`` list (absolute paths) that ``adoption_matrix --repos-file`` and ``corpus_drift`` read.

    The consumers skipped for want of a token go in ``[[skipped]]`` tables, which those readers ignore; ``not-checked`` renders them (47-F9)."""
    lines = []
    for consumer, root in cloned:
        lines += ["[[repo]]", f"name = {_toml_str(consumer.name)}", f"path = {_toml_str(root.resolve().as_posix())}", ""]
    for consumer in skipped:
        lines += ["[[skipped]]", f"name = {_toml_str(consumer.name)}", f"repo = {_toml_str(consumer.repo)}", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes("\n".join(lines).encode("utf-8"))


def not_checked_markdown(repos_file: Path) -> str:
    """A markdown table of the consumers a checkout skipped, or an empty string when it skipped none."""
    skipped = tomllib.loads(repos_file.read_text(encoding="utf-8")).get("skipped", [])
    if not skipped:
        return ""
    rows = "\n".join(f"| {entry['name']} | {entry['repo']} | private, {TOKEN_ENV} not set |" for entry in skipped)
    return f"\n## Not checked\n\n| consumer | repo | reason |\n|---|---|---|\n{rows}\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``checkout``: clone the listed consumers; 1 when a clone that should work failed or nothing was cloned."""
    parser = argparse.ArgumentParser(prog="python -m py_ci_shared._consumers", description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("checkout", help="shallow-clone the consumers of a consumers.toml")
    p.add_argument("config", help="consumers.toml")
    p.add_argument("--dest", required=True, help="directory the repos are cloned into")
    p.add_argument("--repos-file", required=True, help="write the [[repo]] list of the cloned repos here")
    p.add_argument("--corpus-only", action="store_true", help="only the consumers marked corpus = true")
    p.add_argument(
        "--only", action="append", default=[], metavar="NAME", help="only the consumer with this name (repeatable): one matrix shard clones one repo"
    )
    q_names = sub.add_parser("corpus-names", help="print the JSON list of the consumer names marked corpus = true (the matrix of the nightly drift job)")
    q_names.add_argument("config", help="consumers.toml")
    q = sub.add_parser("not-checked", help="print the markdown table of the consumers a checkout skipped")
    q.add_argument("repos_file", help="the --repos-file a checkout wrote")
    p.add_argument(
        "--fail-on-skipped-private",
        action="store_true",
        help="exit 1 when a private consumer was skipped for want of a token (an expired token then turns the scheduled job red instead of silently checking only the public repos)",
    )
    args = parser.parse_args(argv)
    if args.command == "not-checked":
        write_text(not_checked_markdown(Path(args.repos_file)))
        return 0
    consumers = load_consumers(Path(args.config))
    if args.command == "corpus-names":
        write_text(json.dumps([c.name for c in consumers if c.corpus]) + "\n")
        return 0
    if args.corpus_only:
        consumers = [c for c in consumers if c.corpus]
    if getattr(args, "only", None):
        consumers = [c for c in consumers if c.name in args.only]
    token = os.environ.get(TOKEN_ENV, "").strip() or None
    result = checkout(consumers, Path(args.dest), token=token)
    for consumer in result.skipped:
        write_text(f"::warning title=consumer skipped::{consumer.repo} is private and {TOKEN_ENV} is not set; it was NOT checked\n")
    for consumer, error in result.failed:
        write_text(f"::error title=consumer checkout failed::{consumer.repo}@{consumer.branch}: {error.splitlines()[0] if error else ''}\n")
    write_repos_file(Path(args.repos_file), result.cloned, result.skipped)
    write_text(f"cloned {len(result.cloned)}, skipped {len(result.skipped)} (no token), failed {len(result.failed)}\n")
    if result.failed:
        return 1
    if args.fail_on_skipped_private and result.skipped:
        write_text(
            err=True,
            text=f"_consumers: {len(result.skipped)} private consumer(s) were not checked ({TOKEN_ENV} missing or empty): {', '.join(c.name for c in result.skipped)}\n",
        )
        return 1
    if not result.cloned:
        write_text(err=True, text="_consumers: nothing was cloned, so nothing would be checked\n")
        return 1
    return 0


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
