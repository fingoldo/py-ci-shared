"""The unstaged changes of a checkout, moved away and back: the files, the patch that describes them, and the report. Used by ``safe_precommit``.

Other programs may read and save the same files at any moment. So nothing is written over: a file is moved away as it is, another one is put only where nothing
stands, and before a file is replaced, what has just been moved away is compared with what was looked at.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Collection, Generator, Iterable
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

from ._core.baseline import replace_file
from ._core.console import write_text
from ._core.file_lock import file_lock
from ._core.rewrite import delete_file, full_path, place_file, take_file
from ._core.scratch import remove_tree
from .host_gate_lock import _probe_pid, _process_create_time

logger = logging.getLogger(__name__)

#: The name of a patch starts with this while the run that made it is at work.
RUNNING = "running-"

#: Beside the folder of the patches: the lock that a run holds while it moves files, and the names that the last run put back, with the tree they were cut from.
MOVING, LAST = "safe-precommit-moving.lock", "safe-precommit-last"

#: How long a run waits for another one that is moving files. It goes on after that, since nothing is written over anyway.
_MOVING_S = 60.0

#: The option of ``safe_precommit`` that the banner names.
RESTORE = "--restore"

#: How often a file is tried again that another program saves, or holds, in the very moment in which it is moved.
_TRIES = 10

#: Files that are larger than this together are merged as they are, without a look at their line endings.
_BIGGEST = 32 * 2**20

#: For a git process that must not end when somebody presses Ctrl+C in its console.
_SHIELD: dict[str, Any] = {}
if sys.platform == "win32":
    _SHIELD["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
else:
    _SHIELD["start_new_session"] = True


def run_git(sfo: ModuleType, *args: str, **kwargs: Any) -> tuple[int, bytes, str]:
    """Run git through pre-commit's own runner: ``(exit code, output, complaint)``. A git that cannot be started is an exit code too."""
    code, output, complaint = sfo.cmd_output_b("git", *args, check=False, **kwargs)
    return code, output or b"", (complaint or b"").decode("utf-8", "replace").strip()


def file_names(output: bytes) -> list[str]:
    """What git printed with ``-z``."""
    return [os.fsdecode(name) for name in output.split(b"\0") if name]


def _write_whole(path: Path, content: bytes) -> None:
    """Write a file of this module's own folder: it appears complete or not at all."""
    unfinished = path.with_name(f"new-{path.name}")
    unfinished.write_bytes(content)
    replace_file(unfinished, path)


class Patch:
    """A patch file and its parts by file name. A line above them names the tree that they are measured from: the index at the start of the run."""

    def __init__(self, sfo: ModuleType, path: str) -> None:
        self.sfo = sfo
        self.path = path
        code, listing, complaint = run_git(sfo, "apply", "--numstat", "-z", path)
        names = [line.split("\t", 2)[2] for line in file_names(listing) if line.count("\t") >= 2]
        text = Path(path).read_bytes()
        starts = [match.start() for match in re.finditer(rb"^diff --git ", text, re.MULTILINE)]
        if code != 0 or not names or len(names) != len(starts):
            raise sfo.FatalError(f"git cannot read the patch {path}: {complaint or f'{len(names)} files in {len(starts)} parts'}")
        self.head = text[: starts[0]]
        tree = re.search(rb"^tree ([0-9a-f]+)$", self.head, re.MULTILINE)
        self.tree = tree.group(1).decode("ascii") if tree else ""
        parts: dict[str, bytes] = {}
        for name, start, end in zip(names, starts, [*starts[1:], len(text)]):
            parts[name] = parts.get(name, b"") + text[start:end]  # a file that became a link has two parts
        self.parts = parts

    def write(self, path: Path, names: Iterable[str]) -> None:
        """A patch at *path* with the parts of *names* only."""
        _write_whole(path, self.head + b"".join(self.parts[name] for name in names))

    def applies(self, names: Collection[str], *options: str) -> bool:
        """Apply the parts of *names*. A second try with ``autocrlf=false`` follows, as in pre-commit: some line endings need it."""
        if not names:
            return True
        path = self.path
        try:
            if len(names) < len(self.parts):
                path = f"{self.path}.part"
                self.write(Path(path), names)
            commands = ((*config, "apply", "--whitespace=nowarn", *options, path) for config in ((), ("-c", "core.autocrlf=false")))
            return any(run_git(self.sfo, *command, **_SHIELD)[0] == 0 for command in commands)
        except OSError as exc:
            logger.warning("could not write %s: %s", path, exc)
            return False
        finally:
            if path != self.path:
                delete_file(path)

    def deletes(self, name: str) -> bool:
        return b"\ndeleted file mode " in self.parts[name].partition(b"\n@@")[0]


