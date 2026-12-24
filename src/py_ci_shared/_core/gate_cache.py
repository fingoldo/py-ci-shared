"""A gate's PASSED result, remembered on disk until something it depends on changes.

A gate reads files of the repository it was pointed at, and a re-run on an unchanged tree gives the same verdict. The cache key is therefore everything
that decides a gate's verdict: the gate's module and entry, its keyword arguments and budget, this package's version, files and settings, the interpreter
and its installed packages, what git lists, the content of each listed file, and the size and time of the others under the repository root (ignored output
and data; the ``.git`` directory and cache directories are left out).

Some gates also read the index, the history, the refs or today's date, which no file shows. They are not in the key, because a commit would then re-run
every gate; :mod:`py_ci_shared._core.inputs` notes what a gate asked for while it ran, and its PASSED is replayed only while the answer is still the same.

Only PASSED is stored, with the note of the gate, and only while the files are the ones the digest was made of: one that was edited during the run was
judged as it is now. A FAILED or ERROR result is always recomputed, and so is any run with ``refresh`` (it rewrites a baseline on purpose), a gate that
uses the network (its answer can change without a file changing), and one whose arguments name a path outside the repository or in a folder that is left
out (its content is not in the digest). ``PY_CI_SHARED_NO_CACHE=1`` disables the cache; that is also the way to judge again after a change in code
outside the repository that a gate runs without naming it: another package installed in editable mode, or a program such as ``clang-tidy``. Neither is in
the key.

The cache lives under ``~/.cache/py_ci_shared``, one file per repository (keyed by its resolved path), never in the repository itself: when the home
directory is a folder of the repository, nothing is remembered.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple, Optional, Union

from .. import __version__ as package_version
from .cache_files import cache_home, read_cache_json, user_cache_dir, write_cache_json
from .corpus import git_ignored, git_listing
from .env_values import env_flag
from .errors import CoreError
from .git import GitError, run_git
from .inputs import CLOCK, environment_identity, environment_state, git_repository, utc_now
from .inputs import interpreter_identity as _interpreter_identity
from .paths import is_junction
from .source import read_bytes_cached

logger = logging.getLogger(__name__)

NO_CACHE_ENV = "PY_CI_SHARED_NO_CACHE"
#: Folders that hold caches, installed packages or other checkouts. Of their files the digest has only those that git tracks.
_SKIP_DIRS = frozenset(
    {".git", ".claude", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".venv", "venv", "node_modules", ".py_ci_cache"}
)


def enabled() -> bool:
    return not env_flag(NO_CACHE_ENV)


#: Size and time of a file.
_Stat = tuple[int, int]
_GONE: _Stat = (-1, -1)


class _Tree(NamedTuple):
    """The files of a repository as they were when the first gate of this process asked for their digest."""

    digest: str
    judged: "dict[str, _Stat]"  # the files whose content is in the digest
    beside: "set[str]"  # what else lay in the folders of those files


_TREES: dict[str, _Tree] = {}
_GIT_STATES: dict[str, Optional[str]] = {}


def _file_stat(entry: "Union[os.DirEntry[str], Path]") -> _Stat:
    """(size, modification time) of *entry*, or (-1, -1) when it cannot be stat'ed (a broken link, a file that vanished)."""
    try:
        st = entry.stat()
    except OSError:  # best-effort: a file that vanished or is a broken link gets a fixed marker, so the digest still changes with it
        return _GONE
    return st.st_size, st.st_mtime_ns


def _target(path: str) -> str:
    try:
        return os.readlink(path)
    except OSError:  # best-effort: a link that cannot be read any more has another text than one that can
        return "?"


def _stat_entries(path: str, rel_dir: str, out: list) -> None:
    """Append the (relative path, size, mtime) of every file under *path*, sorted and top-down. A folder that is a link or a junction is not entered: it can
    lead back up, or out to any amount of data. Its target stands for it."""
    try:
        entries = list(os.scandir(path))
    except OSError:  # best-effort: a directory that cannot be listed contributes no files, the same as os.walk
        return
    # As os.walk classifies, with is_dir() (following links): a link to a directory is a directory, never a file.
    dirs = sorted((e for e in entries if e.is_dir() and e.name not in _SKIP_DIRS), key=lambda e: e.name)
    files = sorted((e for e in entries if not e.is_dir()), key=lambda e: e.name)
    for e in files:
        size, mtime = _file_stat(e)
        out.append((rel_dir + e.name, size, mtime))
    for e in dirs:
        if e.is_symlink() or is_junction(e.path):
            out.append((f"{rel_dir}{e.name} -> {_target(e.path)}", *_GONE))
        else:
            _stat_entries(e.path, rel_dir + e.name + "/", out)


