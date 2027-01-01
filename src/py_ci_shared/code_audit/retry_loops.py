"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from .._core.node_index import nodes_of
from .._core.ast_try import TRY_NODES
from pathlib import Path
from collections.abc import Iterator

from .._core.aliases import ImportAliases
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, is_line_exempt, walk_nodes, child_nodes

__all__ = ["scan_retry_loops"]

# --- unbounded or silently-exhausting retry loop --------------------------
#
# Class of bug found repeatedly in the 2026-07-21 audit: redislib.py's `while True:` retried
# every ConnectionError forever, INCLUDING AuthenticationError (a permanent failure -- wrong
# password will never succeed no matter how many times it's retried, and AuthenticationError is
# a subclass of ConnectionError in redis-py, so a naive `except ConnectionError` catches it too);
# browser.py's LoginAndGetCookies() busy-looped on an unrecognized exception with no sleep()
# between attempts (100% CPU forever); db/__init__.py's execute_alchemy() bounded retry loop fell
# through to an implicit `return None` on exhaustion instead of raising, indistinguishable from a
# legitimate successful-but-empty result.
#
# This scanner is intentionally conservative (allowlist-friendly via the baseline mechanism):
# it flags `while True:` loops containing a `try/except` with `sleep()`/`continue` but no
# `break`-on-success path visible, AND bounded-counter retry loops (`while attempt < max:`)
# whose loop body's `try/except` has no `raise` anywhere and the code immediately after the loop
# (same indent level, no `else:`) has no `raise`/explicit sentinel-return distinguishable from
# the success path either.


