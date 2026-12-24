#!/usr/bin/env python
"""Drop-in ``pre-commit`` replacement that keeps every unstaged change of a checkout that several git sessions share.

Before its hooks run, ``pre-commit`` takes the unstaged changes out of the working tree, so that the hooks see only what is staged, and afterwards it
puts them back: a patch file in its cache, ``git checkout -- .``, the hooks, ``git apply`` (``pre_commit.staged_files_only``). With parallel agents or
several terminals in one checkout that loses work:

* Another session saves a file while the hooks run. A patch that does not apply is answered with ``git checkout -- .`` and a second try, which drops
  every such edit, also in files the patch never touches, and says only "Rolling back fixes".
* Another session saves a file in the moment in which it is taken out or put back. The checkout or the patch writes over it.
* Another session commits or stages a file that has unstaged changes. The second try fails too, nothing catches the error, and every unstaged change of
  the checkout stays out of the working tree. A ``git push`` whose hooks passed fails with it.
* A program holds a changed file open (Windows), so the checkout stops half way. The result is the same.
* The run is killed, by the timeout of a tool for example. The result is the same, and nothing says so.
* A directory of untracked files stands where a tracked file was, or an untracked file or link where a tracked directory was. The checkout deletes it.

This module replaces that step (``_unstaged_changes_cleared``), and it writes over nothing. A changed file is moved to ``.git/safe-precommit-unrestored/``,
and its index version is put where nothing stands any more. Each of the two is one step for the file system: what another session saves comes before the
move and goes along, or it comes after it and is seen. The way back is the same:

* A file that nobody touched while the hooks ran is moved back. It is the same file, with its bytes, line endings, mode and time.
* In a file that was changed meanwhile both changes are kept, by a three-way merge. Where they overlap, the unstaged version from before is put back, as
  ``pre-commit`` does with the fix of a hook, and the version it replaces is kept in that directory and named in a warning.
* A change that fits nothing any more stays out. The complete files, and a patch with their changes, are kept in that directory, and a banner prints the
  command that puts them back: ``safe-precommit --restore <patch>``. It merges them into what is there then, writes conflict markers where both changed the
  same lines, and leaves the index alone.
* The directory holds a patch with all the changes from before the first file is moved until everything is back. After a run that was killed, every
  following run prints the banner, until the changes are back or the patch is deleted. Ctrl+C waits until the changes are back.
* While one run has unstaged changes out, a second one in the same checkout waits for it, for 60 s at most, and says which files it holds. ``git commit -a``
  and ``git commit <paths>`` read the working tree before their hooks start: when changes they ask for were out at that moment, the commit is refused.
* A run that goes on after these 60 s still moves no file while the other one does.

The commit or the push then goes on as its hooks decided, except in two cases. When the unstaged changes cannot be taken out, no hook has run: whatever
was taken out is put back and the run fails. And when a change could not be put back because HEAD or the index moved, a commit fails with the reason: git
refuses it anyway after another session's commit (``cannot lock ref 'HEAD'``), and after another session's ``git add`` it would contain a file that no hook
checked. As long as nothing conflicts, git itself adds to a commit whatever another session stages during its hooks, with or without this module.

Usage
-----
Either invoke directly instead of ``pre-commit``::

    safe-precommit run --hook-stage pre-commit
    python -m py_ci_shared.safe_precommit run --hook-stage pre-commit

or (recommended, fully automatic) point the generated git hooks at this module -- see ``py_ci_shared.install_safe_hook``, which rewrites the files under
``.git/hooks`` to invoke ``python -m py_ci_shared.safe_precommit hook-impl ...`` instead of ``python -mpre_commit hook-impl ...``, so plain ``git commit`` and
``git push`` get this behavior with no one needing to remember a wrapper command.

Version coupling: only the module attribute ``pre_commit.staged_files_only._unstaged_changes_cleared`` is replaced, and only a handful of names of that module
are used. ``_verify_patch_target()`` checks that they exist; if one does not, a warning says so and ``pre-commit`` runs unchanged.
"""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import logging
import os
import re
import sys
from collections.abc import Callable, Collection, Generator
from pathlib import Path
from types import ModuleType

