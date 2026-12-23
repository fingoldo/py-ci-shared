"""A gate's PASSED result, remembered on disk until something it depends on changes.

A gate reads files of the repository it was pointed at, and a re-run on an unchanged tree gives the same verdict. The cache key is therefore everything
that decides a gate's verdict: the gate's module and entry, its keyword arguments and budget, this package's version, files and settings, the interpreter
and its installed packages, the digest of every file under the repository root (the ``.git`` directory and cache directories excluded), and which of those
files git lists.

Some gates also read the index, the history, the refs or today's date, which no file shows. They are not in the key, because a commit would then re-run
every gate; :mod:`py_ci_shared._core.inputs` notes what a gate asked for while it ran, and its PASSED is replayed only while the answer is still the same.

Only PASSED is stored. A FAILED or ERROR result is always recomputed, and so is any run with ``refresh`` (it rewrites a baseline on purpose), a gate that
uses the network (its answer can change without a file changing), and one whose arguments name a path outside the repository (its content is not in the
digest). ``PY_CI_SHARED_NO_CACHE=1`` disables the cache; that is also the way to judge again after a change in code outside the repository that a gate
runs without naming it: another package installed in editable mode, or a program such as ``clang-tidy``. Neither is in the key.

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
from typing import Any, Optional

from .. import __version__ as package_version
from .cache_files import cache_home, read_cache_json, user_cache_dir, write_cache_json
from .corpus import git_listing
from .env_values import env_flag
from .errors import CoreError
from .git import GitError, run_git
from .inputs import CLOCK, environment_identity, environment_state, git_repository, utc_now
from .inputs import interpreter_identity as _interpreter_identity
from .source import read_bytes_cached

logger = logging.getLogger(__name__)

NO_CACHE_ENV = "PY_CI_SHARED_NO_CACHE"
_SKIP_DIRS = frozenset(
    {".git", ".claude", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".venv", "venv", "node_modules", ".py_ci_cache"}
)


def enabled() -> bool:
    return not env_flag(NO_CACHE_ENV)


_TREE_DIGESTS: dict[str, str] = {}
_GIT_STATES: dict[str, Optional[str]] = {}


def _file_stat(entry: os.DirEntry) -> tuple[int, int]:
    """(size, modification time) of *entry*, or (-1, -1) when it cannot be stat'ed (a broken link, a file that vanished)."""
    try:
        st = entry.stat()
    except OSError:  # best-effort: a file that vanished or is a broken link gets a fixed marker, so the digest still changes with it
        return -1, -1
    return st.st_size, st.st_mtime_ns


def _stat_entries(path: str, rel_dir: str, out: list) -> None:
    """Append the (relative path, size, mtime) of every file under *path*, in os.walk order (sorted, top-down, no linked directories)."""
    try:
        entries = list(os.scandir(path))
    except OSError:  # best-effort: a directory that cannot be listed contributes no files, the same as os.walk
        return
    # os.walk classifies with is_dir() (following links): a link to a directory is a directory, never a file.
    dirs = sorted((e for e in entries if e.is_dir() and e.name not in _SKIP_DIRS), key=lambda e: e.name)
    files = sorted((e for e in entries if not e.is_dir()), key=lambda e: e.name)
    for e in files:
        size, mtime = _file_stat(e)
        out.append((rel_dir + e.name, size, mtime))
    for e in dirs:
        if not e.is_symlink():  # os.walk does not descend into linked directories
            _stat_entries(e.path, rel_dir + e.name + "/", out)


def _stat_signature(root: Path) -> tuple:
    """(relative path, size, mtime) of every file under *root*, skipping the caches and the git directory. Cheap: no file is read.

    Walks with os.scandir, whose entries carry the size and time from the directory listing on Windows, so a file costs no extra
    system call; the entries and their order are exactly those of the os.walk version this replaced, so existing cache keys stay valid.
    """
    out: list = []
    _stat_entries(os.fspath(root), "", out)
    return tuple(out)


def _listed_by_git(root: Path) -> "list[str]":
    """The corpus names git gives, or why it gave none: ``git add -f`` of an ignored file changes what a gate reads and changes no file."""
    try:
        names = git_listing(root)
    except CoreError as exc:  # best-effort: the gate that lists this root raises the same error, and an ERROR is never remembered
        return [f"<{type(exc).__name__}>"]
    return ["<not a work tree>"] if names is None else names