class _Look(NamedTuple):
    """What stands at a path, in enough detail to say whether it is still the same."""

    #: "file", "link", or "other" for a directory and anything else that is not moved.
    kind: str
    #: The executable bits; always 0 on Windows, where the name decides.
    mode: int
    #: A digest of the content, or the target of the link.
    content: str


def look_at(path: str) -> "_Look | None":
    """None when nothing is there."""
    path = full_path(path)
    try:
        mode = os.lstat(path).st_mode
        if stat.S_ISLNK(mode):
            return _Look("link", 0, os.readlink(path))
        if not stat.S_ISREG(mode):
            return _Look("other", 0, "")
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            while block := handle.read(2**20):
                digest.update(block)
    except (FileNotFoundError, NotADirectoryError):  # best-effort: None is the answer that nothing is there
        return None
    return _Look("file", 0 if os.name == "nt" else mode & 0o111, digest.hexdigest())


def _line_break(text: bytes) -> "bytes | None":
    """The line break that *text* uses throughout; None when it mixes them."""
    crlf = text.count(b"\r\n")
    if crlf == 0:
        return b"\n"
    return b"\r\n" if crlf == text.count(b"\n") else None


def _merge(sfo: ModuleType, now: str, before: str, unstaged: str, into: str, marks: bool) -> bool:
    """Write both changes of a text to *into*, measured from *before*, with the line breaks of the side that changed them. False for what is no text, and where
    the two overlap unless *marks* asks for conflict markers there."""
    paths = [now, before, unstaged]
    crlf = False
    if sum(os.path.getsize(path) for path in paths) <= _BIGGEST:
        texts = [Path(path).read_bytes() for path in paths]
        breaks = [_line_break(text) for text in texts]
        if None not in breaks:
            crlf = (breaks[2] if breaks[0] == breaks[1] else breaks[0]) == b"\r\n"
            paths = [f"{into}.{number}" for number in range(3)]
            for path, text in zip(paths, texts):
                Path(path).write_bytes(text.replace(b"\r\n", b"\n"))
    labels = ("-L", "what was there", "-L", "before", "-L", "unstaged version")
    with open(into, "wb") as merged:
        code, _, _ = run_git(sfo, "merge-file", "--stdout", "--quiet", *labels, *map(_shown, paths), stdout=merged, **_SHIELD)
    if code != 0 and not (marks and 0 < code < 128):  # the number of conflicts, up to 127; what lies above is an error
        return False
    if crlf:
        Path(into).write_bytes(Path(into).read_bytes().replace(b"\n", b"\r\n"))
    return True


def _hunks(sfo: ModuleType, before: str, after: str) -> "set[tuple[bytes, bytes]]":
    """The changes from one file to another: which lines of *before* went, and what came for them."""
    options = ("--no-color", "--no-ext-diff", "--no-textconv", "--ignore-cr-at-eol", "-U0")
    _, output, _ = run_git(sfo, "diff", "--no-index", *options, _shown(before), _shown(after), **_SHIELD)
    found: list[tuple[bytes, bytes]] = []
    for line in output.splitlines(keepends=True):
        header = re.match(rb"@@ -(\S+) ", line)
        if header:
            found.append((header.group(1), b""))
        elif found and line.startswith(b"+"):
            found[-1] = (found[-1][0], found[-1][1] + line[1:].rstrip(b"\r\n") + b"\n")
    return set(found)