def _stat_signature(root: Path) -> tuple:
    """(relative path, size, mtime) of every file under *root*, skipping the caches and the git directory. Cheap: no file is read.

    Walks with os.scandir, whose entries carry the size and time from the directory listing on Windows, so a file costs no extra system call.
    """
    out: list = []
    _stat_entries(os.fspath(root), "", out)
    return tuple(out)


def _in_a_skipped_folder(name: str) -> bool:
    return not _SKIP_DIRS.isdisjoint(name.split("/"))


def _without_untracked_caches(root: Path, names: "list[str]") -> "list[str]":
    """*names* without the files in a skipped folder that git does not track. A tracked package may be called ``venv``, and the gates read it."""
    if not any(map(_in_a_skipped_folder, names)):
        return names
    tracked = set(git_listing(root, include_untracked=False) or ())
    return [name for name in names if name in tracked or not _in_a_skipped_folder(name)]


def _listed_by_git(root: Path) -> "tuple[list[str], Optional[list[str]]]":
    """What git says about the corpus, and the files whose content counts: None when git lists none. ``git add -f`` of an ignored file changes what a gate
    reads and changes no file, so the listing itself is in the digest."""
    try:
        names = git_listing(root)
        return (["<not a work tree>"], None) if names is None else (names, _without_untracked_caches(root, names))
    except CoreError as exc:  # best-effort: the gate that lists this root raises the same error, and an ERROR is never remembered
        return [f"<{type(exc).__name__}>"], None


def _look(root: Path, names: Iterable[str]) -> "tuple[dict[str, _Stat], set[str]]":
    """Size and time of each of *names*, and what else lies in their folders. Read from the listings of the folders: on Windows they hold size and time, so a
    file costs no call of its own."""
    files, others = dict.fromkeys(names, _GONE), set()
    for folder in {name.rpartition("/")[0] for name in files}:
        try:
            entries = list(os.scandir(root / folder))
        except OSError:  # best-effort: a folder that is gone or closed holds none of the files any more, and they are marked as gone
            continue
        for entry in entries:
            name = f"{folder}/{entry.name}" if folder else entry.name
            if name in files:
                files[name] = _file_stat(entry)
            elif entry.name not in _SKIP_DIRS:
                others.add(name)
    # git can spell a name otherwise than the disk does: upper and lower case, composed letters
    files.update({name: _file_stat(root / name) for name, known in files.items() if known == _GONE})
    return files, others


#: A file up to this size is read whole, through the cache that the gates read it from; that cache keeps no larger one.
_READ_WHOLE = 4_000_000


def _content_digest(path: Path, size: int) -> bytes:
    """The digest of one file. A large one is read in blocks: a data file can be larger than the free memory."""
    try:
        if size <= _READ_WHOLE:
            return hashlib.sha256(read_bytes_cached(path)).digest()
        digest = hashlib.sha256()
        with open(path, "rb") as stream:
            for block in iter(lambda: stream.read(2**20), b""):
                digest.update(block)
        return digest.digest()
    except OSError:  # best-effort: a file that nobody can read has this content for every gate, until somebody can
        return b"<unreadable>"


def tree_digest(root: Path) -> str:
    """A digest of what git lists under *root*, the content of those files, and the size and time of the others, skipping the caches and the git directory.
    Where git lists nothing the content of every file counts.

    Computed once per process and root: every gate of one run shares it, so the tree is walked and read once, not once per gate.
    A file changed later in the same process is not seen by the next look-up until :func:`forget_tree_digests` is called, which is the cost of
    sharing; code that rewrites files under a repository root in the same process must call it. :func:`record` looks whether somebody else did.
    """
    key = root.resolve().as_posix()
    known = _TREES.get(key)
    if known is not None:
        return known.digest
    listing, names = _listed_by_git(root)
    on_disk = _stat_signature(root)
    judged, beside = _look(root, [rel for rel, _, _ in on_disk] if names is None else names)
    others = [f"{rel}\0{size}\0{mtime}" for rel, size, mtime in on_disk if rel not in judged]
    digest = hashlib.sha256("\0".join([*listing, *others]).encode("utf-8", "surrogatepass"))
    for rel in sorted(judged):
        digest.update(b"\0" + rel.encode("utf-8", "surrogatepass") + b"\0" + _content_digest(root / rel, judged[rel][0]))
    _TREES[key] = _Tree(digest.hexdigest(), judged, beside)
    return _TREES[key].digest


