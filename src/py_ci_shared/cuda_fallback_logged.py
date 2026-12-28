"""A handler that catches a device failure and silently finishes on the CPU hides a slowdown: say so (log with numbers, ``log_throttle``, a warning) or re-raise.

mlframe's rule "say so when a gate makes a run slower" and CUDA.md (the OOM or driver fault finishes on the CPU kernel and logs a warning) exist because a silent CPU fallback is how a 50x
regression survived for weeks. The rule is a measured one (audit 2026-11-16, findings 54-T8 / G10): 23 handlers in 20 files of mlframe, 2 of 5 judged real; the false positives were all
"logged in an outer handler or earlier in the function", which the narrowing below and the marker cover. The thresholds are the audit author's measurement, not a third-party claim.

* ``cuda-fallback-not-logged`` (ADVISORY, a ratchet): an ``except`` handler whose ``try`` body is GPU work (it mentions ``cupy`` / ``numba.cuda`` / a configurable alias such as ``cp``, or calls a
  ``*_gpu`` / ``*_cuda`` callable) catches a device error type, a broad ``Exception`` / bare ``except``, or a type the gate cannot name (``except tuple(errs):``), and neither logs nor re-raises.
  Logging is a call on ``logger`` / ``log`` / ``logging`` / ``warnings`` or a callable whose name contains ``log`` or ``warn`` (``log_throttle``, ``_log_fallback``); ``raise`` anywhere in the handler counts.
  Handlers that catch only ``ImportError`` / ``ModuleNotFoundError`` / ``AttributeError`` / ``KeyError`` / ``ValueError`` / ``TypeError`` / ``OSError`` / ``LinAlgError`` (a numerical error, not a device fault) are not reported.

Narrowing (the audit's): a handler whose body is only ``pass`` / ``continue`` / a constant is not reported when (a) a sibling handler of the same ``try`` logs, (b) an enclosing ``try`` has a handler
that logs (the inner handler is best-effort inside an outer one that already said so), or (c) the enclosing function logs before the ``try`` ("over budget: already logged above").

A logarithm (``np.log(p)``, ``log_loss``) is no log line. ``except*`` and ``contextlib.suppress`` around GPU work are judged like ``except``.

* ``cuda-fallback-logged-below-warning`` (the same ratchet): the handler does nothing but log at DEBUG or INFO, the ``try`` returns the result of device work
(or stores it under a
  name that is compared with ``None`` below), and the host code below runs instead. Production logging does not show such a line. A function that only
  answers ``None`` or ``False``
  afterwards leaves the fallback to its caller and is not reported; with ``quiet_log_is_silent=True`` a log line below WARNING counts nowhere as logging, and
  it is.

Suppression: ``# fallback-logged-ok: <reason>`` on the ``except`` line or inside the handler; the reason (non-empty) says where the fallback is logged. An empty reason does not suppress.

Usage in a consumer's meta test::

    from py_ci_shared.cuda_fallback_logged import assert_cuda_fallback_logged

    def test_cuda_fallbacks_say_so():
        assert_cuda_fallback_logged("src", min_files=50, baseline_path="the consumer's own baseline file")
"""

from __future__ import annotations

import ast
from ._core.ast_try import TRY_NODES
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple, Optional, Union

from ._core import Baseline, Finding, ImportAliases, child_nodes, nodes_of, scan_python, walk
from ._core.markers import has_marker
from ._core.scopes import own_nodes
from ._core.shared_helpers import ASSIGNMENTS, assigned

__all__ = ["MARKER", "RULE", "RULE_QUIET", "assert_cuda_fallback_logged", "find_cuda_fallback_logged"]

RULE = "cuda-fallback-not-logged"
RULE_QUIET = "cuda-fallback-logged-below-warning"
MARKER = "fallback-logged-ok:"

