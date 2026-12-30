"""A blocking call made while a lock is held: every other thread that wants that lock waits for the I/O to finish.

A ``with <lock>:`` block whose body opens a connection, sends a request, runs a subprocess, sleeps or writes a file turns the
lock into a queue in front of the network. One slow peer then stalls every caller, and a peer that never answers stalls them
forever. The shape that prompted the rule: a connection pool handed out under its lock, so the pool's ``connect`` ran with
every other worker blocked behind it.

Flagged: a ``with`` item whose expression is lock-like, and a call inside its body that is one of:

* ``connect``, ``connect_*``, ``getconn``, ``urlopen`` (by name, on any object);
* anything resolved under ``requests``, ``httpx``, ``socket`` or ``subprocess``;
* ``time.sleep``;
* ``open`` (or ``.open``) with a constant mode that writes (``w``, ``a``, ``x`` or ``+``).

A lock-like expression is a name or attribute ending in ``_lock``, ``Lock``, ``RLock``, ``Condition`` (or equal to ``lock``,
``rlock``, ``condition``), a name the module binds to ``threading.Lock()``/``RLock()``/``Condition()``, or such a constructor
written inline. A call in a nested ``def`` or ``lambda`` is not executed by the block and is not a finding.

Not judged: a lock acquired by a method call (``with pool.acquire():``) and an I/O call hidden behind another function. Those
are left to review, so the gate errs toward silence.

Usage::

    from py_ci_shared.lock_held_across_io import assert_no_lock_held_across_io

    def test_no_lock_held_across_io():
        assert_no_lock_held_across_io(_py_files(REPO / "src"))
"""

from __future__ import annotations

import ast
from ._core.unparse import unparse_stable
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ImportAliases, ParsedFile, child_nodes
from ._core.node_index import nodes_of, parent_map, tree_memo
from ._core.markers import has_marker, own_lines
from ._core.shared_helpers import ASSIGNMENTS, assigned
from ._core.scan import by_line
from ._core.perfile import FileCheck, checked_per_file, run_check, under_check
from typing import Any

__all__ = ["RULE", "assert_no_lock_held_across_io", "find_lock_held_across_io", "is_lock_like", "module_lock_names"]

RULE = "lock-held-across-io"
LOCK_CONSTRUCTORS = frozenset({"Lock", "RLock", "Condition"})
_IO_MODULES = frozenset({"requests", "httpx", "aiohttp", "socket", "subprocess"})
_IO_NAMES = frozenset({"connect", "getconn", "urlopen"})
_WRITE_MODE_CHARS = frozenset("wax+")
#: DB-API calls that go to the server, on a receiver named like a cursor, connection or session.
_DB_METHODS = frozenset({"execute", "executemany", "commit", "fetchone", "fetchall", "fetchmany"})
_DB_RECEIVER = re.compile(r"^_*(?:cur|cursor|conn|connection|session|db)$", re.IGNORECASE)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _last_segment(node: ast.AST) -> str:
    """``self._lock`` -> ``_lock``; ``threading.Lock()`` -> ``Lock``; anything else -> empty."""
    if isinstance(node, ast.Call):
        return _last_segment(node.func)
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Subscript):  # self._locks[key] names the lock family self._locks
        return _last_segment(node.value)
    return ""


def _named_like_a_lock(segment: str) -> bool:
    lowered = segment.lower().lstrip("_")
    return (
        lowered
        in {"lock", "rlock", "condition", "mutex", "sem", "semaphore", "locks", "rlocks", "mutexes", "semaphores"}  # the plurals name a family indexed by a key
        or segment.lower().endswith(("_lock", "_rlock", "_condition", "_mutex", "_sem", "_semaphore", "_locks", "_rlocks", "_mutexes", "_semaphores"))
        or segment.endswith(("Lock", "RLock", "Condition", "Mutex", "Semaphore"))
    )


def _constructor_name(call: ast.Call, aliases: ImportAliases) -> str:
    """The class a constructor call names, resolved through import aliases (``from threading import Lock as L2`` -> ``Lock``)."""
    qualified = aliases.qualified_name(call.func)
    return qualified.rsplit(".", 1)[-1] if qualified else _last_segment(call.func)