from ._core.command_line import usage_error
from ._core.console import write_text
from ._core.file_lock import file_lock
from ._core.rewrite import delete_file
from ._unstaged_files import LAST, RESTORE, RUNNING, Patch, Stash, file_names, has_ended, pid_of, print_banner, run_git, write_down

__all__ = ["UNRESTORED_DIR", "main", "patch_stash_restore"]

logger = logging.getLogger(__name__)

#: Options of ``git commit`` whose value is the next word.
_WITH_VALUE = re.compile(r"-[A-Za-z]*[mFCct]|--(?:message|file|author|date|template|trailer|cleanup|fixup|squash|reuse-message|reedit-message)")

#: Where unstaged changes that are not in the working tree are kept, relative to the repository's git dir.
UNRESTORED_DIR = "safe-precommit-unrestored"

#: How long a run waits for another one that has unstaged changes out of the same checkout.
_WAIT_S = 60.0

#: Names the checkout whose changes are out, for a run that one of the hooks starts.
_AT_WORK = "_PY_CI_SAFE_PRECOMMIT_AT_WORK"

_REQUIRED_ATTRIBUTES = ("cmd_output", "cmd_output_b", "CalledProcessError", "FatalError", "logger")


# -- other runs in the same checkout ------------------------------------------------------------------------------------------


def _report_stopped_runs(sfo: ModuleType, folder: Path) -> None:
    """Name the unstaged changes that a killed run left out of the working tree; a patch whose changes are all back is deleted."""
    for unfinished in folder.glob("new-*"):
        if has_ended(unfinished):
            delete_file(unfinished)
    for copy in sorted(folder.glob(f"{RUNNING}*")):
        if not has_ended(copy):
            continue
        try:
            stash, missing = Stash.of_an_ended_run(sfo, copy, folder)
        except (OSError, sfo.FatalError) as exc:
            sfo.logger.warning("%s holds unstaged changes of a run that was stopped, and it cannot be read: %s", copy, exc)
            continue
        if not missing and not stash.unclear:
            stash.restore([])  # which removes the rest of that run
            continue
        ending = "This is printed until they are back. If nobody needs them any more, delete that patch.\n"
        print_banner("A RUN THAT WAS STOPPED LEFT UNSTAGED CHANGES OUT of the working tree.", missing + stash.unclear, copy, stash.files, ending)


def _some(names: Collection[str]) -> str:
    """The first ten of *names*, and how many more there are."""
    return ", ".join(list(names)[:10]) + (f" and {len(names) - 10} more files" if len(names) > 10 else "")


def _holds(sfo: ModuleType, folder: Path) -> "tuple[list[int], dict[str, str]]":
    """The runs that are at work in this checkout, and the files whose unstaged changes they have out, each with the tree that has its index version."""
    pids: list[int] = []
    away: dict[str, str] = {}
    for copy in sorted(folder.glob(f"{RUNNING}*")):
        pid = pid_of(copy)
        if pid is None or has_ended(copy):
            continue
        try:
            patch = Patch(sfo, str(copy))
        except (OSError, sfo.FatalError) as exc:  # it has just ended, and its patch is gone
            logger.debug("%s: %s", copy, exc)
            continue
        pids.append(pid)
        away.update(dict.fromkeys(patch.parts, patch.tree))
    return pids, away


