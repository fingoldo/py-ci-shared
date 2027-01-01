"""``os.kill(pid, 0)`` asks whether a process is alive on POSIX and sends a Ctrl+C on Windows.

Signal 0 is ``CTRL_C_EVENT`` there, not a question. The call sends a Ctrl+C to the console group that *pid* leads; for a process of another console Python 3.9
to 3.11 goes on to ``TerminateProcess``, and 3.12 and later report the process as gone. A lock that asks this way whether its holder still lives ends the holder
or takes the lock from it (``host_gate_lock`` did both, audit 2026-12-22). The tests of such a probe replace it, so they never see it.

Reported: ``os.kill(x, 0)`` and ``<process>.send_signal(0)``, with the 0 written there or behind a name that is bound once, wherever Windows can get to the
call. Windows does not get there when

* a test keeps it out: ``if sys.platform != "win32":``, the ``else`` of ``if os.name == "nt":``, ``os.name == "posix" and os.kill(pid, 0)``, an earlier
  ``if WINDOWS: return ...``, ``assert os.name == "posix"``, ``@pytest.mark.skipif(sys.platform == "win32", ...)`` or the ``pytestmark`` of a module. The test
  may use ``sys.platform``, ``os.name``, ``platform.system()``, ``hasattr(os, "fork")``, a name bound once to one of them, and a name that says it
  (``IS_WINDOWS``, ``is_posix()``);
* the module imports a POSIX-only module at its top level (``import fcntl``), so Windows cannot load it;
* the call stands in a function that its own module uses only in such places.

Not seen: a signal number that arrives as an argument, and ``os.killpg``, which Windows does not have.

Accepted deliberately with ``# signal-zero-ok: <reason>`` on the line of the call or the line above it.

Usage in a consumer's meta test::

    from py_ci_shared.signal_zero_probe import assert_signal_zero_probe

    def test_no_liveness_probe_by_signal_zero():
        assert_signal_zero_probe("src", min_files=20)
"""

from __future__ import annotations

import ast
import operator
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Callable, Optional, Union

from ._core import DEFAULT_EXCLUDE, Baseline, Finding, ImportAliases, ParsedFile, nodes_of, parent_of, walk
from ._core.markers import marker_hint, marker_reason, own_lines
from ._core.perfile import collected_over
from ._core.shared_helpers import argument, assigned_names, constant_of, final_name, leaves, value_behind

__all__ = ["MARKER", "RULE", "assert_signal_zero_probe", "find_signal_zero_probe"]

RULE = "signal-zero-probe"
MARKER = "signal-zero-ok"

_UNKNOWN = object()
#: What tells the platform -> what it says on Windows.
_ON_WINDOWS = {"os.name": "nt", "sys.platform": "win32", "platform.system()": "Windows"}
#: Names of ``os`` and ``signal`` that Windows lacks, so ``hasattr`` on them asks for the platform.
_POSIX_NAMES = frozenset(
    "fork forkpty getegid geteuid getgid getgroups getpgid getpgrp getsid getuid killpg nice setpgid setsid uname "
    "SIGALRM SIGCHLD SIGCONT SIGHUP SIGKILL SIGQUIT SIGSTOP SIGUSR1 SIGUSR2 alarm pthread_kill setitimer".split()
)
_POSIX_MODULES = frozenset({"fcntl", "grp", "posix", "pty", "pwd", "resource", "syslog", "termios", "tty"})
#: A name that is defined elsewhere is taken at its word.
_SAYS = ((re.compile(r"(?i)(?:^|_|is|on)(?:win|win32|windows|nt)$"), True), (re.compile(r"(?i)(?:^|_|is|on)(?:posix|unix|linux|darwin|mac|macos)$"), False))
_COMPARE: "dict[type, Callable[[Any, Any], bool]]" = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.In: lambda item, container: item in container,
    ast.NotIn: lambda item, container: item not in container,
}
_STRING_METHODS = frozenset({"casefold", "endswith", "lower", "startswith", "strip", "upper"})
#: Mark -> the verdict on its condition that skips the test.
_SKIPS = {"skipif": True, "skipIf": True, "skipUnless": False}
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