def module_lock_names(tree: ast.Module) -> frozenset[str]:
    """See :func:`_module_lock_names`; memoised on the tree, because lock_held_across_io and check_then_act_outside_lock both ask for it."""
    return tree_memo(tree, "lock_held_across_io.module_lock_names", lambda: _module_lock_names(tree))


def _module_lock_names(tree: ast.Module) -> frozenset[str]:
    """Attribute and variable names bound anywhere in the module to a Lock, RLock or Condition constructor, plus the
    names of guard helpers: a function whose body takes such a lock in a ``with``, so ``with self._guard():`` holds it."""
    names: set[str] = set()
    aliases = ImportAliases.from_tree(tree)
    for node in nodes_of(tree, *ASSIGNMENTS):
        for target, value in assigned(node):
            if isinstance(value, ast.Call) and _constructor_name(value, aliases) in LOCK_CONSTRUCTORS and _last_segment(target):
                names.add(_last_segment(target))
    # The with-statements under each function (nested ones under every enclosing function), from one climb of the parent table per
    # with-statement instead of a walk of every function's subtree; the functions are still judged in walk order against the growing name set.
    parents = parent_map(tree)
    withs_in: dict[int, list[ast.AST]] = {}
    for with_node in nodes_of(tree, ast.With, ast.AsyncWith):
        cur = parents.get(id(with_node))
        while cur is not None:
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                withs_in.setdefault(id(cur), []).append(with_node)
            cur = parents.get(id(cur))
    for fn in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        if _takes_a_lock(withs_in.get(id(fn), ()), names):
            names.add(fn.name)
    return frozenset(names)


def _takes_a_lock(withs: Iterable[ast.AST], lock_names: set[str]) -> bool:
    """Whether any of *withs* (the with-statements of one function) holds a lock-like item under the names known so far."""
    known = frozenset(lock_names)
    return any(isinstance(node, (ast.With, ast.AsyncWith)) and any(is_lock_like(item.context_expr, known) for item in node.items) for node in withs)


_NON_THREAD_LOCK = re.compile(r"(?i)(^|_)(file_?lock|flock|advisory_?lock|claim_?lock)$|^(file_?lock|portalocker|fcntl)")
_CROSS_PROCESS_MODULES = frozenset({"filelock", "portalocker", "fcntl", "msvcrt"})


def is_thread_lock(expr: ast.AST, aliases: ImportAliases, lock_names: frozenset[str]) -> bool:
    """True when a lock-like ``with`` item is a thread lock. A cross-process file lock (``FileLock``, ``portalocker``,
    ``fcntl.flock``) or a database advisory claim (``claim_lock``, ``try_claim_lock``) is not: it does not queue threads
    in this process, so the I/O it guards is not a stall of the other threads."""
    if not is_lock_like(expr, lock_names):
        return False
    qualified = aliases.qualified_name(expr.func) if isinstance(expr, ast.Call) else aliases.qualified_name(expr)
    if qualified and qualified.split(".", 1)[0] in _CROSS_PROCESS_MODULES:
        return False
    return not _NON_THREAD_LOCK.search(_last_segment(expr))


def is_lock_like(expr: ast.AST, lock_names: frozenset[str]) -> bool:
    """True when a ``with`` item's expression names a lock (see the module docstring)."""
    if isinstance(expr, ast.Call) and _last_segment(expr.func) in LOCK_CONSTRUCTORS:
        return True
    segment = _last_segment(expr)
    return bool(segment) and (segment in lock_names or _named_like_a_lock(segment))


def _open_writes(call: ast.Call) -> bool:
    """``open(path, "w")`` or ``open(path, mode="ab")``: a constant mode with a write flag."""
    mode: Optional[ast.AST] = call.args[1] if len(call.args) >= 2 else None
    for kw in call.keywords:
        if kw.arg == "mode":
            mode = kw.value
    return isinstance(mode, ast.Constant) and isinstance(mode.value, str) and bool(_WRITE_MODE_CHARS & set(mode.value))