def _is_still(root: Path, tree: _Tree) -> bool:
    """Whether the files are the ones that *tree* was made of: none changed, and no new one beside them that git does not ignore."""
    judged, beside = _look(root, tree.judged)
    new = beside - tree.beside
    return judged == tree.judged and (not new or new == git_ignored(root, new))


#: What git can answer without a file changing: the commit, the depth of the clone, every ref and the current branch, the whole index, the worktrees,
#: and its configuration, which holds the upstream of a branch and the folder of the hooks.
_GIT_QUERIES = (
    ("rev-parse", "--is-shallow-repository", "HEAD"),
    ("for-each-ref", "--format=%(refname) %(objectname) %(HEAD)"),
    ("ls-files", "--stage", "-z", "--", ":/"),
    ("worktree", "list", "--porcelain"),
    ("config", "--list", "-z"),
)


def git_state(repo: str) -> Optional[str]:
    """A digest of the git state of the repository that the directory *repo* is in, read once per process; None when git cannot be asked."""
    if repo not in _GIT_STATES:
        digest = hashlib.sha256()
        state: Optional[str] = None
        try:
            for query in _GIT_QUERIES:
                proc = run_git(repo, *query, noted=False)
                digest.update(f"{proc.returncode} {len(proc.stdout)} ".encode("ascii") + proc.stdout)
            state = digest.hexdigest()
        except GitError as exc:
            logger.debug("git state not readable, the result is not remembered: %s", exc)
        _GIT_STATES[repo] = state
    return _GIT_STATES[repo]


def _input_state(name: str) -> Optional[str]:
    """What the input *name* says now, or None when nothing can be said about it."""
    if name == CLOCK:
        return utc_now().date().isoformat()
    repo = git_repository(name)
    return environment_state(name) if repo is None else git_state(repo)


def forget_tree_digests() -> None:
    """Drop the tree digests and git states this process remembers, so the next gate walks and reads the tree again."""
    _TREES.clear()
    _GIT_STATES.clear()


def _not_in_the_digest(repo_root: Path, value: Any) -> bool:
    """Whether *value*, an argument of the gate, names something the digest does not show: a path that exists outside *repo_root*, or one in a folder that is
    left out, such as ``.git/hooks``."""
    if isinstance(value, dict):
        return any(_not_in_the_digest(repo_root, v) for v in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_not_in_the_digest(repo_root, v) for v in value)
    if not isinstance(value, (str, os.PathLike)):
        return False
    text = os.fspath(value)
    if text != ".." and "/" not in text and "\\" not in text:
        return False  # a plain word or a file name
    root = repo_root.resolve()
    try:
        path = (root / text).resolve()
        if path != root and root not in path.parents:
            return path.exists()
    except (OSError, ValueError):  # best-effort: a pattern or a sentence, not a path
        return False
    inside = path.relative_to(root).parts
    # a pattern such as "node_modules/" names a folder in order to leave it out
    return not _SKIP_DIRS.isdisjoint(inside) and (len(inside) > 1 or isinstance(value, os.PathLike))


def _kwargs_ask_for_network(kwargs: dict[str, Any]) -> bool:
    return any(key in kwargs and bool(kwargs[key]) for key in ("network", "online", "fetch_remote"))


def _canonical(value: Any) -> Any:
    """A JSON-ready form that does not depend on the process: sets are sorted (a set's iteration order changes with the hash seed), paths are text."""
    if isinstance(value, dict):
        return {str(k): _canonical(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_canonical(v) for v in value), key=lambda item: json.dumps(item, sort_keys=True))
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


#: The lint and type tools whose verdicts a gate can depend on; their installed versions are part of the key (40-F2).
_TOOLS = ("ruff", "mypy", "black")


def _installed_version(name: str) -> Optional[str]:
    from importlib import metadata

    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:  # best-effort: a tool that is not installed has no version to key on
        return None


def _tool_identity() -> dict[str, Optional[str]]:
    """The installed version of each tool in ``_TOOLS``, or None when it is not installed."""
    return {name: _installed_version(name) for name in _TOOLS}


@functools.cache
def _package_identity() -> str:
    """This package: its version, and the size and time of each of its files. An editable install changes without a new version and without a new
    ``site-packages`` directory, so a repaired gate went on replaying what the broken one had passed."""
    files = repr(_stat_signature(Path(__file__).resolve().parents[1]))
    return f"{package_version} {hashlib.sha256(files.encode('utf-8', 'surrogatepass')).hexdigest()}"


