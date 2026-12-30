"""One corpus enumerator: what git would commit, or a pruned walk outside git.

Before this module the package enumerated files four ways (``rglob`` in 39 gates, ``os.walk`` in 2, ``git ls-files``
in 4) with seven different skip lists, and at least one matched the skip list against ABSOLUTE path parts, so a
checkout living under a directory named ``build`` or ``venv`` was skipped whole and every gate passed on it
(audit 2026-09-24 ARCH-14, ARCH-15). Local runs also saw venvs, build copies and agent worktrees that CI never had.

Rules here:

* Inside a git work tree the corpus is ``git ls-files -z --cached --others --exclude-standard``: tracked files plus
  untracked-but-not-ignored ones, so a new file is checked before its first commit and ignored output is never read.
  Output is bytes, decoded as UTF-8 with ``surrogateescape`` so an odd filename cannot crash the listing.
* Outside git (or when *root* itself is git-ignored) a walk prunes excluded directories instead of descending.
* Submodule and nested-clone content is never part of the corpus: git lists a submodule as one gitlink and an untracked nested clone as a
  bare directory, and the walk prunes every directory that holds a ``.git`` FILE or DIRECTORY (audit 42-F11).
* A work tree git refuses as "dubious ownership" raises :class:`CorpusError` naming ``safe.directory``; it is never the walk, which would
  read ignored files and nested clones and make two machines disagree.
* Inside a work tree a failed or timed-out ``git ls-files`` raises :class:`CorpusError`; it never silently becomes
  the walk (``PY_CI_SHARED_GIT_TIMEOUT_S`` raises the timeout, see :mod:`py_ci_shared._core.git`).
* :data:`DEFAULT_EXCLUDE` is matched against path components RELATIVE to *root*, in both modes.
* A missing root raises :class:`CorpusError`; it is never an empty, passing scan.
* A directory that cannot be listed raises :class:`CorpusError` too (in git's own listing as well): its files would otherwise be missing from the
  corpus without a word. Not an error: one that is excluded, one that git ignores (a database volume of another user), one that is gone by now.
* Output is sorted, so findings and baselines are deterministic.
* A walk that reads the disk by itself (the code audit, which also scans trees outside git) leaves out what :func:`git_ignored` names.
"""

from __future__ import annotations
from .paths import display_root

import contextlib
import contextvars
import errno
import fnmatch
import logging
import os
import re
import stat
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Optional, Union

from .errors import CorpusError
from .folders import Listing
from .git import GitError, git_text, run_git
from .inputs import git_input, note_input
from .lockstep import in_step, once_in_step, shared_path
from .source import resolve_cached

PathLike = Union[str, "os.PathLike[str]"]

logger = logging.getLogger(__name__)

#: Directory names never part of a source corpus. The union of the seven per-gate lists this replaces
#: (db_transaction_completeness, effect_assertion_parity, llm_call_archive_gate, naive_utcnow, prompt_field_parity,
#: save_failure_markers, value_bearing_asserts) plus repo_hygiene's two cache dirs. value_bearing_asserts' scoping
#: names (``tests``, ``scripts``...) are that gate's policy, not junk, and stay in that gate.
DEFAULT_EXCLUDE: frozenset[str] = frozenset(
    {
        ".benchmarks",
        ".claude",
        ".eggs",
        ".git",
        ".hypothesis",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".venv",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "site-packages",
        "venv",
    }
)


# Roots that git has said ARE a usable work tree and are not themselves ignored. One listing used to cost three git processes and a run
# lists the same few roots 60 or more times; the two probes depend on the repository's shape, not on which files exist, so a positive answer is
# kept. The listing itself (ls-files) is never kept: a gate may write a file and list again. Only a positive answer is stored, so a directory
# that becomes a repository later is still noticed.
_USABLE_ROOTS: set[str] = set()
_USABLE_LOCK = threading.Lock()
#: root -> {name: whether git ignores it}. One run of the code audit asks for the same files dozens of times. A file that is new to this process is asked for; a
#: ``.gitignore`` that changes meanwhile is not noticed.
_IGNORED: dict[str, dict[str, bool]] = {}