def io_label(call: ast.Call, aliases: ImportAliases) -> Optional[str]:
    """The call's dotted name when it is one of the blocking calls, else ``None``."""
    name = aliases.qualified_name(call.func) or _last_segment(call.func)
    last = name.rsplit(".", 1)[-1]  # an aliased callee (`from urllib.request import urlopen as uo`) is judged by its real name
    if last == "open":
        return f"{name}(write mode)" if _open_writes(call) else None
    if name in ("time.sleep", "asyncio.sleep", "os.system", "os.popen"):
        return name
    if last in ("write_text", "write_bytes"):
        return f"{name}(file write)"
    if last in _DB_METHODS and isinstance(call.func, ast.Attribute) and _DB_RECEIVER.match(_last_segment(call.func.value)):
        return f"{name}(database round trip)"
    if name.split(".", 1)[0] in _IO_MODULES and "." in name:
        return name
    if last in _IO_NAMES or last.startswith("connect_"):
        return name
    return None


def _calls_under(body: list[ast.stmt]) -> Iterator[ast.Call]:
    """Every call the block executes: nested ``def``, ``class`` and ``lambda`` bodies are other scopes and are skipped."""
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, _SCOPES):
            continue
        if isinstance(node, ast.Call):
            yield node
        stack.extend(child_nodes(node))


#: A site where the I/O must stay under the lock (a cross-process file lock whose append would tear without it) says why next to the call.
_REVIEWED_MARKER = "lock-io-ok"


def _asyncio_bound_names(tree: ast.Module, aliases: ImportAliases) -> frozenset[str]:
    """Names (attributes or variables) bound in the module to an ``asyncio.*`` constructor, e.g. ``self.semaphore = asyncio.Semaphore(4)``."""
    names: set[str] = set()
    for node in nodes_of(tree, *ASSIGNMENTS):
        for target, value in assigned(node):
            if isinstance(value, ast.Call) and (aliases.qualified_name(value.func) or "").split(".", 1)[0] == "asyncio" and _last_segment(target):
                names.add(_last_segment(target))
    return frozenset(names)


def _findings_in(parsed: ParsedFile) -> list[Finding]:
    if not nodes_of(parsed.tree, ast.With, ast.AsyncWith):
        return []
    aliases = ImportAliases.from_tree(parsed.tree)
    source_lines = parsed.lines
    lock_names = module_lock_names(parsed.tree)
    asyncio_names = _asyncio_bound_names(parsed.tree, aliases)
    out: list[Finding] = []
    reported: set[int] = set()
    for node in nodes_of(parsed.tree, ast.With, ast.AsyncWith):  # the with-statements, in walk order (the index query, not a walk of every node)
        held = [
            unparse_stable(item.context_expr)
            for item in node.items
            if is_thread_lock(item.context_expr, aliases, lock_names)
            # `async with` on an asyncio primitive yields to the loop and blocks no thread (audit 41-T4).
            and not (isinstance(node, ast.AsyncWith) and _last_segment(item.context_expr) in asyncio_names)
        ]
        if not held:
            continue
        for call in _calls_under(node.body):
            label = io_label(call, aliases)
            if label is None or id(call) in reported or has_marker(source_lines, _REVIEWED_MARKER, *own_lines(call)):
                continue
            reported.add(id(call))
            out.append(
                Finding(
                    parsed.rel,
                    call.lineno,
                    RULE,
                    f"{label} runs while lock {held[0]} is held: every thread waiting for the lock waits for this I/O; "
                    "move the call out of the with-block and keep only the state change under the lock",
                )
            )
    return out


def _find_check(
    files: Iterable[Union[str, Path]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    return under_check(list(files), _findings_in, order=by_line, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


@checked_per_file(_find_check)
def find_lock_held_across_io(
    files: Iterable[Union[str, Path]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every blocking call made under a held lock in *files*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed, and ``UnparsedFilesError`` for a file that cannot be read
    or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(files, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


def _assert_check(
    files: Iterable[Union[str, Path]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: Any) -> "None":
        if found:
            raise AssertionError(
                f"{len(found)} lock-held-across-io finding(s): a blocking call under a lock stalls every thread that needs the lock; accept one with `# lock-io-ok: <reason>`:\n  "
                + "\n  ".join(f.render() for f in found)
            )

    return _find_check(files, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_no_lock_held_across_io(
    files: Iterable[Union[str, Path]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any blocking call made while a lock is held (see the module docstring)."""
    run_check(_assert_check(files, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