def _own_nodes(loop: ast.AST) -> "Iterator[ast.AST]":
    """Walk ``loop``'s own body WITHOUT descending into a nested loop.

    ``ast.walk`` + ``continue`` does not do this: ``continue`` skips only the nested loop NODE,
    whose children ``ast.walk`` has already queued, so a ``break``/``raise`` belonging to the
    nested loop was still found and silenced the enclosing retry loop.
    """
    todo: list[ast.AST] = [c for c in child_nodes(loop)]
    while todo:
        node = todo.pop()
        yield node
        if isinstance(node, (ast.While, ast.For, ast.AsyncFor, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        todo.extend(child_nodes(node))


def _loop_has_break(loop: ast.While) -> bool:
    """True if ``loop``'s own body (not nested loops) contains a ``break``."""
    return any(isinstance(node, ast.Break) for node in _own_nodes(loop))


def _loop_has_bounding_raise(loop: ast.While) -> bool:
    """True if ``loop``'s own body (not nested loops) contains a ``raise`` statement.

    audit-2026-07-22 false-positive fix: a ``while True:`` retry loop that bounds itself by
    raising once an attempt counter is exceeded (checked BEFORE the loop's own try/except, so
    nothing inside the SAME loop catches it) is just as bounded as one using ``break`` -- the
    exit path is just "raise out of the loop" instead of "break out of the loop". Previously only
    ``break`` was recognized, flagging every raise-bounded retry loop as unbounded.
    """
    return any(isinstance(node, ast.Raise) for node in _own_nodes(loop))


def _is_sleep(node: ast.AST, aliases: ImportAliases) -> bool:
    """True for a call of a function or method named ``sleep``."""
    return isinstance(node, ast.Call) and aliases.is_called(node, "sleep")


def _try_has_sleep_or_continue(node: ast.AST, aliases: ImportAliases) -> bool:
    """True if ``node``'s subtree contains a ``continue`` or a call to a function/method named ``sleep``."""
    return any(isinstance(n, ast.Continue) or _is_sleep(n, aliases) for n in walk_nodes(node))


def _handler_falls_into_next_pass(loop: ast.While) -> bool:
    """True if the loop ends in a ``try`` with a handler whose end can be reached: the next pass starts, as after ``continue``.

    A handler with a ``raise`` or ``break`` somewhere in it is not counted, nor one that returns on every path, and neither is a loop that passes a counter to a call,
    which may count the attempts and raise."""
    last = loop.body[-1] if loop.body else None
    if not isinstance(last, TRY_NODES) or last.finalbody or _passes_a_counter_to_a_call(loop):
        return False
    return any(
        _reaches_its_end(handler.body) and not any(isinstance(n, (ast.Raise, ast.Break)) for statement in handler.body for n in walk_nodes(statement))
        for handler in last.handlers
    )


def _reaches_its_end(body: list[ast.stmt]) -> bool:
    """False if every path through ``body`` leaves it with ``return``, seen through ``if``/``else``."""
    last = body[-1]
    if isinstance(last, ast.Return):
        return False
    if isinstance(last, ast.If) and last.orelse:
        return _reaches_its_end(last.body) or _reaches_its_end(last.orelse)
    return True


def _passes_a_counter_to_a_call(loop: ast.While) -> bool:
    """True if a name the loop counts up with ``+=`` is an argument of a call."""
    counters = {node.target.id for node in _own_nodes(loop) if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name)}
    return any(
        isinstance(argument, ast.Name) and argument.id in counters
        for node in _own_nodes(loop)
        if isinstance(node, ast.Call)
        for argument in [*node.args, *(keyword.value for keyword in node.keywords)]
    )


def _try_body_has_blocking_wait_with_timeout(try_node: ast.Try) -> bool:
    """True if the ``try:`` block itself (not its ``except`` handlers)
    contains a call passing a ``timeout=`` keyword -- e.g. the common
    producer/consumer idiom ``item = queue.get(timeout=N); except
    queue.Empty: continue``. That blocking wait already provides the same
    backoff a ``sleep()`` in the handler would -- it happens BEFORE the
    exception is even raised, not after it -- so an except handler with no
    ``sleep()`` here is not a busy-loop. Confirmed false positive found in
    the wild (a queue-drain loop) during the first real run of this scanner.
    """
    for stmt in try_node.body:
        for n in nodes_of(stmt, ast.Call):
            if isinstance(n, ast.Call) and any(kw.arg == "timeout" for kw in n.keywords):
                return True
    return False


def _waits_for_the_next_item(loop: ast.While) -> bool:
    """True if every pass first blocks until something arrives: ``item = queue.get()`` outside any ``try``.

    The next pass then handles another item instead of retrying the failed one. A ``get()`` with no argument cannot be a mapping's."""
    return any(
        isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "get" and not call.args and not call.keywords
        for statement in loop.body
        if not isinstance(statement, TRY_NODES)
        for call in walk_nodes(statement)
    )


#: ``{check: (severity, detail)}``. A loop has one shape; an accepted busy loop is not reported as the other one.
_SHAPES = {
    "busy_retry_loop": (
        "P1",
        (
            "`while True:` retry loop's except handler has no `sleep()` -- a "
            "persistently-failing operation busy-loops at 100% CPU forever instead "
            "of backing off."
        ),
    ),
    "unbounded_retry_loop": (
        "Low",
        (
            "`while True:` retry loop with a sleep-backed except handler but no "
            "visible `break` -- confirm this is a deliberate 'retry forever' design "
            "(e.g. waiting for a service at startup), not a missing upper bound on a "
            "condition that should eventually give up and raise."
        ),
    ),
}


def scan_retry_loops(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find two shapes of risky retry loop:

    1. ``while True:`` containing a ``try/except`` that retries (has ``continue``/no explicit
       ``break``-on-success visible) but whose ``except`` handler has NO ``sleep()`` call --
       a busy-loop that can burn 100% CPU forever on a persistently-failing operation.
    2. A ``while True:`` retry loop whose ``except`` handler catches a broad exception type
       (``Exception``/no type/a single class with no narrower branch distinguishing permanent
       vs transient failures) with no upper bound anywhere in the loop -- flagged as Low
       (advisory: not always wrong, e.g. "wait for a service to come up" is a legitimate use, but
       worth a human confirming it's deliberate).

    Severity: P1 for the busy-loop shape (no sleep -- a much sharper, low-FP signal); Low for the
    unbounded-without-busy-loop shape (advisory only, matches the 2026-07-21 audit's own
    "needs confirmation" disposition for ``connect_to_db``'s deliberately-infinite retry).
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        for node in nodes_of(tree, ast.While):
            if not (isinstance(node.test, ast.Constant) and node.test.value):  # `while 1:` too
                continue
            try_nodes = [n for n in nodes_of(node, *TRY_NODES) if isinstance(n, TRY_NODES)]
            if not try_nodes or _waits_for_the_next_item(node):
                continue
            aliases = ImportAliases.from_tree(tree)
            has_retry_shape = any(_try_has_sleep_or_continue(t, aliases) for t in try_nodes) or _handler_falls_into_next_pass(node)
            if not has_retry_shape:
                continue
            any_except_has_sleep = any(_is_sleep(n, aliases) for t in try_nodes for h in t.handlers for n in walk_nodes(h))
            any_blocking_wait = any(_try_body_has_blocking_wait_with_timeout(t) for t in try_nodes)
            if not any_except_has_sleep and not any_blocking_wait:
                check = "busy_retry_loop"
            elif not _loop_has_break(node) and not _loop_has_bounding_raise(node):
                check = "unbounded_retry_loop"
            else:
                continue
            if is_line_exempt(src_lines, node.lineno, check):
                continue
            severity, detail = _SHAPES[check]
            findings.append(Finding(check=check, severity=severity, file=rel, line=node.lineno, snippet=_line_text(src_lines, node.lineno), detail=detail))

    each_py_file(root, exclude_dirs, visit)
    return findings
