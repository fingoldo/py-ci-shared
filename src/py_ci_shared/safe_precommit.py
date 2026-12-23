#!/usr/bin/env python
"""Drop-in ``pre-commit`` replacement that keeps every unstaged change of a checkout that several git sessions share.

Before its hooks run, ``pre-commit`` takes the unstaged changes out of the working tree, so that the hooks see only what is staged, and afterwards it
puts them back: a patch file in its cache, ``git checkout -- .``, the hooks, ``git apply`` (``pre_commit.staged_files_only``). With parallel agents or
several terminals in one checkout that loses work:

* Another session saves a file while the hooks run. A patch that does not apply is answered with ``git checkout -- .`` and a second try, which drops
  every such edit, also in files the patch never touches, and says only "Rolling back fixes".
* Another session commits or stages a file that has unstaged changes. The second try fails too, nothing catches the error, and every unstaged change of
  the checkout stays out of the working tree. A ``git push`` whose hooks passed fails with it.
* A program holds a changed file open (Windows), so the checkout stops half way. The result is the same.
* The run is killed, by the timeout of a tool for example. The result is the same, and nothing says so.
* A directory of untracked files stands where a tracked file was, or an untracked file or link where a tracked directory was. The checkout deletes it.

This module replaces that step (``_unstaged_changes_cleared``):

* A file that nobody touched while the hooks ran gets the bytes it had, line endings included.
* In a file that was changed meanwhile both changes are kept, by a three-way merge. Where they overlap, the unstaged version from before is put back, as
  ``pre-commit`` does with the fix of a hook, and the version it replaces is copied to ``.git/safe-precommit-unrestored/`` and named in a warning.
* A change that fits nothing any more stays out. A patch with just these files, and their complete unstaged versions, are kept in that directory, and a
  banner prints the commands that put them back.
* The directory holds a copy of all the changes from before the first file is touched until everything is back. After a run that was killed, every
  following run prints the banner, until the changes are back or the copy is deleted.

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
import filecmp
import logging
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Collection, Generator, Iterable
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

from ._core.baseline import replace_file
from ._core.console import write_text
from .host_gate_lock import _probe_pid, _process_create_time

__all__ = ["UNRESTORED_DIR", "main", "patch_stash_restore"]

logger = logging.getLogger(__name__)

#: Where unstaged changes that are not in the working tree are kept, relative to the repository's git dir.
UNRESTORED_DIR = "safe-precommit-unrestored"

#: The name of a copy starts with this while the run that made it is at work.
_RUNNING = "running-"

#: A file over this size goes back by the patch alone; its bytes are not held in memory while the hooks run.
_BIGGEST = 32 * 2**20

_REQUIRED_ATTRIBUTES = ("cmd_output", "cmd_output_b", "xargs", "CalledProcessError", "FatalError", "logger")

_CHECKOUT = ("git", "-c", "submodule.recurse=0", "--literal-pathspecs", "checkout", "--")


def _environment() -> dict[str, str]:
    """The environment of every git call here: a checkout must not start the ``post-checkout`` hooks of pre-commit."""
    return dict(os.environ, _PRE_COMMIT_SKIP_POST_CHECKOUT="1")


def _git(sfo: ModuleType, *args: str) -> tuple[int, bytes, str]:
    """Run git through pre-commit's own runner: ``(exit code, output, complaint)``. A git that cannot be started is an exit code too."""
    code, output, complaint = sfo.cmd_output_b("git", *args, check=False, env=_environment())
    return code, output, (complaint or b"").decode("utf-8", "replace").strip()


def _names(output: bytes) -> list[str]:
    return [os.fsdecode(name) for name in output.split(b"\0") if name]


