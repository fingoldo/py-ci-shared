"""What a gate's verdict depends on besides the files of the repository: the interpreter and its packages, the state of git, the day, the network.

``gate_cache`` remembers a PASSED result while the tree is unchanged, and the tree says nothing about a staged file, an amended commit, a moved tag or a
review date that has passed since. Nor does it say which programs are installed. The doors through which such facts enter note it here: :func:`py_ci_shared._core.git.run_git`, :func:`utc_now`,
:func:`environment_value` and :func:`find_program`.
The remembered PASS then also carries the state it was reached in, and only the gates that read git or the clock run again when that state changes.

A gate that keeps an answer of git or of the clock for the process (an ``lru_cache``) must call :func:`note_input` where it hands the answer out: the
second gate that asks makes no call of its own.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

__all__ = [
    "CLOCK",
    "NETWORK",
    "collect_inputs",
    "environment_identity",
    "environment_state",
    "environment_value",
    "find_program",
    "git_input",
    "git_repository",
    "interpreter_identity",
    "note_input",
    "utc_now",
]

CLOCK = "clock"
NETWORK = "network"
_GIT = "git:"
_VARIABLE = "env:"
_PROGRAM = "program:"

_LOCK = threading.Lock()
#: One set per running gate. Not a context variable: a gate may ask git from worker threads, which do not inherit the context.
_COLLECTING: list[set[str]] = []


def git_input(repo: str) -> str:
    """The input name for the git state of the repository that *repo* (an absolute, resolved path) is in."""
    return _GIT + repo


def git_repository(name: str) -> "str | None":
    """The path inside a :func:`git_input` name, or None for any other input."""
    return name[len(_GIT) :] if name.startswith(_GIT) else None


def note_input(name: str) -> None:
    """Record that the running gate read *name*. Outside a gate run this does nothing."""
    if _COLLECTING:
        with _LOCK:
            for seen in _COLLECTING:
                seen.add(name)


@contextmanager
def collect_inputs() -> Iterator[set[str]]:
    """The inputs noted, from any thread, while the block runs."""
    seen: set[str] = set()
    with _LOCK:
        _COLLECTING.append(seen)
    try:
        yield seen
    finally:
        with _LOCK:
            _COLLECTING[:] = [other for other in _COLLECTING if other is not seen]


def utc_now() -> datetime:
    """The current time, noted as an input. A gate whose verdict depends on the date asks here, never ``datetime.now`` or ``time.time``."""
    note_input(CLOCK)
    return datetime.now(timezone.utc)


def environment_value(name: str) -> "str | None":
    """The environment variable *name*, which a file of the repository refers to (``-r ${NAME}.txt``), noted as an input."""
    note_input(_VARIABLE + name)
    return os.environ.get(name)


def find_program(name: str) -> "str | None":
    """``shutil.which(name)``, noted as an input: installing or removing a program changes what a gate that runs it can say, and changes no file."""
    note_input(_PROGRAM + name)
    return shutil.which(name)


def environment_state(name: str) -> "str | None":
    """What is behind an input of :func:`environment_value` or :func:`find_program` now, as a digest (a variable may be a secret); None for any other."""
    if name.startswith(_VARIABLE):
        value = os.environ.get(name[len(_VARIABLE) :])
    elif name.startswith(_PROGRAM):
        value = shutil.which(name[len(_PROGRAM) :])
    else:
        return None
    return hashlib.sha256(repr(value).encode("utf-8", "surrogatepass")).hexdigest()


def interpreter_identity() -> str:
    """Implementation and full version: what one Python build parses or reports, another may not."""
    return f"{platform.python_implementation()} {'.'.join(str(part) for part in sys.version_info[:3])}"


_SETTINGS = "PY_CI_SHARED_"
#: Settings that change how a run is started or worded, never what a gate finds.
_NOT_A_VERDICT = frozenset(
    {
        "PY_CI_SHARED_NO_CACHE",
        "PY_CI_SHARED_CLI",
        "PY_CI_SHARED_TRACEBACK",
        "PY_CI_SHARED_WORKERS",
        "PY_CI_SHARED_WORKER_GIB",
        "PY_CI_SHARED_AUDIT_MAX_WORKERS",
        "PY_CI_SHARED_AUDIT_POOL_MIN_BYTES",
        "PY_CI_SHARED_PARSE_CACHE_MB",
        "PY_CI_SHARED_GIT_TIMEOUT_S",
    }
)
#: What a gate does with what it found: it finds the same with and without them.
REFRESH_SETTINGS = frozenset({"PY_CI_SHARED_REFRESH", "PY_CI_SHARED_REFRESH_ALLOW_GROW"})
#: Where the tools that a gate starts look for their settings. A visit that may be remembered starts none, and spelled in another way it is the same folder.
TOOL_SETTINGS = frozenset({"PY_CI_SHARED_DIR"})


def _changed_at(directory: str) -> int:
    try:
        return os.stat(directory).st_mtime_ns
    except OSError:  # best-effort: a path entry that does not exist holds no packages
        return 0


def environment_identity(without: "frozenset[str]" = frozenset()) -> "dict[str, object]":
    """The settings gates read from the environment, but for those named in *without*, and when a package was last installed or removed (each changes its ``site-packages`` directory)."""
    settings = {name: value for name, value in os.environ.items() if name == "CI" or (name.startswith(_SETTINGS) and name not in _NOT_A_VERDICT | without)}
    packages = {entry: _changed_at(entry) for entry in sys.path if os.path.basename(entry) in ("site-packages", "dist-packages")}
    return {"settings": settings, "packages": packages}