DEFAULT_GPU_MODULES = ("cupy", "numba.cuda", "cp", "cupyx")
DEFAULT_EXCLUDED_ERRORS = ("ImportError", "ModuleNotFoundError", "AttributeError", "KeyError", "ValueError", "TypeError", "OSError", "LinAlgError")
DEFAULT_BROAD_ERRORS = ("Exception", "BaseException")
DEFAULT_LOG_ROOTS = ("logger", "log", "logging", "warnings", "LOGGER", "LOG", "_logger", "_log")
_GPU_CALLEE = re.compile(r"(^|_)(gpu|cuda|cupy)(_|$)", re.IGNORECASE)
_WORD = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
_LOG_WORDS = frozenset({"log", "logs", "logged", "logger", "logging", "warn", "warns", "warned", "warning", "warnings"})
#: ``log_loss``, ``log_softmax`` and the like are numbers, not log lines.
_MATH_AFTER_LOG = frozenset(
    "loss softmax sigmoid sum prob probs proba likelihood gamma beta det odds ratio returns return density pdf cdf pmf mean normal".split()
)
_MATH = frozenset({"numpy", "np", "math", "cmath", "cupy", "cp", "xp", "jax", "jnp", "torch", "tensorflow", "tf", "scipy", "sklearn", "numba"})
_QUIET_METHODS = frozenset({"debug", "info", "trace"})
_QUIET_LEVELS = frozenset({"DEBUG", "INFO"})
#: A function that asks something about the device computes nothing on it: ``gpu_available``, ``cuda_device_count``, ``gpu_uuid``.
_PROBE_WORDS = frozenset("available availability enabled count info memory free bytes properties name names uuid uuids version supported is has can".split())
_TRIVIAL = (ast.Pass, ast.Continue, ast.Break)
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _name_of(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _name_of(node.value) + "." + node.attr
    return ""


def _caught(handler: ast.ExceptHandler) -> "Optional[list[str]]":
    """The dotted names of the caught types (``""`` for a type the gate cannot name); ``None`` for a bare ``except``."""
    if handler.type is None:
        return None
    nodes = list(handler.type.elts) if isinstance(handler.type, ast.Tuple) else [handler.type]
    return [_name_of(n) for n in nodes]


class _Options(NamedTuple):
    gpu_modules: "tuple[str, ...]"
    excluded: "tuple[str, ...]"
    broad: "tuple[str, ...]"
    log_roots: "tuple[str, ...]"
    quiet_log_is_silent: bool = False


class _Guard(NamedTuple):
    """Device work that a handler, or ``contextlib.suppress``, stands around."""

    body: "list[ast.stmt]"
    around: ast.AST
    caught: "Optional[list[str]]"
    handler: "list[ast.stmt]"
    siblings: "list[ast.ExceptHandler]"
    place: ast.AST
    shown: str


def _words(name: str) -> "list[str]":
    return [word.lower() for word in _WORD.findall(name)]


def _spelled(node: ast.AST) -> str:
    """``logging.getLogger.info`` for ``logging.getLogger("x").info``."""
    if isinstance(node, ast.Call):
        return _spelled(node.func)
    if isinstance(node, ast.Attribute):
        return f"{_spelled(node.value)}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else ""


def _says_log(name: str) -> bool:
    """``log_throttle``, ``_logger``, ``warn_once``; not ``log2``, ``log_loss``, ``catalog``."""
    words = _words(name)
    if "log" in words and _MATH_AFTER_LOG.intersection(words[words.index("log") + 1 :]):
        return False
    return not _LOG_WORDS.isdisjoint(words)


def _is_quiet(call: ast.Call) -> bool:
    """A log line below WARNING: ``logger.debug(...)``, ``log_throttle(..., logging.DEBUG, ...)``."""
    if isinstance(call.func, ast.Attribute) and call.func.attr in _QUIET_METHODS:
        return True
    return any(isinstance(value, ast.Attribute) and value.attr in _QUIET_LEVELS for value in (*call.args, *(keyword.value for keyword in call.keywords)))


class _Judge:
    """The two rules for one file."""

    def __init__(self, tree: ast.Module, options: _Options) -> None:
        self.tree = tree
        self.options = options
        self.aliases = ImportAliases.from_tree(tree)
        self.parents = {id(child): node for node in walk(tree) for child in child_nodes(node)}

    # ---- what a piece of code is ------------------------------------------------------------------------------------

    def _is_gpu_name(self, node: ast.Name) -> bool:
        """The name of a GPU package, also of one that a project module hands on (``from ._compat import cp``)."""
        targets = [f".{target}" for target in self.aliases.qualified_names(node)]
        return any(target.startswith(f".{module}.") or target.endswith(f".{module}") for target in targets for module in self.options.gpu_modules)

    def is_gpu_work(self, body: "Iterable[ast.AST]") -> bool:
        for node in (node for part in body for node in walk(part)):
            if isinstance(node, ast.Name) and self._is_gpu_name(node):
                return True
            if isinstance(node, ast.Call) and _GPU_CALLEE.search(_name_of(node.func).rsplit(".", 1)[-1]):
                return True
        return False

    def is_log_call(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        spelled = _spelled(node.func)
        origins = {target.split(".")[0] for target in self.aliases.qualified_names(node.func)} | {spelled.split(".")[0]}
        if not _MATH.isdisjoint(origins) or not (node.args or node.keywords):  # `np.log(p)`, `from math import log`, `tensor.log()`
            return False
        *receiver, called = spelled.split(".")
        by_logger = any(_words(part)[-1:] in (["log"], ["logger"], ["logging"]) for part in receiver)  # `self._logger.error(...)`, not `log_path.open("w")`
        return spelled.split(".")[0] in self.options.log_roots or by_logger or _says_log(called)

    def _tells(self, statements: "Iterable[ast.AST]") -> bool:
        """Whether something in *statements* logs, by *quiet_log_is_silent* at WARNING or above."""
        calls = [node for statement in statements for node in walk(statement) if self.is_log_call(node)]
        return any(not self.options.quiet_log_is_silent or not _is_quiet(call) for call in calls if isinstance(call, ast.Call))

    def _tells_or_raises(self, statements: "list[ast.stmt]") -> bool:
        return any(isinstance(node, ast.Raise) for statement in statements for node in walk(statement)) or self._tells(statements)

    # ---- the places -------------------------------------------------------------------------------------------------

    def _around(self, node: ast.AST) -> "Iterator[tuple[ast.AST, ast.AST]]":
        """``(statement, parent)`` from *node* up to the function that it is in; the last parent is that function or the module."""
        child, parent = node, self.parents.get(id(node))
        while parent is not None:
            yield child, parent
            if isinstance(parent, _FUNCS):
                return
            child, parent = parent, self.parents.get(id(parent))

    def _was_told_elsewhere(self, guard: _Guard) -> bool:
        """A sibling handler logs, a handler of an enclosing ``try`` does, or the function has logged above."""
        if any(self._tells_or_raises(handler.body) for handler in guard.siblings):
            return True
        parent: ast.AST = self.tree
        for child, parent in self._around(guard.around):
            if isinstance(parent, TRY_NODES) and any(child is s for s in parent.body) and any(self._tells_or_raises(h.body) for h in parent.handlers):
                return True
        line = getattr(guard.around, "lineno", 0)
        return isinstance(parent, _FUNCS) and any(self._tells([node]) for node in walk(parent) if isinstance(node, ast.Call) and node.lineno < line)

    def _runs_after(self, node: ast.AST) -> "list[ast.stmt]":
        """The statements of the function that follow *node*, in its own block and in the blocks around it."""
        out: "list[ast.stmt]" = []
        for child, parent in self._around(node):
            for field in ("body", "orelse", "finalbody"):
                block = getattr(parent, field, None)
                place = next((i for i, statement in enumerate(block) if statement is child), None) if isinstance(block, list) else None
                out.extend(block[place + 1 :] if isinstance(block, list) and place is not None else ())
        return out

    # ---- the rules --------------------------------------------------------------------------------------------------

    def guards(self) -> "Iterator[_Guard]":
        node: ast.AST
        for node in nodes_of(self.tree, *TRY_NODES):
            for handler in getattr(node, "handlers", ()):
                names = _caught(handler)
                shown = "bare except" if names is None else "/".join(name or "<computed type>" for name in names)
                siblings = [other for other in getattr(node, "handlers", ()) if other is not handler]
                yield _Guard(getattr(node, "body", []), node, names, handler.body, siblings, handler, shown)
        for node in nodes_of(self.tree, ast.With):
            for item in getattr(node, "items", ()):
                call = item.context_expr
                if isinstance(call, ast.Call) and call.args and "contextlib.suppress" in self.aliases.qualified_names(call.func):
                    names = [_name_of(arg) for arg in call.args]
                    shown = f"suppress({', '.join(name or '<computed type>' for name in names)})"
                    yield _Guard(getattr(node, "body", []), node, names, [], [], node, shown)

    def _is_excluded(self, guard: _Guard, *more: str) -> bool:
        return bool(guard.caught) and all(name.rsplit(".", 1)[-1] in (*self.options.excluded, *more) for name in guard.caught or ())

    def silent(self, guard: _Guard) -> "Optional[str]":
        """The message for a handler that neither logs nor raises."""
        if self._is_excluded(guard) or self._tells_or_raises(guard.handler):
            return None
        if all(_is_trivial(statement) or self._is_quiet_line(statement) for statement in guard.handler) and self._was_told_elsewhere(guard):
            return None
        kind = "broad" if guard.caught is None or any(name in self.options.broad for name in guard.caught) else "device"
        return (
            f"the {kind} handler `{guard.shown}` around GPU work neither logs nor re-raises: log the fallback with numbers "
            "(log_throttle / logger.warning) or mark `# fallback-logged-ok: <where it is logged>`"
        )

    def _is_quiet_line(self, statement: ast.stmt) -> bool:
        return isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call) and self.is_log_call(statement.value) and _is_quiet(statement.value)

    def quiet(self, guard: _Guard) -> "Optional[str]":
        """The message for a handler that does nothing but log below WARNING, after which the code below computes on the host what the device did not."""
        lines = [statement for statement in guard.handler if not _is_trivial(statement)]
        if not lines or not all(map(self._is_quiet_line, lines)) or self._is_excluded(guard, "NotImplementedError"):
            return None
        below = self._runs_after(guard.around)
        work = self._result_of_device_work(guard.body, below)
        computes = [statement for statement in below if not _is_trivial(statement) and not _returns_a_constant(statement)]
        if work is None or not computes or isinstance(computes[0], ast.Raise) or self.is_gpu_work(below):
            return None
        if self._warns_beside(guard):
            return None
        return (
            f"`{work}` failed on the device, the code below the `{guard.shown}` handler runs instead, and only a log line below WARNING says so: "
            "log the fallback at WARNING or mark `# fallback-logged-ok: <where it is logged>`"
        )

    def _warns_beside(self, guard: _Guard) -> bool:
        """Whether the function logs at WARNING or above outside of the ``try`` and its handlers."""
        function: ast.AST = guard.around
        for _, outer in self._around(guard.around):
            function = outer
        inside = {id(node) for node in walk(guard.around)}
        return any(isinstance(node, ast.Call) and id(node) not in inside and self.is_log_call(node) and not _is_quiet(node) for node in walk(function))

    def _result_of_device_work(self, body: "list[ast.stmt]", below: "list[ast.stmt]") -> "Optional[str]":
        """The device function whose result *body* returns, or stores under a name that *below* compares with ``None``."""
        tested = {
            node.left.id
            for statement in below
            for node in walk(statement)
            if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and getattr(node.comparators[0], "value", 0) is None
        }
        values: "list[ast.AST]" = []
        for node in own_nodes(body, (*_FUNCS, ast.Lambda, ast.ClassDef)):
            if isinstance(node, ast.Return) and node.value is not None:
                values.append(node.value)
            elif isinstance(node, ASSIGNMENTS):
                values.extend(value for target, value in assigned(node) if value is not None and isinstance(target, ast.Name) and target.id in tested)
        calls = (node for value in values for node in walk(value) if isinstance(node, ast.Call))
        return next((_spelled(call.func) for call in calls if self._computes_on_device(call)), None)

    def _computes_on_device(self, call: ast.Call) -> bool:
        spelled = _spelled(call.func)
        words = _words(spelled.rsplit(".", 1)[-1])
        if not _PROBE_WORDS.isdisjoint(words) or ".cuda." in spelled:
            return False
        root = call.func
        while isinstance(root, ast.Attribute):
            root = root.value
        return bool(_GPU_CALLEE.search(spelled.rsplit(".", 1)[-1])) or (isinstance(root, ast.Name) and root is not call.func and self._is_gpu_name(root))


def _is_trivial(statement: ast.stmt) -> bool:
    return isinstance(statement, _TRIVIAL) or (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant))


