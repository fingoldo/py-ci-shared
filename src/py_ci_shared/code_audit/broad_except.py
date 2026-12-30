"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs.

Shared-gate counterpart: py_ci_shared.swallowed_exceptions reports a handler whose whole body is
pass/continue, in production code only. This scanner reports any broad handler without a warning-level
log or re-raise, in every tree, so it stays.
"""

from __future__ import annotations

import ast
from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from .._core.ast_try import TRY_NODES
from .._core.shared_helpers import argument, assigned
from pathlib import Path
from typing import Optional

from ._base import _rel, walk_tree, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, walk_nodes
from .._core.vocabulary import SERIOUS_LOG_METHODS

__all__ = ["scan_broad_except_swallows"]

# --- broad-except swallow (wave 16) -------------------------------------


_LOG_METHODS = SERIOUS_LOG_METHODS | {"warn"}
_DEBUG = frozenset({"debug"})


def _is_log_call(node: ast.AST, methods: frozenset[str], aliases: ImportAliases) -> bool:
    """True for ``logger.<method>(...)`` and for the function imported from its module (``from warnings import warn``); a function of this file that
    happens to be called ``error`` is neither."""
    if not isinstance(node, ast.Call) or not (isinstance(node.func, ast.Attribute) or aliases.is_imported(getattr(node.func, "id", ""))):
        return False
    return aliases.is_called(node, methods)


def _has_log_call(stmts: list[ast.stmt], aliases: ImportAliases, methods: frozenset[str] = _LOG_METHODS) -> bool:
    """True if ``stmts`` contains a logger.warning/error/critical/exception call."""
    return any(_is_log_call(n, methods, aliases) for s in stmts for n in walk_nodes(s))


def _has_raise(stmts: list[ast.stmt]) -> bool:
    """True if ``stmts`` contains a ``raise`` statement (including a bare re-raise)."""
    for s in stmts:
        for n in nodes_of(s, ast.Raise):
            if isinstance(n, ast.Raise):
                return True
    return False


def _has_debug_only_log_call(stmts: list[ast.stmt], aliases: ImportAliases) -> bool:
    """True if ``stmts`` contains a ``logger.debug(...)`` call and no
    warning/error/critical/exception/warn call. Debug is off by default in
    production, so operators still get no signal from it -- but it's a
    materially different (weaker, downgradeable) signal than TRUE silence
    (``except: pass``), since it's visible the moment someone turns debug
    logging on for diagnosis."""
    return not _has_log_call(stmts, aliases) and _has_log_call(stmts, aliases, _DEBUG)


def _is_default_literal(node: Optional[ast.expr]) -> bool:
    """True for a value that is a bare default: no value, a constant (None/True/False/number/str), or an empty container."""
    if node is None or isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.Dict, ast.List, ast.Tuple, ast.Set)):
        return not (node.keys if isinstance(node, ast.Dict) else node.elts)
    return False


def _message_names(stmts: list[ast.stmt], aliases: ImportAliases) -> set[str]:
    """The names that carry the message of a ``logger.debug(...)`` call in ``stmts``: ``text = "Could not ..."; logger.debug(text, exc)``."""
    calls = [n for s in stmts for n in nodes_of(s, ast.Call) if isinstance(n, ast.Call) and _is_log_call(n, _DEBUG, aliases)]
    return {message.id for message in (argument(call, 0, "msg") for call in calls) if isinstance(message, ast.Name)}


def _returns_or_assigns_default(stmts: list[ast.stmt], aliases: ImportAliases) -> bool:
    """True if ``stmts`` return a bare default, or assign one at their own level (``x = None``, ``out[k] = inf``). The text of the log message
    is no default, with a name or without."""
    messages = _message_names(stmts, aliases)
    for s in stmts:
        for n in nodes_of(s, ast.Return):
            if isinstance(n, ast.Return) and _is_default_literal(n.value):
                return True
        if any(_is_default_literal(value) and not (isinstance(target, ast.Name) and target.id in messages) for target, value in assigned(s)):
            return True
    return False


def _is_tolerated_stmt(s: ast.stmt, debug_only: bool, aliases: ImportAliases) -> bool:
    """True if ``s`` may sit in a silent handler: pass/continue/break, or, when the handler's only log is debug, the debug
    call itself and a bare-default return or assignment."""
    if isinstance(s, (ast.Pass, ast.Continue, ast.Break)):
        return True
    # A conditional re-raise (``if x: raise``) leaves the handler silent on the path where ``x`` is false.
    if isinstance(s, ast.If) and not s.orelse and _has_raise(s.body):
        return True
    if not debug_only:
        return False
    if isinstance(s, ast.Expr):
        return _is_log_call(s.value, _DEBUG, aliases)
    if isinstance(s, ast.Return):
        return _is_default_literal(s.value)
    return isinstance(s, (ast.Assign, ast.AnnAssign)) and all(_is_default_literal(value) for _, value in assigned(s))


def _is_silent_swallow(handler: ast.ExceptHandler, aliases: ImportAliases) -> bool:
    """True if the handler body is silent: only pass/continue/return/break
    AND has no log call (of any level, including debug) AND has no re-raise.

    A debug-only log does not make a handler visible when the handler then hands a default back to the caller
    (``except Exception as e: logger.debug(...); return False``): the caller decides on that default, so the
    handler is silent in every production log. Such a handler is silent too.
    """
    if _has_log_call(handler.body, aliases):
        return False
    last = handler.body[-1] if handler.body else None
    if isinstance(last, ast.Raise):
        return False
    debug_only = _has_debug_only_log_call(handler.body, aliases)
    if debug_only and not _returns_or_assigns_default(handler.body, aliases):
        return False
    # If body contains a meaningful side-effect (assign, function call other
    # than logger), it's NOT a silent swallow.
    for s in handler.body:
        if _is_tolerated_stmt(s, debug_only, aliases):
            continue
        if isinstance(s, ast.Return):
            # Only a value-less `return` (or an explicit `return None`/`return False`) is silent.
            # `return {"ok": False, "error": str(e)}` propagates a structured error -- that IS the
            # escalation this scanner asks for, so it must not be reported.
            if s.value is None:
                continue
            if isinstance(s.value, ast.Constant) and (s.value.value is None or s.value.value is False):
                continue
            return False
        return False
    return True


def _is_broad_except(handler: ast.ExceptHandler) -> bool:
    """True if the except clause catches Exception or is bare."""
    if handler.type is None:
        return True
    if isinstance(handler.type, ast.Name) and handler.type.id in {"Exception", "BaseException"}:
        return True
    if isinstance(handler.type, ast.Tuple):
        return any(isinstance(el, ast.Name) and el.id in {"Exception", "BaseException"} for el in handler.type.elts)
    return False


# Best-effort filesystem / process operations whose failure is legitimately
# swallowed in production (the file may not exist, the dir may already be
# cleaned up, the process may have already exited). Suppress the broad-except
# warning when the try body is a single call to one of these.
_BEST_EFFORT_OPS = frozenset(
    {
        # filesystem
        "chmod",
        "unlink",
        "remove",
        "rmdir",
        "makedirs",
        "mkdir",
        "rmtree",
        "close",
        "flush",
        # process
        "kill",
        "terminate",
        "wait",
        # logging / metrics teardown
        "stop",
        "shutdown",
        "join",
    }
)


def _try_body_is_imports_only(try_body: list[ast.stmt]) -> bool:
    """True if every statement in the try body is an Import / ImportFrom
    (optional-dep guard pattern). These broad-except blocks are legitimate
    -- the swallow is the entire point of the import guard."""
    if not try_body:
        return False
    for s in try_body:
        if not isinstance(s, (ast.Import, ast.ImportFrom)):
            return False
    return True


def _try_body_is_best_effort_op(try_body: list[ast.stmt], aliases: ImportAliases) -> bool:
    """True if the try body is a single call (or attribute assignment) to a
    documented best-effort op (``os.chmod``, ``proc.kill``, ``file.close``,
    etc.). These swallows are intentional and don't degrade observability."""
    if len(try_body) != 1:
        return False
    s = try_body[0]
    return isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) and aliases.is_called(s.value, _BEST_EFFORT_OPS)