def clear_listing_cache() -> None:
    """Forget which roots were found to be usable work trees and which files git ignores (the next listing asks again)."""
    with _USABLE_LOCK:
        _USABLE_ROOTS.clear()
        _IGNORED.clear()


def _git(root: Path, *args: str, stdin: Optional[bytes] = None) -> "Optional[subprocess.CompletedProcess[bytes]]":
    """A git call, or None when git itself is missing. A TIMEOUT is not "no git": it raises :class:`CorpusError`."""
    try:
        return run_git(root, *args, noted=False, stdin=stdin)
    except GitError as exc:
        if exc.timed_out:
            raise CorpusError(f"cannot list the corpus under {display_root(root)}: {exc}") from exc
        return None


_LS_FILES_ATTEMPTS = 3
#: git's warning for a directory it could not read; it lists the rest and exits 0. A directory that has just been removed is not a gap.
_UNLISTED_BY_GIT = re.compile(r"^warning: could not open directory '(.*)': (?!No such file or directory|Not a directory)(.+)$", re.MULTILINE)


def _unlistable(root: Path, directory: str, why: str) -> CorpusError:
    return CorpusError(
        f"cannot list the directory {directory!r} of {display_root(root)} ({why}), so its files would be missing from the corpus. "
        "Make it readable, delete it, or add it to .gitignore"
    )


def _ls_files(root: Path, args: list[str], *, noted: bool, exclude: "frozenset[str]") -> bytes:
    """stdout of ``git ls-files`` in *root*. A timeout, or a non-zero exit with no stderr, is retried up to two more times
    (each retry logged at WARNING with the exit code); anything else, or the last failure, raises :class:`CorpusError`
    naming the exit code, git's stderr (or ``no stderr``) and the working directory. So does a directory git could not read,
    unless a component of its path is in *exclude*."""
    detail = ""
    for attempt in range(1, _LS_FILES_ATTEMPTS + 1):
        try:
            proc = run_git(root, *args, noted=noted, env={"LC_ALL": "C"})  # the warning below is matched in English
        except GitError as exc:
            if not exc.timed_out:
                raise CorpusError(f"git ls-files could not run in the work tree {root}: {exc}; refusing to fall back to a walk") from exc
            detail = f"timed out ({exc}); exit code none"
            transient = True
        else:
            if proc.returncode == 0:
                for unread in _UNLISTED_BY_GIT.finditer(git_text(proc.stderr)):
                    if exclude.isdisjoint(unread.group(1).split("/")):
                        raise _unlistable(root, unread.group(1).rstrip("/"), unread.group(2).strip())
                return proc.stdout
            stderr = git_text(proc.stderr).strip()[:300]
            detail = f"exit code {proc.returncode}, stderr: {stderr or 'no stderr'}"
            transient = not stderr
        if not transient or attempt == _LS_FILES_ATTEMPTS:
            break
        logger.warning("git ls-files in %s failed (attempt %d of %d; %s); retrying", root, attempt, _LS_FILES_ATTEMPTS, detail)
    raise CorpusError(
        f"git ls-files failed in the work tree {root} (cwd {os.getcwd()}): {detail}; refusing to fall back to a walk that would read ignored files"
    )


def _raise_on_dubious_ownership(root: Path, probe: "Optional[subprocess.CompletedProcess[bytes]]") -> None:
    """Raise when git refused *root* because another user owns it (git says it IS a work tree, so the walk would be a wider corpus)."""
    if probe is None or probe.returncode == 0:
        return
    stderr = git_text(probe.stderr)
    if "dubious ownership" in stderr or "safe.directory" in stderr:
        raise CorpusError(
            f"git refuses {root} (dubious ownership); the corpus would silently become a walk that reads ignored files and nested clones. "
            f"Run `git config --global --add safe.directory {root.resolve().as_posix()}`, or pass use_git=False to walk on purpose. "
            f"git said: {stderr.strip()[:300]}"
        )