class _Windows:
    """What the tests of one module say on Windows, and which of its code Windows gets to."""

    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree
        self.names = ImportAliases.from_tree(tree, scoped=True)
        self._asked: "set[int]" = set()

    def value(self, node: ast.expr) -> Any:
        """The value of *node* on Windows, ``_UNKNOWN`` when it depends on anything but the platform."""
        node = value_behind(node, self.tree)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            items = tuple(self.value(item) for item in node.elts)
            return _UNKNOWN if any(item is _UNKNOWN for item in items) else items
        if isinstance(node, ast.BoolOp):
            return self._combined(node)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            held = self.holds(node.operand)
            return _UNKNOWN if held is None else not held
        return self._compared(node) if isinstance(node, ast.Compare) else self._named(node)

    def holds(self, test: ast.expr) -> Optional[bool]:
        """Whether *test* holds on Windows; None when the platform does not decide it."""
        value = self.value(test)
        return None if value is _UNKNOWN else bool(value)

    def _combined(self, node: ast.BoolOp) -> Any:
        held = [self.holds(value) for value in node.values]
        decides = isinstance(node.op, ast.Or)  # one true part decides an `or`, one false part an `and`
        return decides if decides in held else _UNKNOWN if None in held else not decides

    def _compared(self, node: ast.Compare) -> Any:
        left, right, compare = self.value(node.left), self.value(node.comparators[0]), _COMPARE.get(type(node.ops[0]))
        if len(node.ops) > 1 or compare is None or left is _UNKNOWN or right is _UNKNOWN:
            return _UNKNOWN
        try:
            return compare(left, right)
        except TypeError:  # best-effort: `"nt" in 5` fails on every platform
            return _UNKNOWN

    def _named(self, node: ast.expr) -> Any:
        """What a name, an attribute or a call says on Windows."""
        func = node.func if isinstance(node, ast.Call) else node
        name = f"{self.names.qualified_name(func)}{'()' if isinstance(node, ast.Call) else ''}"
        if name in _ON_WINDOWS:
            return _ON_WINDOWS[name]
        if name == "hasattr()" and isinstance(node, ast.Call):
            asked = constant_of(argument(node, 1), self.tree)
            return False if asked is not None and asked.value in _POSIX_NAMES else _UNKNOWN
        if isinstance(node, ast.Call) and isinstance(func, ast.Attribute) and func.attr in _STRING_METHODS:
            text, given = self.value(func.value), [self.value(arg) for arg in node.args]
            return getattr(text, func.attr)(*given) if isinstance(text, str) and all(isinstance(arg, (str, tuple)) for arg in given) else _UNKNOWN
        return next((said for pattern, said in _SAYS if pattern.search(final_name(func) or "")), _UNKNOWN)

    def gets_to(self, node: ast.AST) -> bool:
        """Whether Windows can run *node*."""
        child, parent = node, parent_of(self.tree, node)
        while parent is not None:
            if self._kept_out(parent, child):
                return False
            child, parent = parent, parent_of(self.tree, parent)
        return not any(name.split(".")[0] in _POSIX_MODULES for stmt in self.tree.body for name in _imported(stmt))

    def _kept_out(self, parent: ast.AST, child: ast.AST) -> bool:
        """Whether *parent* never comes to its *child* on Windows."""
        if isinstance(parent, ast.BoolOp):
            before = parent.values[: [value is child for value in parent.values].index(True)]
            return any(self.holds(value) is isinstance(parent.op, ast.Or) for value in before)
        if isinstance(parent, (ast.If, ast.IfExp)) and child is not parent.test:
            held = self.holds(parent.test)
            if held is not None and not _is_in(child, parent.body if held else parent.orelse):
                return True
        block = next((part for part in _blocks(parent) if _is_in(child, part)), [])
        if isinstance(parent, (*_FUNCTIONS, ast.ClassDef)) and block and (self._skipped(parent.decorator_list) or self._used_elsewhere_only(parent)):
            return True
        return any(name == "pytestmark" and self._skipped([value]) for stmt in block for name, value in assigned_names(stmt)) or self._left_before(child, block)

    def _left_before(self, child: ast.AST, block: "list[ast.stmt]") -> bool:
        """Whether Windows leaves *block* before it comes to its statement *child*."""
        for stmt in block:
            if stmt is child:
                break
            held = self.holds(stmt.test) if isinstance(stmt, (ast.If, ast.Assert)) else None
            if isinstance(stmt, ast.Assert) and held is False:
                return True
            if isinstance(stmt, ast.If) and held is not None and leaves(stmt.body if held else stmt.orelse, self.names):
                return True
        return False

    def _skipped(self, marks: "Iterable[ast.expr]") -> bool:
        """Whether one of the pytest or unittest *marks* skips the test on Windows. A condition in a string is not read."""
        calls = [node for mark in marks for node in nodes_of(mark, ast.Call) if isinstance(node, ast.Call) and node.args and not isinstance(node.args[0], ast.Constant)]
        return any(self.holds(call.args[0]) is _SKIPS.get(final_name(call.func) or "", _UNKNOWN) for call in calls)

    def _used_elsewhere_only(self, definition: "ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef") -> bool:
        """Whether the module uses *definition*, and only where Windows does not get to."""
        if id(definition) in self._asked:  # two helpers that call each other
            return False
        self._asked.add(id(definition))
        inside = {id(node) for node in walk(definition)}
        named = [n for n in nodes_of(self.tree, ast.Name, ast.Attribute) if final_name(n) == definition.name and isinstance(n.ctx, ast.Load)]
        uses = [use for use in named if id(use) not in inside]
        only = bool(uses) and not any(self.gets_to(use) for use in uses)
        self._asked.discard(id(definition))
        return only