_DOCUMENTED_RATIONALE_MARKERS = (
    "nosec",
    "opportunistic",
    "best-effort",
    "best effort",
    "fallback",
    "fall back",
    "falls back",
)


def _handler_has_documented_rationale(handler: ast.ExceptHandler, src_lines: list[str]) -> bool:
    """True if the except line itself, or the handler body's own comment/docstring lines, name a
    documented reason the swallow is intentional (a ``# nosec ...`` bandit-suppression comment, or
    the words "opportunistic"/"best-effort" -- this project's own established vocabulary for "this
    path is optional, any failure here is expected and handled by falling through"), OR
    "fallback"/"fall back"/"falls back" -- equally common phrasing for the exact same shape (a GPU
    kernel failing and the handler switching to a CPU path IS the escalation/handling this scanner
    checks for, just narrated as a fallback rather than "best-effort"). A human already made and
    recorded this call; re-flagging it every scan is pure noise, not a new signal. Matches only the
    handler's own line + body span (not the whole enclosing function) so an unrelated
    nosec/opportunistic/fallback comment elsewhere in a large function doesn't accidentally exempt
    a genuinely-undocumented swallow a few lines below it."""
    start = handler.lineno
    end = max((getattr(s, "end_lineno", s.lineno) or s.lineno) for s in handler.body) if handler.body else start
    window = "\n".join(_line_text(src_lines, i) for i in range(start, end + 1)).lower()
    return any(marker in window for marker in _DOCUMENTED_RATIONALE_MARKERS)