def _names(stdout: bytes) -> set[str]:
    """The paths of a ``-z`` listing, each once: ``--cached`` and ``--others`` can both list a path in a conflicted state."""
    return {name for name in stdout.decode("utf-8", "surrogateescape").split("\0") if name}


def git_listing(root: Path, *, include_untracked: bool = True, exclude: Iterable[str] = DEFAULT_EXCLUDE) -> Optional[list[str]]:
    """Root-relative POSIX paths git would commit under *root*, or ``None`` when *root* is not usable via git.

    ``None`` covers: git missing, not a work tree, and *root* itself being ignored (then the
    listing would be empty for a reason that has nothing to do with the files). Once git has said *root* IS a work
    tree, a failed or timed-out ``ls-files`` raises :class:`CorpusError`: falling back to the walk would silently
    widen the corpus to ignored build output and submodules (audit 2026-10-03 K-4). Pass ``use_git=False`` to
    :func:`iter_files` to walk on purpose. A work tree git refuses as "dubious ownership" also raises :class:`CorpusError`.
    So does a directory git cannot read, unless its path has a component in *exclude*, which filters nothing else here.
    """
    key = str(root.resolve())
    with _USABLE_LOCK:
        known_usable = key in _USABLE_ROOTS
    if not known_usable:
        probe = _git(root, "rev-parse", "--is-inside-work-tree")
        if probe is None or probe.returncode != 0 or probe.stdout.strip() != b"true":
            _raise_on_dubious_ownership(root, probe)
            return None
        ignored = _git(root, "check-ignore", "-q", ".")
        if ignored is not None and ignored.returncode == 0:
            return None
        with _USABLE_LOCK:
            _USABLE_ROOTS.add(key)
    args = ["ls-files", "-z", "--cached"]
    if include_untracked:
        args += ["--others", "--exclude-standard"]
    # Which files git tracks is a question to the index. Which files the default listing has is part of the gate cache's key already.
    stdout = _ls_files(root, args, noted=not include_untracked, exclude=frozenset(exclude))
    return sorted(_names(stdout))


def _in_another_repository(root: Path, name: str, seen: "dict[str, bool]") -> bool:
    """Whether *name* lies in a clone or a submodule below *root*. What that ignores is its own affair, and git refuses a question about a submodule."""
    folder = name.rpartition("/")[0]
    if folder not in seen:
        seen[folder] = bool(folder) and (os.path.exists(root / folder / ".git") or _in_another_repository(root, folder, seen))
    return seen[folder]


def _ask_what_is_ignored(root: Path, names: "list[str]") -> "set[str]":
    """The files of *names* that git ignores. It is asked about each untracked one: for a list of all ignored files it walks every folder, 165 s on a checkout
    with data."""
    answer = _git(root, "ls-files", "-z", "--cached")
    if answer is not None and answer.returncode == 0:
        tracked = _names(answer.stdout)
        folders: "dict[str, bool]" = {}
        asked = [name for name in names if name not in tracked and not _in_another_repository(root, name, folders)]
        if not asked:
            return set()
        # "." asks for *root* itself. With a tracked file in it git does not ignore the folder, whatever its patterns say.
        question = asked if tracked else [*asked, "."]
        answer = _git(root, "check-ignore", "-z", "--stdin", "--no-index", stdin=b"".join(os.fsencode(name) + b"\0" for name in question))
        if answer is not None and answer.returncode in (0, 1):  # 1: none of them
            ignored = _names(answer.stdout)
            return set() if "." in ignored else ignored
    why = "git cannot be started" if answer is None else git_text(answer.stderr).strip()[:300]
    logger.warning("git does not say which files of %s it ignores (%s), so all of them are read", root, why)
    return set()


