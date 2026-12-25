"""Merge ``origin/<branch>`` into the checked-out commit and push it to that branch, repeating while the remote moves under the push.

WHY. A shared branch is pushed to by several sessions at once, and the pre-push hooks take minutes, so a plain ``git push`` is rejected as
non-fast-forward more often than not. Each attempt: fetch, merge what arrived (committing the merge, retrying the hook that rewrites line
endings), push. Nothing is reset, stashed or forced: a merge conflict stops the loop for a human.

Exit codes: 0 pushed, 1 gave up after the attempts, 2 no ``origin/<branch>`` (or a detached HEAD), 3 merge conflict, 4 a pre-push hook failed
(its findings are printed), 5 a merge that could not be completed, 6 the interpreter has no ``host_gate_lock`` package and
``PY_CI_SHARED_DIR`` could not install it.

Usage::

    python -m py_ci_shared.sync_and_push [--branch NAME] [--max-attempts N] [--log-dir DIR]

The branch defaults to the checked-out one. With ``--branch`` what is pushed is still the checked-out commit (``HEAD:<branch>``): that is how a worktree
on a branch of its own lands its commits on ``master``, and the run says so before it pushes. The log of each attempt goes to
``<log-dir>/sync_and_push_<attempt>_*.log``; without ``--log-dir`` that is a fresh directory the run prints with its findings.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess  # nosec B404 - pip and an import probe with a fixed argv, no shell
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Optional

from ._core.errors import CoreError
from ._core.git import git_text, run_git

__all__ = ["EXIT_CONFLICT", "EXIT_ENVIRONMENT", "EXIT_GAVE_UP", "EXIT_HOOK_FAILED", "EXIT_MERGE_FAILED", "EXIT_NO_REMOTE", "EXIT_OK", "main", "sync_and_push"]

EXIT_OK = 0
EXIT_GAVE_UP = 1
EXIT_NO_REMOTE = 2
EXIT_CONFLICT = 3
EXIT_HOOK_FAILED = 4
EXIT_MERGE_FAILED = 5
EXIT_ENVIRONMENT = 6
ENV_CHECKOUT = "PY_CI_SHARED_DIR"
COMMIT_TRIES = 3
FETCH_RETRY_S = 5.0
FETCH_TIMEOUT_S = 300.0
#: git prints localized text under other locales, and the retry decisions below match the English messages.
_ENV = {"LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"}
#: git's own line about a ref that moved: `` ! [rejected] HEAD -> master (fetch first)``, or the remote losing a race for the ref lock. The words alone
#: also occur in a hook's output (a test named ``..._is_rejected``), and a protected branch refuses every retry the same way.
_REMOTE_MOVED = re.compile(r"^\s*! \[(?:rejected\]|remote rejected\].*\([^)]*(?:\block|incorrect old value))", re.MULTILINE)
_FAILED_HOOK = re.compile(r"^(?P<name>.*?)\.*Failed$", re.MULTILINE)
_LINE_ENDING_HOOK = "mixed line ending"
_LOCK_MISSING = re.compile(r"No module named ['\"]?(?:py_ci_shared\.)?host_gate_lock")
_FINDINGS = re.compile(r"Failed$|error:|: error|FAIL|unused|Unused")


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _git(repo: Path, *args: str, timeout: Optional[float] = 600.0, stdin: Optional[bytes] = None) -> tuple[int, str]:
    """``(exit code, combined output)`` of a git command; a missing git or a timeout is a failed command, reported in the output."""
    try:
        proc = run_git(repo, *args, timeout=timeout, stdin=stdin, env=_ENV)
    except CoreError as exc:
        return 1, str(exc)
    return proc.returncode, git_text(proc.stdout) + git_text(proc.stderr)


def _current_branch(repo: Path) -> Optional[str]:
    code, out = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    name = out.strip()
    return name if code == 0 and name and name != "HEAD" else None


def _ahead_behind(repo: Path, branch: str) -> Optional[tuple[int, int]]:
    code, out = _git(repo, "rev-list", "--left-right", "--count", f"HEAD...origin/{branch}")
    parts = out.split()
    if code != 0 or len(parts) != 2:
        return None
    return int(parts[0]), int(parts[1])


def _conflicted_paths(repo: Path) -> list[str]:
    return [path for path in _git(repo, "diff", "--name-only", "-z", "--diff-filter=U")[1].split("\0") if path]


def _merge_in_progress(repo: Path) -> bool:
    code, out = _git(repo, "rev-parse", "--git-dir")
    git_dir = Path(out.strip())
    return code == 0 and (git_dir if git_dir.is_absolute() else repo / git_dir).joinpath("MERGE_HEAD").exists()


def _restage_merge(repo: Path) -> None:
    """Re-stage only the paths the merge already staged (a hook may have rewritten them): ``git add -u`` would also stage another
    session's half-finished edits in a shared working tree and push them inside the merge commit."""
    try:
        staged = run_git(repo, "diff", "--cached", "--name-only", "-z", "--diff-filter=d", env=_ENV).stdout  # git add knows no file that the merge deletes
    except CoreError as exc:
        _say(f"could not list the staged paths: {exc}")
        return
    if staged:  # by stdin: the names of a large merge do not fit into one command line
        code, out = _git(repo, "--literal-pathspecs", "add", "--pathspec-from-file=-", "--pathspec-file-nul", stdin=staged)
        if code != 0:
            _say(f"could not stage what a hook changed in the merge: {out.strip()[:300]}")