def _is_flaggable_handler(handler: ast.ExceptHandler, src_lines: list[str], aliases: ImportAliases) -> bool:
    """True for a broad, silently-swallowing handler with no documented rationale."""
    return _is_broad_except(handler) and _is_silent_swallow(handler, aliases) and not _handler_has_documented_rationale(handler, src_lines)


def _logging_emit_try_ids(tree: ast.AST) -> set[int]:
    """ids of the ``try`` statements inside a ``emit(self, record)`` method: the ``logging.Handler`` contract says a
    handler's emit() must never raise into the logging call, so a swallow there is the required behaviour
    (glossum/llm/benchmark_mode.py:175)."""
    ids: set[int] = set()
    for fn in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        if fn.name == "emit" and any(a.arg == "record" for a in fn.args.args):
            ids.update(id(sub) for sub in walk_tree(fn) if isinstance(sub, TRY_NODES))
    return ids


def scan_broad_except_swallows(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find broad ``except Exception:`` / ``except:`` handlers whose body
    silently passes/continues/returns without any logger.warning/error
    call or re-raise. These are the classic silent-data-drop sites.

    Severity P1 by default; downgrade to Low for import-guard shapes
    detected via the ``ImportError`` / ``ModuleNotFoundError`` exception
    type (those should already short-circuit via the broad-except check,
    but defensive narrowing helps).
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        handler_tries = _logging_emit_try_ids(tree)
        aliases = ImportAliases.from_tree(tree)
        for node in nodes_of(tree, *TRY_NODES):
            if id(node) in handler_tries:
                continue
            # Suppress whole Try if the body is one of the documented-safe
            # shapes (import guard / single best-effort op). The handler
            # body's silent swallow is intentional in these cases.
            if _try_body_is_imports_only(node.body):
                continue
            if _try_body_is_best_effort_op(node.body, aliases):
                continue
            for handler in node.handlers:
                if not _is_flaggable_handler(handler, src_lines, aliases):
                    continue
                kind = "bare except" if handler.type is None else "except Exception"
                findings.append(
                    Finding(
                        check="broad_except_swallow",
                        severity="P1",
                        file=rel,
                        line=handler.lineno,
                        snippet=_line_text(src_lines, handler.lineno),
                        detail=(
                            f"{kind} with silent body (pass/continue/return, "
                            f"no logger.warning/error, no re-raise). "
                            f"Operators get no signal when this fires."
                        ),
                    )
                )

    each_py_file(root, exclude_dirs, visit)
    return findings