def _blocks(node: ast.AST) -> "list[list[ast.stmt]]":
    """The statement lists of *node*."""
    return [part for part in (getattr(node, name, None) for name in ("body", "orelse", "finalbody")) if isinstance(part, list)]


def _is_in(child: ast.AST, part: "ast.AST | list[ast.stmt]") -> bool:
    return any(child is item for item in part) if isinstance(part, list) else child is part


def _imported(stmt: ast.stmt) -> "list[str]":
    if isinstance(stmt, ast.Import):
        return [item.name for item in stmt.names]
    return [stmt.module] if isinstance(stmt, ast.ImportFrom) and stmt.module and not stmt.level else []


def _signal(call: ast.Call, names: ImportAliases) -> Optional[ast.expr]:
    """The signal that *call* sends, None when it sends none."""
    if names.qualified_name(call.func) == "os.kill":
        return argument(call, 1, "signal")
    return argument(call, 0, "sig", "signal") if isinstance(call.func, ast.Attribute) and call.func.attr == "send_signal" else None


def _is_zero(node: Optional[ast.expr], tree: ast.Module) -> bool:
    number = constant_of(node, tree)
    return number is not None and type(number.value) is int and number.value == 0


def _findings_in(parsed: ParsedFile) -> "list[Finding]":
    if "kill" not in parsed.source and "send_signal" not in parsed.source:  # what Windows gets to is dear to work out
        return []
    tree, out = parsed.tree, []
    windows = _Windows(tree)
    for call in nodes_of(tree, ast.Call):
        if not _is_zero(_signal(call, windows.names), tree) or not windows.gets_to(call):
            continue
        reason = marker_reason(parsed.lines, MARKER, *own_lines(call))
        if reason:
            continue
        message = "signal 0 is a Ctrl+C on Windows, not a question whether the process is alive: ask psutil.pid_exists(pid), or OpenProcess on Windows"
        out.append(Finding(parsed.rel, call.lineno, RULE, message + marker_hint(MARKER, reason)))
    return out


def find_signal_zero_probe(
    root: Union[str, Path],
    *,
    exclude: "Iterable[str]" = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every signal 0 under *root* that Windows can get to, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    found, scan = collected_over(root, _findings_in, min_files=min_files, exclude=set(DEFAULT_EXCLUDE) | set(exclude), use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    return sorted(found, key=lambda f: (f.path, f.line))


def assert_signal_zero_probe(
    root: Union[str, Path],
    *,
    exclude: "Iterable[str]" = (),
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_signal_zero_probe(root, exclude=exclude, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = f"ask psutil.pid_exists(pid), or keep Windows away from the call, or mark it `# {MARKER}: <reason>`"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="signal_zero_probe", refresh_command="PY_CI_SHARED_REFRESH=signal_zero_probe")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} {RULE} finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