def git_ignored(root: Path, names: Iterable[str]) -> frozenset[str]:
    """Those of *names*, files below *root* as root-relative POSIX paths, that git ignores: scratch files and output, which no other checkout has.

    None outside a repository, none of a repository nested in *root*, and none when *root* itself is ignored, because a folder that is named is meant."""
    wanted, base = list(names), resolve_cached(root)
    if not wanted or not any(os.path.exists(folder / ".git") for folder in (base, *base.parents)):
        return frozenset()
    with _USABLE_LOCK:
        known = _IGNORED.setdefault(str(base), {})
    new = [name for name in wanted if name not in known]
    if new:
        ignored = _ask_what_is_ignored(base, new)
        known.update({name: name in ignored for name in new})
    return frozenset(name for name in wanted if known[name])


#: "There is no such file here": it vanished, or its name cannot exist on this file system (a tracked ``a?b`` on Windows).
_ABSENT = frozenset({errno.ENOENT, errno.ENOTDIR, errno.EINVAL, errno.ELOOP, errno.ENAMETOOLONG})


def _ignored_by_git(root: Path, directory: str) -> bool:
    """Whether git ignores *directory*, so that its files are not the repository's (False outside a work tree)."""
    proc = _git(root, "check-ignore", "-q", "--", directory)
    return proc is not None and proc.returncode == 0


def refuse_unlistable(root: Path) -> Callable[[OSError], None]:
    """The ``onerror`` of a corpus walk (``os.walk`` skips what it cannot list): raises :class:`CorpusError`, unless the directory is gone or git ignores it."""

    def refuse(exc: OSError) -> None:
        if exc.errno in _ABSENT:
            return
        directory = relative_posix(exc.filename, root)
        if not _ignored_by_git(root, directory):
            raise _unlistable(root, directory, exc.strerror or type(exc).__name__) from exc

    return refuse


def _walk(root: Path, exclude: frozenset[str]) -> Iterator[str]:
    top = os.path.join(root, "")
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=refuse_unlistable(root)):
        # A directory holding a `.git` FILE (submodule, linked worktree) or DIRECTORY (nested clone, vendored repository) is another
        # repository: git mode never lists its content, so the walk does not either. Only children are judged, never *root* itself.
        dirnames[:] = sorted(d for d in dirnames if d not in exclude and not os.path.exists(os.path.join(dirpath, d, ".git")))
        folder = dirpath[len(top) :].replace(os.sep, "/")
        for name in filenames:
            yield folder + name if not folder or folder[-1] == "/" else f"{folder}/{name}"


def iter_files_pruned(root: PathLike, suffixes: Sequence[str] = (), exclude_dirs: Iterable[str] = DEFAULT_EXCLUDE) -> list[Path]:
    """Sorted files under *root* whose NAME ends with one of *suffixes* (any file when empty), never entering *exclude_dirs*.

    The replacement for ``root.rglob(...)`` and an unpruned ``os.walk(root)``: those descend into ``.claude``, where Claude Code keeps
    its agent worktrees, each a COMPLETE copy of the repository, and a gate handed the repo root then reads every copy (one audit test
    took 19 to 30 minutes with about 20 of them). Directories are pruned before they are entered and only components BELOW *root* are
    judged, so where *root* itself lives never matters. A missing *root* yields an empty list; a directory that cannot be listed and that git
    does not ignore raises :class:`CorpusError`. Symlinked files are NOT listed (as in ``iter_files``).
    """
    base = Path(root)
    skip = frozenset(exclude_dirs)
    ends = tuple(suffixes)
    wanted = [rel for rel in sorted(_walk(base, skip)) if not ends or rel.endswith(ends)]
    # A symlink is not corpus content: its target may sit outside the checkout (audit 51-T1), and iter_files drops it for the same reason.
    folders = Listing() if len(wanted) >= _MANY_FILES else None
    found = (_regular_file(base, rel.split("/"), folders) for rel in wanted)
    return [path for path in found if path is not None]