class Stash:
    """The unstaged changes of one run: moved out of the working tree before the hooks, moved back after them.

    What was done with a file can be read from the disk at any moment, so an exception, Ctrl+C included, may come between any two steps."""

    def __init__(self, sfo: ModuleType, patch: Patch, copy: Path, folder: Path, by_hand: bool = False) -> None:
        self.sfo = sfo
        #: The folder of all runs in this checkout.
        self.folder = folder
        self.patch = patch
        #: The patch that outlives this process: if it is killed, the next run finds it.
        self.copy = copy
        #: Somebody asked for the changes: conflict markers instead of another round of "could not be restored".
        self.by_hand = by_hand
        #: The patch with the changes that are not back, once the run is over. The names of the folders beside it start like its own.
        self.kept = copy.with_name(copy.name.removeprefix(RUNNING))
        self.files, self.others, self.work = (f"{self.kept}-{label}" for label in ("files", "replaced", "work"))
        #: What this run puts in the place of each file. The entry is made before the file is touched.
        self.placed: dict[str, _Look | None] = {}
        #: Files that were not there when their turn came: deletions.
        self.absent: set[str] = set()
        #: Directories that the index versions needed.
        self.made: list[str] = []
        #: Files whose version from while the hooks ran gave way to the unstaged one, and where it is now (None: the file was gone).
        self.replaced: dict[str, str | None] = {}
        #: Those of them that hold a part of the unstaged change: the program that saved them knew it, and may have taken the rest out on purpose.
        self.partly: set[str] = set()
        #: Files that got conflict markers.
        self.marked: dict[str, None] = {}
        #: Files whose unstaged change is not back.
        self.unrestored: list[str] = []
        #: Files that had been deleted, and whose content is another one now, so that they stay.
        self.undeleted: list[str] = []
        #: Files of an ended run of which nobody can say whether they have their change.
        self.unclear: list[str] = []

    @classmethod
    def of_an_ended_run(cls, sfo: ModuleType, copy: Path, folder: Path) -> "tuple[Stash, list[str]]":
        """The run that left the patch *copy*, and the files whose change is still missing in the working tree. What is kept of the other ones is deleted."""
        patch = Patch(sfo, str(copy))
        stash = cls(sfo, patch, copy, folder, by_hand=True)
        out = {name: stash._is_out(name) for name in patch.parts}
        remove_tree(full_path(stash.work))
        missing = [name for name, answer in out.items() if answer]
        stash.unclear = [name for name, answer in out.items() if answer is None]
        for name, answer in out.items():
            if answer is False:
                delete_file(stash._held(name))
        left = missing + stash.unclear
        if left and len(left) < len(patch.parts):
            patch.write(copy, left)
        return stash, missing

    def _is_out(self, name: str) -> "bool | None":
        """Whether a file of an ended run lacks its change now; None when that cannot be told.

        The files answer first. In a run of equal lines, such as the rows of a table, git finds a place for a change that is there already, and would write it
        a second time."""
        held, here = self._held(name), look_at(name)
        kept = os.path.lexists(held)
        if kept and (here is None or here == look_at(held)):
            return here is None
        if here is not None and self._is_index_version(name, here):
            return True
        if not kept and self.copy.name.startswith(RUNNING) and os.path.isdir(full_path(self.files)):
            return False  # its turn never came, or it was moved back
        fits, is_there = (self.patch.applies([name], "--check", *options) for options in ((), ("--reverse",)))
        if fits and is_there and not kept:
            return None
        return fits or not (is_there or self.patch.deletes(name))  # a deleted file that has another content by now: there is nothing to save

    def _is_index_version(self, name: str, here: _Look) -> bool:
        before = self._scratch("before")
        if here.kind == "other" or not self._write_base(name, before):
            return False
        if here.kind == "link":
            return Path(before).read_bytes() == os.fsencode(here.content)
        base = look_at(before)
        return base is not None and base.content == here.content

    @contextlib.contextmanager
    def _alone(self) -> "Generator[None]":
        """Keep every other run from moving files. One that goes on beside another run takes this lock too, for the moment of its moves."""

        def waiting() -> None:
            logger.debug("another run is moving files of this checkout")

        with file_lock(self.folder.with_name(MOVING), _MOVING_S, waiting):
            yield

    def restore(self, names: Iterable[str]) -> None:
        """:meth:`put_back` for the files *names* of a run that has ended, because a person asks for it."""
        remove_tree(full_path(os.path.join(self.work, "index")))
        for name in names:
            before = self._scratch("before")
            self.placed[name] = look_at(before) if self._write_base(name, before) else None
            if self.patch.deletes(name) and not os.path.lexists(self._held(name)):
                self.absent.add(name)
        self.put_back()

    def _held(self, name: str) -> str:
        return full_path(os.path.join(self.files, *name.split("/")))

    def _fresh(self, name: str) -> str:
        """The index version of a file, until it is put in place."""
        return full_path(os.path.join(self.work, "index", *name.split("/")))

    def _scratch(self, label: str) -> str:
        """A path for one step; what an earlier step left there is removed."""
        path = full_path(os.path.join(self.work, label))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        delete_file(path)
        return path

    # -- out ----------------------------------------------------------------------------------------------------------------
    def take_out(self) -> None:
        """Move every changed file away and put its index version there. When that fails, the run ends, and :meth:`put_back` undoes what was done."""
        try:
            complaint = self._export(self.patch.parts, "index")
            with self._alone():
                for name in () if complaint else self.patch.parts:
                    self._take_out(name)
        except OSError as exc:
            complaint = str(exc)
        if complaint:
            raise self.sfo.FatalError(
                f"the unstaged changes could not be taken out of the working tree, so no hook ran.\n{complaint}\n"
                "Another program may hold one of these files open. Try again when it is done."
            )

    def _export(self, names: Iterable[str], into: str, **shield: Any) -> str:
        """Write the index versions of *names* to a folder of this run, as a checkout would write them. What git complains about; empty when all went well."""
        listing = self._scratch(f"{into}.names")
        Path(listing).write_bytes(b"".join(os.fsencode(name) + b"\0" for name in names))
        prefix = f"--prefix={Path(self.work, into).as_posix()}/"
        with open(listing, "rb") as handle:
            code, _, complaint = run_git(self.sfo, "-c", "core.longpaths=true", "checkout-index", "-f", "-z", "--stdin", prefix, stdin=handle, **shield)
        return "" if code == 0 else complaint or f"git checkout-index: exit code {code}"

    def _take_out(self, name: str) -> None:
        held, fresh = self._held(name), self._fresh(name)
        if os.path.lexists(held):  # the same file under another spelling, where the file system does not tell them apart
            return
        self.placed[name] = look_at(fresh)
        if self.placed[name] is None:
            raise FileNotFoundError(errno.ENOENT, "git did not write the index version of this file", name)
        for _ in range(_TRIES):
            self._take_away(name, held)
            self._make_room(name)
            if place_file(fresh, name):
                return
        raise OSError(errno.EBUSY, "another program saves this file again and again", name)

    def _take_away(self, name: str, held: str) -> None:
        """Move the file to *held*. What was saved after an earlier try takes the place of that version, as any save does. An index version does not: another
        run
        has put it there, and *held* may be the only copy of the change."""
        if not os.path.lexists(held):
            if not take_file(name, held):
                self.absent.add(name)
            return
        newer = _free(self._replaced(name))
        if not take_file(name, newer):
            return
        if look_at(newer) == self.placed[name]:
            delete_file(newer)
        else:
            take_file(newer, held)

    def _replaced(self, name: str) -> str:
        return full_path(os.path.join(self.others, *name.split("/")))

    def _make_room(self, name: str) -> None:
        """Make the directories of *name* that are missing."""
        parts = name.split("/")
        for end in range(1, len(parts)):
            folder = "/".join(parts[:end])
            with contextlib.suppress(FileExistsError):
                os.mkdir(full_path(folder))
                self.made.append(folder)

    # -- back ---------------------------------------------------------------------------------------------------------------
    def put_back(self) -> None:
        """Give every file its unstaged version again, and report what that did not work for."""
        done = False
        try:
            with _undisturbed(), self._alone():
                for name in self.placed:
                    self._bring_back(name)
                for folder in reversed(self.made):
                    with contextlib.suppress(OSError):  # only an empty one goes
                        os.rmdir(full_path(folder))
                self._report()
                done = True
        finally:
            if not done:
                print_banner("NOT ALL UNSTAGED CHANGES ARE BACK in the working tree.", self.patch.parts, self.copy, self.files)

    def _bring_back(self, name: str) -> None:
        held = self._held(name)
        moved = os.path.lexists(held)
        if not moved and os.path.lexists(self._fresh(name)):
            return  # its turn never came, or there was nothing to move and nothing was put there
        if not moved and name not in self.absent:
            if not self.patch.applies([name]):  # the folder was emptied while the hooks ran
                self._leave_out(name)
            return
        why: "OSError | str" = "another program saves it again and again"
        for attempt in range(_TRIES):
            try:
                if self._settle(name, held if moved else ""):
                    return
            except OSError as exc:
                why = exc
            time.sleep(min(0.01 * 2**attempt, 0.2))
        logger.warning("%s could not be put back: %s", name, why)
        self._leave_out(name)

    def _leave_out(self, name: str) -> None:
        only_deleted = self.patch.deletes(name) and not os.path.lexists(self._held(name))
        (self.undeleted if only_deleted else self.unrestored).append(name)

    def _settle(self, name: str, held: str) -> bool:
        """One try to put the unstaged version *held* back, "" for a file that had been deleted. False when another program saved the file at that moment."""
        here = look_at(name)
        if here == (look_at(held) if held else None):  # saved again as it was
            if held:
                delete_file(held)
            return True
        if not held and here != self.placed[name] and not self.patch.deletes(name):
            return True  # another run had the file out when this one came, and has put it back
        new: "str | None" = held
        other = _free(self._replaced(name))
        keep = False
        if here != self.placed[name] and not (here is None and os.path.lexists(self._fresh(name))):
            here, new, keep = self._fit(name, here, held)
        if new is None:
            self._leave_out(name)
            return True
        if not self._swap(name, here, new, other):
            return False
        if held:
            delete_file(held)
        if keep:
            self.replaced[name] = other if here is not None else None
        else:
            delete_file(other)
        return True

    def _fit(self, name: str, here: "_Look | None", held: str) -> "tuple[_Look | None, str | None, bool]":
        """For a file that was changed meanwhile: what was looked at, the version to put there (None when nothing fits), and whether the other one is kept."""
        seen = self._scratch("seen")
        if here is not None and here.kind == "other":
            return here, None, False
        if here is not None:
            shutil.copy2(full_path(name), seen, follow_symlinks=False)
            here = look_at(seen)
            merged = self._merged(name, seen, held) if held else None
            if merged is None and held and self.by_hand:
                merged = self._merged(name, seen, held, marks=True)
                if merged is not None:
                    self.marked[name] = None
            if merged is not None:
                partly = not self.by_hand and self._has_a_part(seen, held)
                if partly:
                    self.partly.add(name)
                return here, merged, partly
        return here, held if self.by_hand else self._beside_index(name, held), True

    def _has_a_part(self, seen: str, held: str) -> bool:
        """Whether the text that was merged last has some of the unstaged changes, but not all."""
        before = os.path.join(self.work, "before")
        unstaged, there = _hunks(self.sfo, before, held), _hunks(self.sfo, before, seen)
        return bool(unstaged & there) and not unstaged <= there

    def _merged(self, name: str, other: str, held: str, marks: bool = False) -> "str | None":
        """A file with both changes, that of *other* and that of *held*, measured from the version that the hooks saw. None where they do not fit together."""
        now, saved = look_at(other), look_at(held)
        if now is None or saved is None or now.kind != "file" or saved.kind != "file":
            return None
        before, into = self._scratch("before"), self._scratch("merged")
        if not self._write_base(name, before):
            return None
        base = look_at(before)
        if base is not None and base.content == now.content:  # only the mode is another one
            shutil.copyfile(held, into)
        elif not _merge(self.sfo, other, before, held, into, marks):
            return None
        os.chmod(into, stat.S_IMODE(os.stat(held).st_mode) | now.mode)
        return into

    def _write_base(self, name: str, path: str) -> bool:
        """Write the version that the hooks saw to *path*. False when git has it no more."""
        if not self.patch.tree:
            return False
        with open(path, "wb") as handle:
            return run_git(self.sfo, "cat-file", "--filters", f"{self.patch.tree}:{name}", stdout=handle, **_SHIELD)[0] == 0

    def _beside_index(self, name: str, held: str) -> "str | None":
        """The unstaged version, to replace one that it does not fit together with: when nobody staged or committed that one, or when it fits today's index."""
        if self._export([name], "now", **_SHIELD):
            return None
        now = full_path(os.path.join(self.work, "now", *name.split("/")))
        if look_at(now) == self.placed[name]:
            return held
        return self._merged(name, now, held) if held else None

    def _swap(self, name: str, here: "_Look | None", new: str, other: str) -> bool:
        """Move the file that looks like *here* to *other* and *new* into its place, or nothing for "". False when it looks different by now, or has been saved
        again in between: that version stays."""
        try:
            there = take_file(name, other)
        except PermissionError:
            if not new or here is None:
                raise
            return _write_into(name, here, new, other)
        done = False
        try:
            if (look_at(other) if there else None) == here:
                self._make_room(name)
                done = not new or place_file(new, name)
        finally:
            if there and not done:
                _give_back(other, name, self.placed[name])
        return done

    # -- the report ---------------------------------------------------------------------------------------------------------
    def _report(self) -> None:
        for name, copy in self.replaced.items():
            told = f"was changed while the hooks ran, and the change does not fit together with its unstaged one. The other version is in {_shown(copy)}"
            if name in self.partly:
                told = f"was saved while the hooks ran with only a part of its unstaged change. If the rest was left out on purpose, take {_shown(copy)}"
            self.sfo.logger.warning("%s %s; its unstaged %s is back.", name, told if copy else "was gone", "change" if name in self.partly else "version")
        for name in self.unclear:
            self.sfo.logger.warning("%s: its change may be there or not, since it fits both ways. Compare it with the patch, then delete the patch.", name)
        for name in self.marked:
            self.sfo.logger.warning("%s has conflict markers now: its unstaged version and what was there changed the same lines.", name)
        for name in self.undeleted:
            self.sfo.logger.warning("%s had been deleted and was changed while the hooks ran, so it stays. Delete it again if it is still meant to go.", name)
        remove_tree(full_path(self.work))
        _prune(self.files)
        _prune(self.others)
        kept: "Path | None" = None
        left = self.unrestored + self.unclear
        if left:
            kept = self._keep(left)
            self.sfo.logger.error("Could not restore the unstaged changes of %s file(s) from %s.", len(left), self.patch.path)
            print_banner("UNSTAGED CHANGES WERE NOT RESTORED to the working tree.", left, kept, self.files)
        elif not self.by_hand:
            self.sfo.logger.info("Restored changes from %s.", self.patch.path)
        if self.placed and not self.by_hand:
            self._note_the_end()
        if kept != self.copy:
            delete_file(self.copy)
        with contextlib.suppress(OSError):  # only an empty directory goes
            self.copy.parent.rmdir()

    def _note_the_end(self) -> None:
        """Leave a word for a commit that read the working tree before this moment and whose hooks start after it."""
        try:
            _write_whole(self.folder.with_name(LAST), b"\0".join([self.patch.tree.encode("ascii"), *map(os.fsencode, self.placed)]))
        except OSError as exc:
            logger.debug("could not note which files were out: %s", exc)

    def _keep(self, names: Iterable[str]) -> Path:
        """The patch to name in the banner: just the files in *names*, or the whole one where that cannot be written."""
        try:
            self.kept.parent.mkdir(parents=True, exist_ok=True)
            self.patch.write(self.kept, names)
        except OSError as exc:
            logger.warning("could not write %s: %s", self.kept, exc)
            return self.copy if self.copy.exists() else Path(self.patch.path)
        return self.kept