@contextlib.contextmanager
def _turn(sfo: ModuleType, folder: Path) -> "Generator[dict[str, str]]":
    """Wait until no other run has unstaged changes out of this checkout. Yields what one had out when this run began, like :func:`_holds`."""
    away: dict[str, str] = {}
    if os.environ.get(_AT_WORK) == str(folder):  # one of that run's own hooks started this one, and it would wait for itself
        yield away
        return

    def waiting() -> None:
        pids, out = _holds(sfo, folder)
        away.update(out)
        who = f"another run (pid {', '.join(map(str, pids))})" if pids else "another run"
        what = f" and has the unstaged changes of {_some(out)} out of the working tree; a commit made now does not contain them" if out else ""
        sfo.logger.warning("%s is at work in this checkout%s. Waiting for it, %g s at most.", who, what, _WAIT_S)

    with file_lock(folder.with_name("safe-precommit.lock"), _WAIT_S, waiting) as alone:
        if not alone:
            sfo.logger.warning("It is still at work. This run goes on beside it, so files may change under its hooks.")
        os.environ[_AT_WORK] = str(folder)
        try:
            yield away
        finally:
            os.environ.pop(_AT_WORK, None)


# -- the step of pre-commit ---------------------------------------------------------------------------------------------------


def _head(sfo: ModuleType) -> str:
    """The commit HEAD names; empty before the first one."""
    code, output, _ = run_git(sfo, "rev-parse", "--verify", "--quiet", "HEAD")
    return output.decode("utf-8", "replace").strip() if code == 0 else ""


def _moved(sfo: ModuleType, head: str, tree: str) -> str:
    """Why the commit that is being made is not the one its hooks checked any more; empty when it still is."""
    now = _head(sfo)
    if now != head:
        return (
            f"another session moved HEAD from {head[:10] or 'nothing'} to {now[:10] or 'nothing'} while the hooks ran, so git refuses this commit. "
            "Look at `git status`, then commit again."
        )
    code, output, _ = run_git(sfo, "write-tree")
    if code != 0 or output.decode("utf-8", "replace").strip() != tree:
        return (
            "the index was changed while the hooks ran, so this commit would contain changes that no hook checked. "
            "Look at `git diff --cached`, then commit again."
        )
    return ""


def _unstaged(sfo: ModuleType) -> "tuple[str, bytes]":
    """The index as a tree, and the unstaged changes as a patch, empty when there are none."""
    tree = sfo.cmd_output("git", "write-tree")[1].strip()
    diff_cmd = ("git", "diff-index", "--ignore-submodules", "--binary", "--exit-code", "--no-color", "--no-ext-diff", tree, "--")
    retcode, changes, complaint = sfo.cmd_output_b(*diff_cmd, check=False)
    if retcode not in (0, 1):  # pragma: win32 no cover
        e = sfo.CalledProcessError(retcode, diff_cmd, b"", complaint)
        raise sfo.FatalError(f"pre-commit failed to diff -- perhaps due to permissions?\n\n{e}")
    return tree, changes if retcode == 1 and changes.strip() else b""  # git does not always show a difference that is only in the line endings


def _given_back_since(folder: Path, index: Path) -> dict[str, str]:
    """What the last run had out, like :func:`_holds`, when it was put back after git wrote *index*: that commit may have been made without it."""
    note = folder.with_name(LAST)
    try:
        if note.stat().st_mtime_ns <= index.stat().st_mtime_ns:
            return {}
        tree, *names = note.read_bytes().split(b"\0")
    except OSError as exc:
        logger.debug("no word of an earlier run: %s", exc)
        return {}
    return dict.fromkeys(map(os.fsdecode, names), tree.decode("ascii", "replace"))


def _command_line(pid: int) -> list[str]:
    """The arguments behind ``commit`` in the command line of the git process *pid*; empty when it cannot be read."""
    try:
        import psutil
    except ImportError as exc:
        logger.debug("%s", exc)
        return []
    try:
        words = psutil.Process(pid).cmdline()
    except (psutil.Error, OSError) as exc:
        logger.debug("the command line of git cannot be read: %s", exc)
        return []
    return words[words.index("commit") + 1 :] if "commit" in words else []