def _commit_merge(repo: Path, log: Path) -> bool:
    """Commit the merge, retrying the hooks that rewrite files and fail once. True when the merge is committed."""
    last = ""
    for _ in range(COMMIT_TRIES):
        _restage_merge(repo)
        code, last = _git(repo, "commit", "--no-edit")
        log.write_text(last, encoding="utf-8")
        if code == 0 and not _merge_in_progress(repo):
            return True
    findings = [line for line in last.splitlines() if re.search(r"Failed$|error:", line)][:20]
    _say(f"could not commit the merge after {COMMIT_TRIES} tries (last log: {log}):")
    for line in findings:
        _say(line)
    return False


def _merge_remote(repo: Path, branch: str, logdir: Path, attempt: int) -> int:
    """Merge ``origin/<branch>``; ``EXIT_OK`` when the merge is committed, else the exit code to stop with."""
    merge_log = logdir / f"sync_and_push_{attempt}_merge.log"
    code, out = _git(repo, "merge", f"origin/{branch}", "-m", f"Merge origin/{branch}")
    merge_log.write_text(out, encoding="utf-8")
    conflicts = _conflicted_paths(repo)
    if conflicts:
        _say("CONFLICT in:")
        for path in conflicts:
            _say(path)
        return EXIT_CONFLICT
    pending = _merge_in_progress(repo)
    if code != 0 and not pending:
        _say(f"merge failed without a conflict (log: {merge_log}):")
        for line in out.splitlines()[:20]:
            _say(line)
        return EXIT_MERGE_FAILED
    if pending and not _commit_merge(repo, logdir / f"sync_and_push_{attempt}_commit.log"):
        return EXIT_MERGE_FAILED
    return EXIT_OK


def _only_line_ending_hook_failed(log_text: str) -> bool:
    failed = [m.group("name").strip() for m in _FAILED_HOOK.finditer(log_text)]
    return bool(failed) and all(name.startswith(_LINE_ENDING_HOOK) for name in failed)


def _push(repo: Path, branch: str, logdir: Path, attempt: int) -> Optional[int]:
    """Push once. The exit code when the loop is over, None to try again."""
    push_log = logdir / f"sync_and_push_{attempt}_push.log"
    code, out = _git(repo, "push", "origin", f"HEAD:{branch}", timeout=None)
    push_log.write_text(out, encoding="utf-8")
    _say(f"push exit {code}")
    if code == 0:
        _say(_git(repo, "log", "--oneline", "-1")[1].strip())
        return EXIT_OK
    return _after_failed_push(repo, out, push_log)


def _after_failed_push(repo: Path, out: str, push_log: Path) -> Optional[int]:
    """Decide from a failed push's output: None to try again, otherwise the exit code that stops the loop."""
    if _REMOTE_MOVED.search(out):
        _say("remote moved under the push; retrying")
        return None
    if _only_line_ending_hook_failed(out):
        # The push takes the commit, and the fix lies in the working tree: every other try would fail in the same way.
        fixed = [path for path in _git(repo, "diff", "--name-only", "-z")[1].split("\0") if path]
        _say(f"the line-ending hook rewrote files that are committed ({', '.join(fixed[:20]) or 'see `git status`'}): commit the fix, then push again")
        return EXIT_HOOK_FAILED
    if _LOCK_MISSING.search(out):
        return _repair_or_stop()
    _say(f"pre-push hook failed; findings (full log: {push_log}):")
    for line in [ln for ln in out.splitlines() if _FINDINGS.search(ln)][:40]:
        _say(line)
    return EXIT_HOOK_FAILED