def _free(path: str) -> str:
    """*path*, or the first of ``path~1``, ``path~2`` ... that is not there: nothing in the folder of kept versions is written over."""
    number, free = 0, path
    while os.path.lexists(free):
        number += 1
        free = f"{path}~{number}"
    return free


def _give_back(other: str, name: str, index: "_Look | None") -> None:
    """Put a file back that was taken a moment ago. If a newer version stands there already, that one stays, as after any save. But when that is just the
    version *index*, another run has put it there, and nobody has saved anything: *other* is kept then."""
    try:
        for _ in range(_TRIES):
            if place_file(other, name):
                return
            newer = look_at(name)
            if newer is not None and newer != index:
                delete_file(other)
                return
        logger.warning("%s was taken by another run of the hooks at the same moment. A version that was saved meanwhile is in %s.", name, _shown(other))
    except OSError as exc:
        logger.warning("%s could not be moved back and is in %s now: %s", name, _shown(other), exc)


def _write_into(name: str, here: _Look, new: str, other: str) -> bool:
    """:meth:`Stash._swap` for a file that another program holds open: Windows does not let it be moved then, but most programs let it be written."""
    shutil.copy2(full_path(name), other, follow_symlinks=False)
    if look_at(other) != here:
        delete_file(other)
        return False
    try:
        with open(new, "rb") as source, open(full_path(name), "r+b") as target:
            shutil.copyfileobj(source, target)
            target.truncate()
    except PermissionError:
        delete_file(other)
        raise
    return True