def tree_digest(root: Path) -> str:
    """A digest of every file under *root* (relative path and content), skipping the caches and the git directory, and of git's listing of it.

    Computed once per process and root: every gate of one run shares it, so the tree is walked and read once, not once per gate.
    A file changed later in the same process is not seen until :func:`forget_tree_digests` is called, which is the cost of
    sharing; code that rewrites files under a repository root in the same process must call it.
    """
    key = root.resolve().as_posix()
    known = _TREE_DIGESTS.get(key)
    if known is not None:
        return known
    digest = hashlib.sha256()
    for rel, _size, _mtime in _stat_signature(root):
        path = root / rel
        try:
            content = read_bytes_cached(path)
        except OSError:
            content = b"<unreadable>"
        digest.update(rel.encode("utf-8", "surrogatepass") + b"\x00" + hashlib.sha256(content).digest())
    digest.update("\0".join(_listed_by_git(root)).encode("utf-8", "surrogatepass"))
    value = digest.hexdigest()
    _TREE_DIGESTS[key] = value
    return value


#: What git can answer without a file changing: the commit, the depth of the clone, every ref and the current branch, the whole index, the worktrees.
_GIT_QUERIES = (
    ("rev-parse", "--is-shallow-repository", "HEAD"),
    ("for-each-ref", "--format=%(refname) %(objectname) %(HEAD)"),
    ("ls-files", "--stage", "-z", "--", ":/"),
    ("worktree", "list", "--porcelain"),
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
    _TREE_DIGESTS.clear()
    _GIT_STATES.clear()


def _outside(repo_root: Path, value: Any) -> bool:
    """Whether *value*, an argument of the gate, names something that exists outside *repo_root*."""
    if isinstance(value, dict):
        return any(_outside(repo_root, v) for v in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_outside(repo_root, v) for v in value)
    if not isinstance(value, (str, os.PathLike)):
        return False
    text = os.fspath(value)
    if text != ".." and "/" not in text and "\\" not in text:
        return False  # a plain word or a file name
    root = repo_root.resolve()
    try:
        path = (root / text).resolve()
        return path != root and root not in path.parents and path.exists()
    except (OSError, ValueError):  # best-effort: a pattern or a sentence, not a path
        return False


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
    """The cache key, or None when this run must not be cached (it uses the network, reads outside the repository, or the cache would be a part of it)."""
    if _kwargs_ask_for_network(kwargs) or _outside(repo_root, kwargs) or _describes_itself(repo_root):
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


def _load(repo_root: Path) -> "dict[str, dict[str, str]]":
    """``{key: {input: its state when the gate passed}}``. An unreadable file and the layout of an older version (a list of keys) read as empty."""
    try:
        data = read_cache_json(_store_path(repo_root))
    except (OSError, ValueError) as exc:
        logger.debug("gate cache not readable, treated as empty: %s", type(exc).__name__)
        return {}
    passed = data.get("passed") if isinstance(data, dict) else None
    return {k: v for k, v in passed.items() if isinstance(v, dict)} if isinstance(passed, dict) else {}


def lookup(repo_root: Path, key: str) -> bool:
    """Whether *key* is recorded as PASSED for this repository, and everything else that run read still says the same."""
    git_state(os.path.realpath(repo_root))  # read before the first gate runs: a commit made meanwhile must not be recorded as the state that was judged
    inputs = _load(repo_root).get(key)
    return inputs is not None and all(state is not None and _input_state(name) == state for name, state in inputs.items())


def record(repo_root: Path, key: str, inputs: Iterable[str] = ()) -> None:
    """Remember *key* as PASSED, with the state of the *inputs* the gate read. A cache that cannot be written costs only the next run's time."""
    states: "dict[str, Optional[str]]" = {}
    for name in sorted(inputs):
        repo = git_repository(name)
        if repo is None or os.path.isdir(repo):  # a repository that is gone again was the gate's own temporary one
            states[name] = _input_state(name)
    if None in states.values():
        return  # the network, or a git that does not answer: nothing could tell later whether the answer is still the same
    passed: "dict[str, dict[str, Any]]" = dict(list(_load(repo_root).items())[-_KEPT:])
    passed.pop(key, None)  # to the end: the oldest entries are the ones dropped
    passed[key] = states
    try:
        write_cache_json(_store_path(repo_root), {"passed": passed})
    except OSError as exc:
        logger.debug("gate cache not written: %s", type(exc).__name__)