class _Patch:
    """A patch file and its parts by file name."""

    def __init__(self, sfo: ModuleType, path: str) -> None:
        self.sfo = sfo
        self.path = path
        code, listing, complaint = _git(sfo, "apply", "--numstat", "-z", path)
        names = [line.split("\t", 2)[2] for line in _names(listing) if line.count("\t") >= 2]
        text = Path(path).read_bytes()
        starts = [match.start() for match in re.finditer(rb"^diff --git ", text, re.MULTILINE)]
        if code != 0 or not names or len(names) != len(starts):
            raise sfo.FatalError(f"git cannot read the patch {path}: {complaint or f'{len(names)} files in {len(starts)} parts'}")
        self.parts: dict[str, bytes] = {}
        for name, start, end in zip(names, starts, [*starts[1:], len(text)]):
            self.parts[name] = self.parts.get(name, b"") + text[start:end]  # a file that became a link has two parts

    def write(self, path: str, names: Iterable[str]) -> None:
        """A patch at *path* with the parts of *names* only."""
        Path(path).write_bytes(b"".join(self.parts[name] for name in names))

    def applies(self, names: Collection[str], *options: str) -> bool:
        """Apply the parts of *names*. A second try with ``autocrlf=false`` follows, as in pre-commit: some line endings need it."""
        if not names:
            return True
        path = self.path
        try:
            if len(names) < len(self.parts):
                path = f"{self.path}.part"
                self.write(path, names)
            commands = ((*config, "apply", "--whitespace=nowarn", *options, path) for config in ((), ("-c", "core.autocrlf=false")))
            return any(_git(self.sfo, *command)[0] == 0 for command in commands)
        except OSError as exc:
            logger.warning("could not write %s: %s", path, exc)
            return False
        finally:
            if path != self.path:
                _delete(path)

    def deletes(self, name: str) -> bool:
        return b"\ndeleted file mode " in self.parts[name].partition(b"\n@@")[0]

    def missing(self, names: Collection[str]) -> list[str]:
        """Those of *names* that do not have their change now. The deletion of a file that has another content by now is not among them: there is nothing to save."""
        if self.applies(names, "--check"):
            return list(names)
        if self.applies(names, "--check", "--reverse"):
            return []
        return [name for name in names if self.applies([name], "--check") or not (self.deletes(name) or self.applies([name], "--check", "--reverse"))]


class _Saved(NamedTuple):
    """A regular file as it is on disk: its bytes and its permission bits."""

    content: bytes
    mode: int


def _read(name: str) -> "_Saved | None":
    """The file *name*; None when it is not there, is no regular file, is over ``_BIGGEST`` or cannot be read."""
    try:
        state = os.lstat(name)
        if stat.S_ISREG(state.st_mode) and state.st_size <= _BIGGEST:
            return _Saved(Path(name).read_bytes(), stat.S_IMODE(state.st_mode))
    except OSError as exc:
        logger.debug("no bytes of %s: %s", name, exc)
    return None


def _write(name: str, saved: _Saved) -> bool:
    try:
        Path(name).write_bytes(saved.content)
        if stat.S_IMODE(os.lstat(name).st_mode) != saved.mode:
            os.chmod(name, saved.mode)
        return True
    except OSError as exc:
        logger.warning("could not write %s: %s", name, exc)
        return False


def _delete(path: "str | Path | None") -> None:
    if path is not None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)


def _line_break(text: bytes) -> "bytes | None":
    """The line break that *text* uses throughout; None when it mixes them."""
    crlf = text.count(b"\r\n")
    if crlf == 0:
        return b"\n"
    return b"\r\n" if crlf == text.count(b"\n") else None