def _asked_for(names: Collection[str], words: list[str]) -> "list[str] | None":
    """Which of *names* a ``git commit`` with the arguments *words* takes from the working tree. None when the arguments do not say it."""
    top = os.getcwd()
    paths = {name: os.path.normcase(os.path.normpath(os.path.join(top, name))) for name in names}
    found: dict[str, None] = {}
    value = False
    for word in words:
        if value or not word:  # the message, the author and the like
            value = False
        elif word.startswith((":", "--pathspec-from-file")):
            return None
        elif word.startswith("-"):
            value = _WITH_VALUE.fullmatch(word) is not None
        else:
            asked = os.path.normcase(os.path.normpath(os.path.join(top, os.environ.get("GIT_PREFIX", ""), word)))
            for name, path in paths.items():
                if path == asked or path.startswith(asked + os.sep) or fnmatch.fnmatchcase(path, asked):
                    found[name] = None
    return list(found) if words else None


def _refuse_a_commit_without(sfo: ModuleType, folder: Path, away: dict[str, str]) -> None:
    """End a commit that lacks changes in *away* although it was asked for them. Git reads the working tree before the hooks start: for ``git commit -a`` into
    ``index.lock``, for ``git commit <paths>`` into ``next-index-<pid>.lock``."""
    index = Path(os.environ.get("GIT_INDEX_FILE", ""))
    by_path = re.fullmatch(r"next-index-(\d+)\.lock", index.name)
    if index.name != "index.lock" and not by_path:
        return
    away = {**_given_back_since(folder, index), **away}
    lacking: list[str] = []
    for tree in dict.fromkeys(away.values()):
        code, output, _ = run_git(sfo, "diff-index", "--cached", "--name-only", "-z", "--no-ext-diff", tree, "--")
        changed = file_names(output) if code == 0 else []
        lacking += [name for name, its_tree in away.items() if its_tree == tree and name not in changed]
    if lacking and by_path:
        asked = _asked_for(lacking, _command_line(int(by_path.group(1))))
        if asked is None:
            sfo.logger.warning("The unstaged changes of %s were out when git read the working tree. If this commit names one, it lacks them.", _some(lacking))
        lacking = asked or []
    if lacking:
        raise sfo.FatalError(
            f"git read the working tree for this commit while another run had the unstaged changes of {_some(lacking)} out of it, so the commit would not "
            "contain them. Commit again when that run is done."
        )


def _patched_unstaged_changes_cleared(sfo: ModuleType, committing: bool = False) -> Callable[[str], contextlib.AbstractContextManager[None]]:
    """Build the replacement of ``_unstaged_changes_cleared``, bound to the live ``pre_commit.staged_files_only`` module *sfo*.

    *committing* says that git is making a commit out of the index and waits for these hooks.
    """

    @contextlib.contextmanager
    def _unstaged_changes_cleared(patch_dir: str) -> Generator[None]:
        folder = Path(sfo.cmd_output("git", "rev-parse", "--absolute-git-dir")[1].strip(), UNRESTORED_DIR)
        with contextlib.ExitStack() as turn:
            away = turn.enter_context(_turn(sfo, folder))
            if committing:
                _refuse_a_commit_without(sfo, folder, away)
            _report_stopped_runs(sfo, folder)
            tree, changes = _unstaged(sfo)
            if not changes:
                turn.close()  # a run that moves nothing is in nobody's way
                yield
                return
            head = _head(sfo) if committing else ""
            stash = write_down(sfo, patch_dir, folder, tree, changes)
            try:
                stash.take_out()
                yield
            finally:
                stash.put_back()
            moved = _moved(sfo, head, tree) if committing and (stash.unrestored or stash.undeleted) else ""
            if moved:  # not reached when the hooks themselves raised
                raise sfo.FatalError(moved)

    return _unstaged_changes_cleared