def _describes_itself(repo_root: Path) -> bool:
    """Whether the cache would lie in the tree that it describes, as with ``HOME=<repository>/.home``: every record would change the next digest."""
    try:
        return cache_home().resolve().is_relative_to(repo_root.resolve())
    except OSError:  # best-effort: nobody knows the home directory, so there is no cache in the tree or anywhere else
        return False


def key_for(repo_root: Path, module: str, entry: Optional[str], kwargs: dict[str, Any], budget: Optional[float], tree: str) -> Optional[str]:
    """The cache key, or None when this run must not be cached: it uses the network, reads what the digest does not show, or the cache would be a part of it."""
    if _kwargs_ask_for_network(kwargs) or _not_in_the_digest(repo_root, kwargs) or _describes_itself(repo_root):
        return None
    payload = json.dumps(
        {
            "module": module,
            "entry": entry,
            "kwargs": _canonical(kwargs),
            "budget": budget,
            "package": _package_identity(),
            "interpreter": _interpreter_identity(),
            "environment": environment_identity(),
            "tools": _tool_identity(),
            "tree": tree,
            "root": repo_root.as_posix(),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _store_dir() -> Path:
    """The per-user cache directory."""
    return user_cache_dir("py_ci_shared", "gate_cache")


def _store_path(repo_root: Path) -> Path:
    tag = hashlib.sha256(repo_root.resolve().as_posix().encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return _store_dir() / f"{tag}.json"


_KEPT = 500


class Passed(NamedTuple):
    """A gate's PASSED as the cache keeps it."""

    inputs: "dict[str, Optional[str]]"  # what else the gate read, and what that said
    note: str  # what the gate said about its run, for example what it could not check


def _load(repo_root: Path) -> "dict[str, Passed]":
    """What passed, by key. An unreadable file and the layouts of older versions (a list of keys, the inputs alone) read as empty."""
    try:
        data = read_cache_json(_store_path(repo_root))
    except (OSError, ValueError) as exc:
        logger.debug("gate cache not readable, treated as empty: %s", type(exc).__name__)
        return {}
    passed = data.get("passed") if isinstance(data, dict) else None
    entries = passed.items() if isinstance(passed, dict) else ()
    return {key: Passed(e["inputs"], str(e.get("note", ""))) for key, e in entries if isinstance(e, dict) and isinstance(e.get("inputs"), dict)}


def lookup(repo_root: Path, key: str) -> Optional[Passed]:
    """The PASSED recorded for *key* in this repository, if everything else that run read still says the same."""
    git_state(os.path.realpath(repo_root))  # read before the first gate runs: a commit made meanwhile must not be recorded as the state that was judged
    passed = _load(repo_root).get(key)
    if passed is None or any(state is None or _input_state(name) != state for name, state in passed.inputs.items()):
        return None
    return passed


def record(repo_root: Path, key: str, inputs: Iterable[str] = (), note: str = "") -> None:
    """Remember *key* as PASSED, with the state of the *inputs* the gate read and its *note*. A cache that cannot be written costs only the next run's time.

    Nothing is remembered when a file changed since :func:`tree_digest` was asked, by the gate itself or by somebody else: the gate judged the new text and the
    key stands for the old one, and once that came back (another branch, ``git stash``) its defect would have a PASS."""
    tree = _TREES.get(repo_root.resolve().as_posix())
    if tree is None or not _is_still(repo_root, tree):
        logger.debug("the files changed while the gate ran, the result is not remembered")
        forget_tree_digests()
        return
    states: "dict[str, Optional[str]]" = {}
    for name in sorted(inputs):
        repo = git_repository(name)
        if repo is None or os.path.isdir(repo):  # a repository that is gone again was the gate's own temporary one
            states[name] = _input_state(name)
    if None in states.values():
        return  # the network, or a git that does not answer: nothing could tell later whether the answer is still the same
    passed = dict(list(_load(repo_root).items())[-_KEPT:])
    passed.pop(key, None)  # to the end: the oldest entries are the ones dropped
    passed[key] = Passed(states, note)
    try:
        write_cache_json(_store_path(repo_root), {"passed": {k: entry._asdict() for k, entry in passed.items()}})
    except OSError as exc:
        logger.debug("gate cache not written: %s", type(exc).__name__)