def _matches(rel: str, patterns: Sequence[str], include_stubs: bool = False) -> bool:
    name = rel.rsplit("/", 1)[-1]
    if include_stubs and name.lower().endswith(PYTHON_SUFFIXES):
        return True
    return any(fnmatch.fnmatchcase(rel if "/" in pat else name, pat) for pat in patterns)


#: The suffixes ``read_source`` decodes as Python. ``include_stubs=True`` matches all of them, case-insensitively (``X.PY`` imports fine on Windows and macOS).
PYTHON_SUFFIXES = (".py", ".pyi", ".pyw")


#: Excluded names that are junk only when untracked. A tracked ``src/pkg/build/m.py`` is a real package, and git says so; dot-directories
#: and ``__pycache__`` stay excluded whatever git tracks.
_SOFT_EXCLUDE = frozenset({"build", "dist", "node_modules", "site-packages", "venv"})


class _TrackedNames:
    """In git mode, which excluded-looking paths are tracked (one extra ``git ls-files --cached``, made only when some path needs it)."""

    def __init__(self, base: Path, git_mode: bool) -> None:
        self._base = base
        self._git_mode = git_mode
        self._tracked: Optional[frozenset[str]] = None

    def exempts(self, rel: str, hit: "frozenset[str]") -> bool:
        if not self._git_mode or not hit <= _SOFT_EXCLUDE:
            return False
        if self._tracked is None:
            shared = _listings()
            tracked = shared.names_below(self._base, False) if shared is not None else None
            self._tracked = frozenset((git_listing(self._base, include_untracked=False) if tracked is None else tracked) or ())
        return rel in self._tracked