def _verify_patch_target(sfo: ModuleType) -> list[str]:
    """The names this module uses and the installed ``pre_commit.staged_files_only`` does not have, with a warning when there are any."""
    missing = [name for name in _REQUIRED_ATTRIBUTES if not hasattr(sfo, name)]
    if missing:
        logging.getLogger("pre_commit").warning(
            "safe_precommit: pre_commit.staged_files_only is missing expected attribute(s) %s -- "
            "the stash-race patch may be stale for this pre-commit version and was NOT applied.",
            missing,
        )
    return missing


def patch_stash_restore(committing: bool = False) -> bool:
    """Monkeypatch ``pre_commit.staged_files_only._unstaged_changes_cleared`` in place; *committing* says that these are the hooks of a commit.

    Returns True if the patch was applied, False if it was skipped (pre-commit not importable, or
    the staleness check found the target function's dependencies missing).
    """
    try:
        import pre_commit.staged_files_only as sfo
    except ImportError as exc:
        logger.debug("pre-commit staged-files module not importable: %s", type(exc).__name__)
        return False
    if _verify_patch_target(sfo):
        return False  # the replacement would call an attribute this pre-commit version does not have
    sfo._unstaged_changes_cleared = _patched_unstaged_changes_cleared(sfo, committing)
    return True


def _is_commit_hook(args: list[str]) -> bool:
    """Whether *args* is the command line of the git hook that decides about a commit."""
    if args[:1] != ["hook-impl"]:
        return False
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--hook-type")
    return parser.parse_known_args(args)[0].hook_type in ("pre-commit", "pre-merge-commit")


# -- the command of the banner -------------------------------------------------------------------------------------------------


def _restore(sfo: ModuleType, copy: Path) -> int:
    """Put the changes of *copy* back into the working tree. 0 when all are, 1 when some are not or have conflict markers now."""
    code, output, _ = run_git(sfo, "rev-parse", "--show-toplevel", "--absolute-git-dir")
    top, git_dir = output.decode("utf-8").splitlines()[:2] if code == 0 else ("", "")
    if not git_dir or (copy.parent.name == UNRESTORED_DIR and not os.path.samefile(copy.parent.parent, git_dir)):
        return usage_error("safe-precommit", f"{copy} does not belong to the checkout in {os.getcwd()}: run this command in its own one")
    os.chdir(top)
    with _turn(sfo, Path(git_dir, UNRESTORED_DIR)):
        if copy.name.startswith(RUNNING) and not has_ended(copy):
            return usage_error("safe-precommit", f"the run that wrote {copy.name} (pid {pid_of(copy)}) is still at work, and it puts these changes back itself")
        try:
            stash, missing = Stash.of_an_ended_run(sfo, copy, Path(git_dir, UNRESTORED_DIR))
        except sfo.FatalError as exc:
            return usage_error("safe-precommit", str(exc))
        stash.restore(missing)
    back = len(stash.placed) - len(stash.unrestored)
    write_text(f"{back} of {len(stash.placed)} file(s) have their unstaged changes back.\n")
    return 1 if stash.unrestored or stash.marked or stash.unclear else 0


def main(argv: list[str] | None = None) -> int:
    """Run the pre-commit command line with its stash-restore step patched to be safe, and return its exit code."""
    args = sys.argv[1:] if argv is None else argv
    try:
        import pre_commit.staged_files_only as sfo
        from pre_commit.main import main as pc_main
    except ImportError:  # 47-T3: name the interpreter and the fix instead of a bare traceback
        sys.stderr.write(
            f"pre-commit is not installed in {sys.executable}; install it there (pip install pre-commit) or re-run `pre-commit install -f` from the project environment\n"
        )
        return 1
    if args[:1] == [RESTORE]:
        if len(args) != 2 or not os.path.isfile(args[1]):
            return usage_error("safe-precommit", f"{RESTORE} takes the path of the patch that the banner names")
        return _restore(sfo, Path(args[1]).resolve())
    patch_stash_restore(committing=_is_commit_hook(args))
    return int(pc_main(args))


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