def _returns_a_constant(statement: ast.stmt) -> bool:
    return isinstance(statement, ast.Return) and (statement.value is None or isinstance(statement.value, ast.Constant))


def _findings_in(tree: ast.Module, rel: str, py_lines: "list[str]", options: _Options) -> "list[Finding]":
    judge = _Judge(tree, options)
    out: "list[Finding]" = []
    for guard in judge.guards():
        if not judge.is_gpu_work(guard.body):
            continue
        rules = ((RULE, judge.silent(guard)), (RULE_QUIET, judge.quiet(guard)))
        rule, message = next(((rule, message) for rule, message in rules if message is not None), (RULE, None))
        line = getattr(guard.place, "lineno", 1)
        if message is not None and not has_marker(py_lines, MARKER, line, getattr(guard.place, "end_lineno", None)):
            out.append(Finding(rel, line, rule, message))
    return out


def find_cuda_fallback_logged(
    root: Union[str, Path],
    *,
    gpu_modules: "tuple[str, ...]" = DEFAULT_GPU_MODULES,
    excluded_errors: "tuple[str, ...]" = DEFAULT_EXCLUDED_ERRORS,
    broad_errors: "tuple[str, ...]" = DEFAULT_BROAD_ERRORS,
    log_roots: "tuple[str, ...]" = DEFAULT_LOG_ROOTS,
    quiet_log_is_silent: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every silent device-failure handler under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for an unreadable file (unless *allow_unparsed*)."""
    scan = scan_python(root, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    options = _Options(gpu_modules, excluded_errors, broad_errors, log_roots, quiet_log_is_silent)
    out = [finding for parsed in scan for finding in _findings_in(parsed.tree, parsed.rel, parsed.lines, options)]
    return sorted(out, key=lambda f: (f.path, f.line))


def assert_cuda_fallback_logged(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    gpu_modules: "tuple[str, ...]" = DEFAULT_GPU_MODULES,
    excluded_errors: "tuple[str, ...]" = DEFAULT_EXCLUDED_ERRORS,
    broad_errors: "tuple[str, ...]" = DEFAULT_BROAD_ERRORS,
    log_roots: "tuple[str, ...]" = DEFAULT_LOG_ROOTS,
    quiet_log_is_silent: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any silent device-failure handler, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_cuda_fallback_logged(
        root,
        gpu_modules=gpu_modules,
        excluded_errors=excluded_errors,
        broad_errors=broad_errors,
        log_roots=log_roots,
        quiet_log_is_silent=quiet_log_is_silent,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )
    guidance = "log the fallback with numbers (log_throttle / logger.warning) or re-raise, or mark the handler `# fallback-logged-ok: <where it is logged>`"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="cuda_fallback_logged", refresh_command="PY_CI_SHARED_REFRESH=cuda_fallback_logged")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} CUDA fallback handler(s) that do not log; {guidance}:\n  " + "\n  ".join(f.render() for f in found))