def _is_regular_file(path: Path, root: Path) -> bool:
    """A regular file that is not a symlink: one ``lstat`` instead of ``is_file`` plus ``is_symlink`` (two stats per listed file)."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError as exc:
        if exc.errno in _ABSENT:  # best-effort: a path that vanished is not part of the corpus, as is_file() treated it
            return False
        raise _unlistable(root, relative_posix(path.parent, root), exc.strerror or type(exc).__name__) from exc


class _SharedListings:
    """What was listed while a shared pass prepares its checks. The gates of a repository list a dozen of its folders, one inside the other: the files of the
    inner one are those of the outer one that lie in it."""

    def __init__(self) -> None:
        self.files: "dict[Any, list[Path]]" = {}  # the root and the options of iter_files -> what it gave
        self.paths: "dict[str, Path]" = {}  # the one object of each file
        self.places: "dict[str, tuple[str, str]]" = {}  # path -> its real path in the case of the file system, and what sorts it as ``Path`` does
        self._asking = threading.RLock()  # git is asked once, whichever thread comes first
        self._names: "dict[tuple[Path, bool], Optional[list[str]]]" = {}  # (repository, untracked files too) -> what git lists in it

    def from_a_folder_around(self, root: str, options: "tuple[Any, ...]") -> "Optional[list[Path]]":
        """The files of *root* from the listing of a folder around it with the same options; None when there is none, or when that one leaves *root* out."""
        patterns, skip = options[0], options[1]
        if any("/" in pattern for pattern in patterns):  # held against the path below the root
            return None
        outer = root
        while (cut := outer.rfind(os.sep)) > 0:
            outer = outer[:cut]
            known = self.files.get((outer, *options))
            if known is not None:
                between = root[len(outer) + 1 :].split(os.sep)
                if not skip.isdisjoint(between) or os.pardir in between or os.curdir in between or _is_repository_below(outer, between):
                    return None
                start = root + os.sep
                return [path for path in known if os.fspath(path).startswith(start)] or None
        return None

    def names_below(self, base: Path, include_untracked: bool) -> "Optional[list[str]]":
        """What :func:`git_listing` gives for the folder *base* of a repository, from the one listing of all of it; None when that does not say it."""
        folder = resolve_cached(base)
        top = next((one for one in (folder, *folder.parents) if os.path.exists(one / ".git")), None)
        if top is None:
            return None
        if not include_untracked:
            note_input(git_input(os.path.realpath(base)))  # as :func:`git_listing` does: the index can change while the files stay the same
        key = top, include_untracked
        with self._asking:
            if key not in self._names:
                try:
                    self._names[key] = git_listing(top, include_untracked=include_untracked, exclude=())
                except CorpusError:  # best-effort: a folder that git cannot read may lie elsewhere, or be one that the caller leaves out
                    self._names[key] = None
            names = self._names[key]
        if names is None or folder == top:
            return names
        start = folder.relative_to(top).as_posix() + "/"
        found = [name[len(start) :] for name in names if name.startswith(start)]
        if os.name == "nt" and len(found) != sum(name.casefold().startswith(start.casefold()) for name in names):
            return None  # the index has the folder in two spellings
        return found or None


def _is_repository_below(outer: str, between: "list[str]") -> bool:
    """Whether one of the folders on the way down from *outer* is a repository of its own, whose files the listing of *outer* does not have."""
    return any(os.path.exists(os.path.join(outer, *between[:depth], ".git")) for depth in range(1, len(between) + 1))


#: The listings made while a shared pass prepares its checks, and the one ``Path`` of each file in them; ``None`` outside of it, when files may come and go.
_shared_listings: "contextvars.ContextVar[Optional[_SharedListings]]" = contextvars.ContextVar("py_ci_shared_listings", default=None)


def _listings() -> "Optional[_SharedListings]":
    """The listings of the running block, or of the running shared pass, whose gates all judge the repository as it is."""
    return _shared_listings.get() or (once_in_step(_listings, _SharedListings) if in_step() else None)


@contextlib.contextmanager
def listings_shared() -> Iterator[None]:
    """Within the block a directory is listed once for the same question, and a file is one ``Path`` object in every list :func:`iter_files` returns."""
    token = _shared_listings.set(_listings() or _SharedListings())
    try:
        yield
    finally:
        _shared_listings.reset(token)


_MANY_FILES = 50  # from here on it is cheaper to list the folders of the files than to ask about each file


def _regular_file(base: Path, parts: "list[str]", folders: Optional[Listing] = None) -> Optional[Path]:
    """The path of the regular file *parts* below *base*, ``None`` for anything else. The disk is asked once in a :func:`listings_shared` block, and not about
    a file that *folders* shows."""
    shared = _listings()
    if shared is not None:
        start = os.fspath(base)
        # ``os.path.join`` of plain names below a folder, for each of thousands of files
        seen = shared.paths.get(os.sep.join([start, *parts]) if start and start[-1] not in "/\\:" else os.path.join(start, *parts))
        if seen is not None:
            return seen
    path = base.joinpath(*parts)
    regular = None if folders is None else folders.is_regular(os.fspath(path))
    return path if (_is_regular_file(path, base) if regular is None else regular) else None


def is_listed(path: Path) -> bool:
    """Whether a listing of the running :func:`listings_shared` block holds *path*, which makes it a regular file: no need to ask the disk again."""
    shared = _listings()
    return shared is not None and os.fspath(path) in shared.paths


def _share_names(path: Path) -> None:
    """Let a Windows path of Python before 3.12 hold the shared spelling of each folder name.

    Hashing or comparing it makes and keeps a lower-cased copy of every part: 9 MB for the 12,000 files of a large repository."""
    if os.name == "nt" and hasattr(type(path), "_cached_cparts"):
        path._cached_cparts = [sys.intern(part) for part in path._cparts]  # type: ignore[attr-defined]


def one_path(path: PathLike) -> Path:
    """The object that stands for *path* in the running :func:`listings_shared` block; the path itself outside of one."""
    shared = _listings()
    known = None if shared is None else shared.paths.get(os.fspath(path))
    if known is None:
        known = shared_path(path if isinstance(path, Path) else Path(path))
        if shared is not None:
            _share_names(known)
            shared.paths[os.fspath(path)] = known
    return known


def identity_and_order(path: Path) -> "tuple[str, str]":
    """What *path* is told by, its real path in the case of the file system, and what sorts it as ``Path`` does: comparing two of those leaves a list of the
    lower-cased parts in each, 1 KB for every file. Worked out once for each file of a :func:`listings_shared` block."""
    shared, name = _listings(), os.fspath(path)
    known = None if shared is None else shared.places.get(name)
    if known is None:
        try:
            real = resolve_cached(path)
        except (OSError, RuntimeError) as exc:  # best-effort: a symlink loop keeps its spelling, and the file is judged all the same
            logger.debug("could not resolve path, using absolute path: %s", type(exc).__name__)
            real = path.absolute()
        known = os.path.normcase(os.fspath(real)), os.path.normcase(name).replace(os.sep, "\0")  # a NUL sorts before all that a name can hold
        if shared is not None:
            shared.places[name] = known
    return known


def iter_files(
    root: PathLike,
    patterns: Sequence[str] = ("*.py",),
    *,
    exclude: Iterable[str] = DEFAULT_EXCLUDE,
    include_untracked: bool = True,
    use_git: Optional[bool] = None,
    include_stubs: bool = False,
) -> list[Path]:
    """Sorted files under *root* matching any of *patterns*, as absolute-ish ``root / rel`` paths.

    ``include_stubs=True`` (opt-in; the default corpus is unchanged) additionally matches every Python source suffix
    (``.py``, ``.pyi``, ``.pyw``) case-insensitively, so a stub or an ``X.PY`` is part of the corpus (audit 42-F9).

    *patterns* are ``fnmatch`` patterns against the file NAME, or against the root-relative POSIX path when the
    pattern contains ``/``. *exclude* is a set of directory/file names matched against root-relative components
    only; in git mode a TRACKED file under a directory named ``build``, ``dist``, ``venv``, ``node_modules`` or ``site-packages`` is kept
    (it is a real package), dot-directories and ``__pycache__`` are skipped whatever git tracks. ``use_git=None`` picks git when *root* is inside a work tree; ``False`` forces the walk; ``True``
    requires git and raises when it is not available.
    """
    skip = frozenset(exclude)
    shared = _listings()
    if shared is None:
        return _listed(Path(root), patterns, skip, include_untracked=include_untracked, use_git=use_git, include_stubs=include_stubs)
    options = (tuple(patterns), skip, include_untracked, use_git, include_stubs)
    key = (os.fspath(root), *options)
    known = shared.files.get(key)
    if known is None and (inner := shared.from_a_folder_around(key[0], options)) is not None:
        known = shared.files[key] = inner
    if known is None:
        with listings_shared():
            found = _listed(Path(root), patterns, skip, include_untracked=include_untracked, use_git=use_git, include_stubs=include_stubs)
            known = shared.files[key] = [one_path(path) for path in found]
    return list(known)


def _listed(base: Path, patterns: Sequence[str], skip: "frozenset[str]", *, include_untracked: bool, use_git: Optional[bool], include_stubs: bool) -> list[Path]:
    """:func:`iter_files` computed anew."""
    if not base.exists():
        raise CorpusError(f"corpus root does not exist: {base}")
    if not base.is_dir():
        raise CorpusError(f"corpus root is not a directory: {base}")
    rels: Optional[Iterable[str]] = None
    if use_git is not False:
        shared = _listings()
        rels = shared.names_below(base, include_untracked) if shared is not None else None
        if rels is None:
            rels = git_listing(base, include_untracked=include_untracked, exclude=skip)
        if rels is None and use_git:
            raise CorpusError(f"use_git=True but {base} is not a usable git work tree")
    if rels is None:
        rels = _walk(base, skip)
    wanted: "list[list[str]]" = []
    tracked = _TrackedNames(base, rels is not None and use_git is not False)
    for rel in rels:
        parts = rel.split("/")
        if not _matches(rel, patterns, include_stubs):
            continue
        hit = skip.intersection(parts)
        if hit and not tracked.exempts(rel, hit):
            continue
        wanted.append(parts)
    # A tracked file deleted from the work tree is not part of the corpus. A symlink is not either: git lists it, is_file() follows it,
    # and a link to a file outside the checkout would put that file's text into a gate's findings and make the run machine-dependent.
    folders = Listing() if len(wanted) >= _MANY_FILES else None
    out = [("/".join(parts), p) for parts in wanted for p in [_regular_file(base, parts, folders)] if p is not None]
    # sorted on the listing's own POSIX spelling: ``Path.relative_to`` per file was 62 percent of a warm scan (audit 48-F5)
    return [p for _, p in sorted(out, key=lambda item: item[0])]


def _prefix_relative(path: str, root: str) -> Optional[str]:
    """*path* below *root* by plain string slicing, or None when only ``Path`` normalisation can decide.

    The shortcut is taken for the common spelling (the path IS the root plus separators and plain names); a ``.``, ``..`` or empty segment, a root
    ending in a separator, a drive-like ``c:`` segment, a different case or spelling of the root all return None, so ``Path.relative_to`` keeps judging them. A warm
    ``scan_python`` spent 40 percent of its time in ``Path.relative_to`` for files whose relative spelling the listing had just produced (audit 48-F3).
    """
    if not root or not path.startswith(root) or root[-1] in ("/", "\\", ":") or path[len(root) : len(root) + 1] not in ("/", "\\"):
        return None
    if root[0] in "/\\" and (os.sep == "\\" or root[:2] in ("//", "/\\")):  # UNC and rooted-without-drive spellings: Path decides
        return None
    rest = path[len(root) + 1 :].replace("\\", "/")
    if not rest or ":" in rest or any(seg in ("", ".", "..") for seg in rest.split("/")) or (os.sep == "/" and "\\" in path[len(root) :]):
        return None
    return rest


def shown_path(path: PathLike, root: PathLike) -> str:
    """*path* as a message names it: as the caller wrote it, and a full path (what a setting of ``pyproject.toml`` arrives as) relative to *root*."""
    return relative_posix(path, root) if os.path.isabs(path) else Path(path).as_posix()


def relative_posix(path: PathLike, root: Optional[PathLike]) -> str:
    """*path* relative to *root* as POSIX, or the absolute POSIX path when it is not under *root* (never raises)."""
    if root is not None:
        quick = _prefix_relative(os.fspath(path), os.fspath(root))
        if isinstance(quick, str):
            return quick
    p = path if isinstance(path, Path) else Path(path)
    if root is not None:
        try:
            return p.relative_to(Path(root)).as_posix()
        except ValueError:
            try:
                return p.resolve().relative_to(Path(root).resolve()).as_posix()
            except (ValueError, OSError):
                pass
    return p.resolve().as_posix() if not p.is_absolute() else p.as_posix()


def iter_test_modules(root: PathLike, exclude_dirs: Iterable[str] = DEFAULT_EXCLUDE) -> "Iterator[Path]":
    """The ``test_*.py`` files of ``root.rglob``, without what lies under *exclude_dirs*. Above all ``.claude``: it holds agent worktrees, each a
    complete checkout of the repository, whose test suites would be read once more for every worktree."""
    return (path for path in iter_files_pruned(root, (".py",), exclude_dirs) if path.name.startswith("test_"))