def _prune(top: str) -> None:
    """Remove the empty directories below *top*, and *top* itself when nothing is left in it."""
    for folder, _, _ in os.walk(full_path(top), topdown=False):  # walk-ok: the folder that holds the changes of one run, no checkout
        with contextlib.suppress(OSError):
            os.rmdir(folder)


def _shown(path: "str | None") -> str:
    """*path* as a person writes it and git reads it, without the prefix for long paths."""
    return (path or "").removeprefix("\\\\?\\")


@contextlib.contextmanager
def _undisturbed() -> Generator[None]:
    """Ctrl+C waits for the end of the block. A second one, pressed while the changes were coming back, used to leave all of them out."""
    pressed: list[int] = []
    if threading.current_thread() is not threading.main_thread():  # only the main thread gets the signal, and may say what it does
        yield
        return
    before = signal.signal(signal.SIGINT, lambda number, frame: pressed.append(number))
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, signal.default_int_handler if before is None else before)
    if pressed:
        raise KeyboardInterrupt


def _shell_word(name: str) -> str:
    """*name* as one argument, in a spelling that a POSIX shell, PowerShell and, for ordinary names, cmd share."""
    if re.fullmatch(r"[\w./+:-]+", name):
        return name
    return f"'{name}'" if re.search(r'["$`]', name) else f'"{name}"'