def _repair_install() -> bool:
    """Install the standalone ``host-gate-lock`` package, editable, from the checkout ``PY_CI_SHARED_DIR`` names. True when it imports afterwards.

    The hooks run ``python -m host_gate_lock``; a machine that never installed it, or a clean interpreter, fails every hook behind the lock with
    "No module named". The package in the checkout is the one place that always has it.
    """
    checkout = os.environ.get(ENV_CHECKOUT, "").strip()
    package = Path(checkout) / "packages" / "host_gate_lock" if checkout else None
    if package is None or not (package / "pyproject.toml").is_file():
        return False
    pip = subprocess.run([sys.executable, "-m", "pip", "install", "-e", str(package), "--no-deps", "-q"], capture_output=True, check=False, timeout=900)  # nosec B603
    if pip.returncode != 0:
        _say(f"pip install -e {package} failed: {pip.stderr.decode('utf-8', 'replace').strip()[-300:]}")
        return False
    probe = subprocess.run([sys.executable, "-c", "import host_gate_lock"], capture_output=True, check=False, timeout=120)  # nosec B603
    return probe.returncode == 0


def _repair_or_stop() -> Optional[int]:
    _say("the interpreter has no host_gate_lock package; reinstalling it from the py-ci-shared checkout")
    if _repair_install():
        _say("reinstalled; retrying")
        return None
    _say(f"could not repair it: set {ENV_CHECKOUT} to a py-ci-shared checkout, or run `python -m pip install -e <checkout>/packages/host_gate_lock`, then push again")
    return EXIT_ENVIRONMENT


def _attempt(repo: Path, branch: str, logdir: Path, attempt: int) -> Optional[int]:
    """One fetch, merge and push. The exit code when the loop is over, None to try again."""
    code, out = _git(repo, "fetch", "origin", branch, "-q", timeout=FETCH_TIMEOUT_S)
    if code != 0:
        _say(f"fetch failed on attempt {attempt}: {out.strip()[:200]}")
        time.sleep(FETCH_RETRY_S)
        return None
    counts = _ahead_behind(repo, branch)
    if counts is None:
        _say(f"no origin/{branch} to compare with")
        return EXIT_NO_REMOTE
    ahead, behind = counts
    _say(f"attempt {attempt}: ahead={ahead} behind={behind}")
    if behind:
        merged = _merge_remote(repo, branch, logdir, attempt)
        if merged != EXIT_OK:
            return merged
    return _push(repo, branch, logdir, attempt)


def sync_and_push(repo: Path, branch: Optional[str] = None, max_attempts: int = 6, logdir: Optional[Path] = None) -> int:
    """Sync *branch* (default: the checked-out one) with ``origin`` and push it; returns the exit code described in the module doc."""
    current = _current_branch(repo)
    name = branch or current
    if name is None:
        _say("detached HEAD: pass --branch")
        return EXIT_NO_REMOTE
    if name != current:
        _say(f"pushing the commit checked out here ({current or 'detached HEAD'}) to origin/{name}")
    directory = logdir or Path(tempfile.mkdtemp(prefix="sync_and_push_"))
    directory.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, max_attempts + 1):
        result = _attempt(repo, name, directory, attempt)
        if result is not None:
            return result
    _say(f"gave up after {max_attempts} attempts")
    return EXIT_GAVE_UP


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command line entry: syncs and pushes the repository the command runs in."""
    parser = argparse.ArgumentParser(prog="py_ci_shared.sync_and_push", description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--branch", default=None, help="the branch of origin that the checked-out commit is merged with and pushed to (default: the checked-out branch)")
    parser.add_argument("--max-attempts", type=int, default=6, help="fetch, merge and push this many times at most (default 6)")
    parser.add_argument("--log-dir", type=Path, default=None, help="where the per-attempt logs go (default: a fresh private directory)")
    args = parser.parse_args(argv)
    try:
        top = Path(git_text(run_git(None, "rev-parse", "--show-toplevel", env=_ENV, check=True).stdout).strip())
    except CoreError as exc:
        _say(f"git does not say which repository this is: {exc}")
        return EXIT_NO_REMOTE
    return sync_and_push(top, args.branch, args.max_attempts, args.log_dir)


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