class _Stash:
    """The unstaged changes of one run: taken out of the working tree before the hooks, put back after them."""

    def __init__(self, sfo: ModuleType, patch: _Patch, tree: str, folder: Path) -> None:
        self.sfo = sfo
        self.patch = patch
        #: The index at the start of the run, which is what the hooks see.
        self.tree = tree
        self.folder = folder
        self.saved = {name: saved for name in patch.parts if (saved := _read(name)) is not None}
        self.copy = self._copy()
        #: Files whose version from while the hooks ran was replaced by the stashed one, and where that version was copied (None: the file was gone).
        self.replaced: dict[str, "str | None"] = {}
        #: Files whose stashed change is still only in the patch.
        self.unrestored: list[str] = []
        #: Files that had been deleted, and whose content is another one now, so that they stay.
        self.undeleted: list[str] = []

    def _copy(self) -> "Path | None":
        """A copy of the whole patch that outlives this process: if it is killed, the next run finds it. It appears complete or not at all."""
        name = os.path.basename(self.patch.path)
        copy, unfinished = self.folder / f"{_RUNNING}{name}", self.folder / f"new-{name}"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.patch.path, unfinished)
            replace_file(unfinished, copy)
        except OSError as exc:
            logger.warning("no copy of the unstaged changes besides %s: %s", self.patch.path, exc)
            return None
        return copy

    def _checkout(self, names: list[str]) -> "tuple[int, str]":
        code, output = self.sfo.xargs(_CHECKOUT, names, env=_environment())
        return code, output.decode("utf-8", "replace").strip()

    def take_out(self) -> None:
        """Give every changed file its index version. When that fails, whatever was taken out is put back and the run ends: no hook has run."""
        code, complaint = self._checkout(list(self.patch.parts))
        if code == 0:
            return
        self.put_back()
        raise self.sfo.FatalError(
            f"the unstaged changes could not be taken out of the working tree, so no hook ran.\n{complaint}\n"
            "Another program may hold one of these files open, or another git command may be running. Try again when it is done."
        )

    def _touched(self) -> set[str]:
        """The files that are not as the checkout left them; all of them when git does not say."""
        code, listing, _ = _git(self.sfo, "diff-index", "--name-only", "-z", "--no-ext-diff", "--ignore-submodules", self.tree, "--")
        return set(self.patch.parts).intersection(_names(listing)) if code == 0 else set(self.patch.parts)

    def put_back(self) -> None:
        """Put the changes back, first those of the files that nobody touched, and report what could not be put back quietly."""
        touched = self._touched()
        by_patch = [name for name in self.patch.parts if name not in touched and not (name in self.saved and _write(name, self.saved[name]))]
        if not self.patch.applies(by_patch):
            for name in by_patch:
                if self._checkout([name])[0] != 0 or not self.patch.applies([name]):
                    self._leave_out(name)
        for name in sorted(touched):
            if not self._in_place(name):
                self._settle(name)
        self._report()

    def _in_place(self, name: str) -> bool:
        """Whether the file has its unstaged version: it was saved again as it was, or a checkout that failed never reached it."""
        return _read(name) == self.saved[name] if name in self.saved else self.patch.applies([name], "--check", "--reverse")

    def _leave_out(self, name: str) -> None:
        (self.undeleted if self.patch.deletes(name) else self.unrestored).append(name)

    def _settle(self, name: str) -> None:
        """A file that was changed while the hooks ran: keep both changes, else put the stashed version over a copy of the other one."""
        if self._combine(name):
            return
        copy = None
        if os.path.lexists(name):
            try:
                copy = str(self.folder.joinpath(f"{os.path.basename(self.patch.path)}-replaced", *name.split("/")))
                os.makedirs(os.path.dirname(copy), exist_ok=True)
                shutil.copy2(name, copy, follow_symlinks=False)
            except OSError as exc:  # the version that is there now would be lost, so it stays and the stashed one is reported instead
                logger.warning("could not copy %s before restoring it: %s", name, exc)
                self._leave_out(name)
                return
        if self._checkout([name])[0] == 0 and self._combine(name):
            self.replaced[name] = copy
            return
        self._leave_out(name)
        self._undo_checkout(name, copy)

    def _combine(self, name: str) -> bool:
        """Put the stashed change into the file as it is now, keeping what else was changed in it. False when the two do not fit together."""
        saved, now = self.saved.get(name), _read(name)
        if saved is None or now is None:
            return self.patch.applies([name])
        merged = self._merge(name, now.content, saved.content)
        return merged is not None and _write(name, _Saved(merged, saved.mode | now.mode & 0o111))

    def _merge(self, name: str, now: bytes, saved: bytes) -> "bytes | None":
        """Both changes in one text, measured from the version that the checkout had put there; None where they overlap, and for a binary file."""
        code, base, _ = _git(self.sfo, "cat-file", "--filters", f"{self.tree}:{name}")
        if now == saved or (code == 0 and now == base):
            return saved
        if code != 0:
            return None
        texts = [now, base, saved]
        breaks = [_line_break(text) for text in texts]
        line_break = breaks[2] if breaks[0] == breaks[1] else breaks[0]
        if None in breaks:
            line_break = None
        else:
            texts = [text.replace(b"\r\n", b"\n") for text in texts]
        with tempfile.TemporaryDirectory() as folder:
            paths = [os.path.join(folder, label) for label in ("now", "before", "unstaged")]
            for path, text in zip(paths, texts):
                Path(path).write_bytes(text)
            code, merged, _ = _git(self.sfo, "merge-file", "--stdout", "--quiet", *paths)
        if code != 0:
            return None
        return merged.replace(b"\n", b"\r\n") if line_break == b"\r\n" else merged

    def _undo_checkout(self, name: str, copy: "str | None") -> None:
        """The stashed version fits nothing that is there now, so what was there comes back. A file that the checkout left alone is not written again."""
        try:
            if copy is None:
                _delete(name)
                return
            if not (os.path.isfile(name) and not os.path.islink(copy) and filecmp.cmp(name, copy, shallow=False)):
                _delete(name)
                shutil.copy2(copy, name, follow_symlinks=False)
            os.unlink(copy)
            os.removedirs(os.path.dirname(copy))
        except OSError as exc:
            logger.warning("%s is not as it was after the hooks ran; that version is in %s: %s", name, copy, exc)

    def _report(self) -> None:
        for name, copy in self.replaced.items():
            told = f"was changed while the hooks ran, and the change does not fit together with its unstaged one. The other version is in {copy}"
            self.sfo.logger.warning("%s %s; its unstaged version is back.", name, told if copy else "was gone")
        for name in self.undeleted:
            self.sfo.logger.warning("%s had been deleted and was changed while the hooks ran, so it stays. Delete it again if it is still meant to go.", name)
        kept: "str | Path | None" = None
        if self.unrestored:
            kept = self._keep_unrestored()
            self.sfo.logger.error("Could not restore the unstaged changes of %s file(s) from %s.", len(self.unrestored), self.patch.path)
            _banner("UNSTAGED CHANGES WERE NOT RESTORED to the working tree.", self.unrestored, kept, f"The complete files are in {kept}-files.\n")
        else:
            self.sfo.logger.info("Restored changes from %s.", self.patch.path)
        if kept != self.copy:
            _delete(self.copy)
        with contextlib.suppress(OSError):  # only an empty directory goes
            self.folder.rmdir()

    def _keep_unrestored(self) -> "str | Path":
        """The patch to name in the banner: just the files that are missing, or the whole one where that cannot be written. Their unstaged versions go beside it."""
        kept = self.folder / os.path.basename(self.patch.path)
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            self.patch.write(str(kept), self.unrestored)
            for name in self.saved.keys() & set(self.unrestored):
                target = Path(f"{kept}-files", *name.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(self.saved[name].content)
            return kept
        except OSError as exc:
            logger.warning("could not write %s: %s", kept, exc)
            return self.copy or self.patch.path


def _shell_word(name: str) -> str:
    """*name* as one argument, in a spelling that a POSIX shell, PowerShell and, for ordinary names, cmd share."""
    if re.fullmatch(r"[\w./+-]+", name):
        return name
    return f"'{name}'" if re.search(r'["$`]', name) else f'"{name}"'


def _banner(headline: str, names: Collection[str], kept: "str | Path", ending: str) -> None:
    line = "=" * 78
    listing = "".join(f"  {name}\n" for name in names)
    words = " ".join(_shell_word(name) for name in names)
    write_text(
        err=True,
        text=f"\n{line}\nsafe-precommit: {headline}\n{listing}They are saved in: {kept}\nPut them back with:\n"
        f'  git add -- {words}\n  git apply --3way "{kept}"\n  git restore --staged -- {words}\n'
        "The first command lets git merge them into what is there now, the last one takes them out of the index again.\n"
        f"{ending}{line}\n\n",
    )
    sys.stderr.flush()


def _stopped(path: Path) -> bool:
    """Whether the run that wrote *path* has ended: its process is gone, or a process that started later has its pid."""
    try:
        pid, written = int(path.name.rpartition("-")[2]), path.stat().st_mtime
    except (OSError, ValueError):  # best-effort: it vanished, or it is no file of this module
        return False
    alive = _probe_pid(pid, None)
    started = _process_create_time(pid) if alive else None
    return alive is False or (started is not None and started > written + 2)


def _report_stopped_runs(sfo: ModuleType, folder: Path) -> None:
    """Name the unstaged changes that a killed run left out of the working tree; a copy whose changes are all back is deleted."""
    for unfinished in folder.glob("new-*"):
        if _stopped(unfinished):
            _delete(unfinished)
    for copy in sorted(folder.glob(f"{_RUNNING}*")):
        if not _stopped(copy):
            continue
        try:
            patch = _Patch(sfo, str(copy))
            missing = patch.missing(patch.parts)
            if not missing:
                _delete(copy)
                continue
            if len(missing) < len(patch.parts):
                patch.write(str(copy), missing)
        except (OSError, sfo.FatalError) as exc:
            sfo.logger.warning("%s holds unstaged changes of a run that was stopped, and it cannot be read: %s", copy, exc)
            continue
        ending = "This is printed until they are back. If nobody needs them any more, delete that file.\n"
        _banner("A RUN THAT WAS STOPPED LEFT UNSTAGED CHANGES OUT of the working tree.", missing, copy, ending)


def _in_the_way(names: Iterable[str]) -> list[str]:
    """What a checkout of *names* would delete although no patch holds it: a directory in place of a file, a file or a link in place of a directory."""
    found: dict[str, None] = {}
    for name in names:
        parts = name.split("/")
        parents = ["/".join(parts[:end]) for end in range(1, len(parts))]
        blocked = [parent for parent in parents if os.path.islink(parent) or (os.path.lexists(parent) and not os.path.isdir(parent))]
        if blocked or (os.path.isdir(name) and not os.path.islink(name)):
            found[blocked[0] if blocked else name] = None
    return list(found)


def _head(sfo: ModuleType) -> str:
    """The commit HEAD names; empty before the first one."""
    code, output, _ = _git(sfo, "rev-parse", "--verify", "--quiet", "HEAD")
    return output.decode("utf-8", "replace").strip() if code == 0 else ""


def _moved(sfo: ModuleType, head: str, tree: str) -> str:
    """Why the commit that is being made is not the one its hooks checked any more; empty when it still is."""
    now = _head(sfo)
    if now != head:
        return (
            f"another session moved HEAD from {head[:10] or 'nothing'} to {now[:10] or 'nothing'} while the hooks ran, so git refuses this commit. "
            "Look at `git status`, then commit again."
        )
    code, output, _ = _git(sfo, "write-tree")
    if code != 0 or output.decode("utf-8", "replace").strip() != tree:
        return (
            "the index was changed while the hooks ran, so this commit would contain changes that no hook checked. "
            "Look at `git diff --cached`, then commit again."
        )
    return ""


def _stash(sfo: ModuleType, patch_dir: str, folder: Path, tree: str, changes: bytes) -> _Stash:
    """Write *changes* down and take them out of the working tree."""
    path = os.path.join(patch_dir, f"patch{int(time.time())}-{os.getpid()}")
    os.makedirs(patch_dir, exist_ok=True)
    with open(path, "wb") as patch_file:
        patch_file.write(changes)
    patch = _Patch(sfo, path)
    blocked = _in_the_way(patch.parts)
    if blocked:
        raise sfo.FatalError(
            f"{', '.join(blocked)} is not what git tracks there (a directory where it has a file, or the other way round). Taking the unstaged changes out would "
            "delete it, so no hook ran. Stage that change (`git add -A -- <path>`) or move it away, then try again."
        )
    sfo.logger.warning("Unstaged files detected.")
    sfo.logger.info("Stashing unstaged files to %s.", path)
    stash = _Stash(sfo, patch, tree, folder)
    stash.take_out()
    return stash


def _patched_unstaged_changes_cleared(sfo: ModuleType, committing: bool = False) -> Callable[[str], contextlib.AbstractContextManager[None]]:
    """Build the replacement of ``_unstaged_changes_cleared``, bound to the live ``pre_commit.staged_files_only`` module *sfo*.

    *committing* says that git is making a commit out of the index and waits for these hooks.
    """

    @contextlib.contextmanager
    def _unstaged_changes_cleared(patch_dir: str) -> Generator[None]:
        folder = Path(sfo.cmd_output("git", "rev-parse", "--absolute-git-dir")[1].strip(), UNRESTORED_DIR)
        _report_stopped_runs(sfo, folder)
        tree = sfo.cmd_output("git", "write-tree")[1].strip()
        diff_cmd = ("git", "diff-index", "--ignore-submodules", "--binary", "--exit-code", "--no-color", "--no-ext-diff", tree, "--")
        retcode, changes, complaint = sfo.cmd_output_b(*diff_cmd, check=False)
        if retcode not in (0, 1):  # pragma: win32 no cover
            e = sfo.CalledProcessError(retcode, diff_cmd, b"", complaint)
            raise sfo.FatalError(f"pre-commit failed to diff -- perhaps due to permissions?\n\n{e}")
        if retcode == 0 or not changes.strip():  # git does not always show a difference that is only in the line endings
            yield
            return
        head = _head(sfo) if committing else ""
        stash = _stash(sfo, patch_dir, folder, tree, changes)
        try:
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


def main(argv: list[str] | None = None) -> int:
    """Run the pre-commit command line with its stash-restore step patched to be safe, and return its exit code."""
    args = sys.argv[1:] if argv is None else argv
    patch_stash_restore(committing=_is_commit_hook(args))
    try:
        from pre_commit.main import main as pc_main
    except ImportError:  # 47-T3: name the interpreter and the fix instead of a bare traceback
        sys.stderr.write(
            f"pre-commit is not installed in {sys.executable}; install it there (pip install pre-commit) or re-run `pre-commit install -f` from the project environment\n"
        )
        return 1

    return int(pc_main(args))


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