def print_banner(headline: str, names: Collection[str], patch: Path, files: str, ending: str = "") -> None:
    line = "=" * 78
    listing = "".join(f"  {name}\n" for name in names)
    complete = f", the complete files in {files}" if os.path.isdir(full_path(files)) else ""
    python = _shell_word(Path(sys.executable).as_posix())
    command = f"{python} -m py_ci_shared.safe_precommit {RESTORE} {_shell_word(patch.as_posix())}"
    if python[0] in "'\"":  # PowerShell takes a quoted first word for a string
        command += f"\nor in PowerShell:\n  & {command}"
    write_text(
        err=True,
        text=f"\n{line}\nsafe-precommit: {headline}\n{listing}Their changes are saved in {patch}{complete}.\nPut them back with:\n  {command}\n"
        "It merges them into what is there now and leaves the index alone. Where both changed the same lines, it writes conflict markers.\n"
        f"{ending}{line}\n\n",
    )
    sys.stderr.flush()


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


def write_down(sfo: ModuleType, patch_dir: str, folder: Path, tree: str, changes: bytes) -> Stash:
    """Write *changes* down, in pre-commit's cache as usual and in *folder*. Nothing is taken out of the working tree yet."""
    second = int(time.time())
    while any(folder.glob(f"*patch{second}-{os.getpid()}*")):  # what an earlier run of this process could not put back
        second += 1
    path = os.path.join(patch_dir, f"patch{second}-{os.getpid()}")
    os.makedirs(patch_dir, exist_ok=True)
    with open(path, "wb") as patch_file:
        patch_file.write(f"The unstaged changes of a run of safe-precommit, measured from its index:\ntree {tree}\n\n".encode("ascii") + changes)
    patch = Patch(sfo, path)
    blocked = _in_the_way(patch.parts)
    if blocked:
        raise sfo.FatalError(
            f"{', '.join(blocked)} is not what git tracks there (a directory where it has a file, or the other way round). Taking the unstaged changes out "
            "would delete it, so no hook ran. Stage that change (`git add -A -- <path>`) or move it away, then try again."
        )
    sfo.logger.warning("Unstaged files detected.")
    sfo.logger.info("Stashing unstaged files to %s.", path)
    copy = folder / f"{RUNNING}{os.path.basename(path)}"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        stash = Stash(sfo, patch, copy, folder)
        os.makedirs(full_path(stash.files), exist_ok=True)  # as long as it is there, a file that is not in it is no missing one
        patch.write(copy, patch.parts)
    except OSError as exc:
        raise sfo.FatalError(f"the unstaged changes have no safe place while the hooks run, so no hook ran: {exc}") from exc
    return stash


def pid_of(path: Path) -> "int | None":
    """The process that wrote a file of this module's folder; None for a file of somebody else."""
    found = re.search(r"patch\d+-(\d+)", path.name)
    return int(found.group(1)) if found else None


def has_ended(path: Path) -> bool:
    """Whether the run that wrote *path* has ended: its process is gone, or a process that started later has its pid."""
    pid = pid_of(path)
    try:
        written = path.stat().st_mtime
    except OSError:  # best-effort: it vanished in this moment, so there is nothing to clean up after
        return False
    if pid is None:
        return False
    alive = _probe_pid(pid, None)
    started = _process_create_time(pid) if alive else None
    return alive is False or (started is not None and started > written + 2)
