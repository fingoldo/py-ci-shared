"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

from .._core.node_index import nodes_of
from .._core.shared_helpers import argument, assigned
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, is_line_exempt, walk_nodes

__all__ = ["scan_sentinel_cached_as_answer"]

# --- a failure stored in the cache as though it were the answer --------------------------------
#
# The lookup fails, the handler writes the failure value into the cache, and from then on every
# caller is served that failure without the lookup ever being retried. A transient timeout becomes
# a permanent empty answer for the lifetime of the process -- and the longer the cache lives, the
# worse it gets.
#
# The audited codebase had this exact shape: a network probe that returned `None` on error, cached
# by key, so one blip pinned that key to `None` for the whole run. Nothing looked wrong: the cache
# was working perfectly, at storing the wrong thing.
#
# The signature is narrow on purpose:
#
# * the write happens inside an `except` handler, or in the `else`/fallback arm right after one --
#   somewhere the code already knows it is on the failure path.
# * the value written is a failure sentinel: `None`, or an empty container literal.
# * the target looks like a cache: a subscript assignment onto a name containing "cache"/"memo"/
#   "seen"/"store", or a `.set`/`.put`/`.setdefault` call on one.
#
# A negative cache is a real and deliberate technique, which is why the message says to make it
# explicit -- a TTL, or a distinct sentinel a reader can tell from a genuine empty result -- rather
# than claiming the write is always wrong.

_CACHE_HINTS = ("cache", "memo", "store", "seen", "lookup", "registry")
_WRITE_METHODS = frozenset({"set", "put", "setdefault", "store", "save"})


def _is_failure_sentinel(node: ast.expr) -> str | None:
    """The sentinel this expression is, if it is one: `None` or an empty container literal."""
    if isinstance(node, ast.Constant) and node.value is None:
        return "None"
    if isinstance(node, (ast.List, ast.Tuple)) and not node.elts:
        return "an empty list" if isinstance(node, ast.List) else "an empty tuple"
    if isinstance(node, ast.Dict) and not node.keys:
        return "an empty dict"
    if isinstance(node, ast.Set) and not node.elts:
        return "an empty set"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"list", "dict", "set", "tuple"} and not node.args:
        return f"an empty {node.func.id}"
    return None


def _cache_name(node: ast.expr) -> str | None:
    """The cache-looking name this expression writes to, if it looks like one."""
    if isinstance(node, ast.Name):
        text = node.id
    elif isinstance(node, ast.Attribute):
        text = node.attr
    else:
        return None
    return text if any(hint in text.lower() for hint in _CACHE_HINTS) else None


def _subscript_cache_write(stmt: ast.stmt) -> tuple[str, str] | None:
    """(cache name, sentinel) for the first ``cache[k] = <sentinel>`` that this statement makes."""
    written = [(_cache_name(target.value), _is_failure_sentinel(value)) for target, value in assigned(stmt) if isinstance(target, ast.Subscript)]
    return next(((name, sentinel) for name, sentinel in written if name and sentinel), None)


def _statement_value(stmt: ast.stmt) -> ast.expr | None:
    """The expression an expression, return, assignment or annotated-assignment statement carries."""
    if isinstance(stmt, (ast.Expr, ast.Return, ast.Assign, ast.AnnAssign)):
        return stmt.value
    return None


def _cache_write(stmt: ast.stmt) -> tuple[str, str] | None:
    """(cache name, sentinel) if this statement stores a failure sentinel into a cache."""
    subscript_write = _subscript_cache_write(stmt)
    if subscript_write is not None:
        return subscript_write
    # A `cache.set(k, None)` write counts wherever the call sits -- a bare statement, but also
    # `return cache.set(k, None)` or `ok = cache.set(k, None)`.
    call = _statement_value(stmt)
    if isinstance(call, ast.Call):
        func = call.func
        value = argument(call, 1, "value", "default")
        if isinstance(func, ast.Attribute) and func.attr in _WRITE_METHODS and value is not None and len(call.args) <= 2:
            name = _cache_name(func.value)
            sentinel = _is_failure_sentinel(value)
            if name and sentinel:
                return name, sentinel
    return None


def _sentinel_fallback_arm(node: ast.stmt) -> "list[ast.stmt]":
    """The arm of an ``if`` that runs when a preceding lookup produced a failure sentinel.

    The module header names "or in the ``else``/fallback arm right after one" as part of the
    shape, and the original production defect is exactly this spelling: the handler binds
    ``v = None`` and a following ``if v is None:`` does the caching.
    """
    if not isinstance(node, ast.If):
        return []
    test = node.test
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and _is_failure_sentinel(test.comparators[0]):
        if isinstance(test.ops[0], (ast.Is, ast.Eq)):
            return node.body
        if isinstance(test.ops[0], (ast.IsNot, ast.NotEq)):
            return node.orelse
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return node.body  # `if not value:` -- the falsy-sentinel spelling
    return []


def _failure_path_scopes(tree: ast.AST) -> list[tuple[list[ast.stmt], int, str]]:
    """(scope to search, line of the construct that produced the sentinel, its description) for each failure path."""
    scopes: list[tuple[list[ast.stmt], int, str]] = []
    for node in nodes_of(tree, ast.ExceptHandler, ast.If):
        if isinstance(node, ast.ExceptHandler):
            scopes.append((node.body, node.lineno, "the handler"))
        elif isinstance(node, ast.If):
            arm = _sentinel_fallback_arm(node)
            if arm:
                scopes.append((arm, node.lineno, "the sentinel fallback arm"))
    return scopes


def _is_default(node: ast.expr) -> bool:
    """A failure value: a sentinel, another constant, or a module constant such as ``_DEFAULT_ENCODING``."""
    return _is_failure_sentinel(node) is not None or isinstance(node, ast.Constant) or (isinstance(node, ast.Name) and node.id.isupper())


def _is_broad(handler: ast.ExceptHandler) -> bool:
    return handler.type is None or (isinstance(handler.type, ast.Name) and handler.type.id in {"Exception", "BaseException"})


def _tests_the_name(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.If) and any(isinstance(n, ast.Name) and n.id == name for n in walk_nodes(node.test))


def _kept_defaults(function: ast.AST, module_dicts: frozenset[str]) -> "Iterator[tuple[ast.stmt, str, int]]":
    """``(statement, name, line of the handler)`` where a name that a broad handler binds to a default is stored for later calls.

    Stored means: assigned to a ``global`` name, to an entry of a module-level dict, or to an attribute, later in the same function.
    A store under an ``if`` that tests the name, or after one that leaves the function, is left out: the code tells the default from an answer."""
    bound: list[tuple[str, int, int]] = [
        (target.id, handler.lineno, int(handler.end_lineno or handler.lineno))
        for handler in nodes_of(function, ast.ExceptHandler)
        if _is_broad(handler)
        for statement in handler.body
        if isinstance(statement, ast.Assign) and _is_default(statement.value)
        for target in statement.targets
        if isinstance(target, ast.Name)
    ]
    if not bound:  # as in nearly every function
        return
    nodes = list(walk_nodes(function))
    global_names = {name for node in nodes if isinstance(node, ast.Global) for name in node.names}
    for name, handler_line, end in bound:
        guarded = {id(n) for node in nodes if _tests_the_name(node, name) for n in walk_nodes(node)}
        left_early = [
            int(node.end_lineno or node.lineno)
            for node in nodes
            if isinstance(node, ast.If) and _tests_the_name(node, name) and node.lineno > end and isinstance(node.body[-1], (ast.Return, ast.Raise))
        ]
        for node in nodes:
            if isinstance(node, ast.stmt) and any(node.lineno > line for line in left_early):
                continue
            if not (isinstance(node, ast.Assign) and node.lineno > end and id(node) not in guarded):
                continue
            if not (isinstance(node.value, ast.Name) and node.value.id == name):
                continue
            for target in node.targets:
                if (
                    (isinstance(target, ast.Name) and target.id in global_names)
                    or isinstance(target, ast.Attribute)
                    or (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) and target.value.id in module_dicts)
                ):
                    yield node, name, handler_line


def _module_dict_names(tree: ast.Module) -> frozenset[str]:
    names: set[str] = set()
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        value = getattr(node, "value", None)
        made_dict = isinstance(value, ast.Dict) or (
            isinstance(value, ast.Call) and getattr(value.func, "id", getattr(value.func, "attr", "")) in {"dict", "OrderedDict"}
        )
        if made_dict:
            names.update(target.id for target in targets if isinstance(target, ast.Name))
    return frozenset(names)


def _kept_default_findings(tree: ast.Module, src_lines: list[str], rel: str, seen: set[int]) -> "list[Finding]":
    """The findings for defaults of a broad handler that the function stores afterwards."""
    findings: list[Finding] = []
    module_dicts = _module_dict_names(tree)
    for function in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        for stmt, name, origin_line in _kept_defaults(function, module_dicts):
            if id(stmt) in seen or is_line_exempt(src_lines, stmt.lineno, "sentinel_cached_as_answer"):
                continue
            seen.add(id(stmt))
            findings.append(
                Finding(
                    check="sentinel_cached_as_answer",
                    severity="P1",
                    file=rel,
                    line=stmt.lineno,
                    snippet=_line_text(src_lines, stmt.lineno),
                    detail=(
                        f"`{name}` is bound to a default by the broad handler at line {origin_line} and stored here, so one "
                        "failure is kept as the answer for every later call. Store inside the try, or only when the lookup worked."
                    ),
                )
            )
    return findings


def scan_sentinel_cached_as_answer(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a failure sentinel written into a cache from inside an exception handler.

    The lookup fails, the handler caches the failure, and every later caller is served it without
    the lookup ever being retried. One transient timeout then pins that key to `None` for the
    lifetime of the process, and nothing looks wrong -- the cache works perfectly, at storing the
    wrong thing.

    A negative cache is a legitimate technique, so this asks for it to be made explicit (a TTL, or
    a sentinel a reader can tell apart from a genuine empty result) rather than calling every such
    write a defect.
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)

        seen: set[int] = set()
        for body, origin_line, origin_desc in _failure_path_scopes(tree):
            for root_stmt in body:
                for stmt in walk_nodes(root_stmt):
                    if not isinstance(stmt, ast.stmt):
                        continue
                    write = _cache_write(stmt)
                    if write is None or id(stmt) in seen:
                        continue
                    seen.add(id(stmt))
                    name, sentinel = write
                    findings.append(
                        Finding(
                            check="sentinel_cached_as_answer",
                            severity="P1",
                            file=rel,
                            line=stmt.lineno,
                            snippet=_line_text(src_lines, stmt.lineno),
                            detail=(
                                f"{origin_desc} at line {origin_line} writes {sentinel} into "
                                f"`{name}`, so a failed lookup is cached as though it were the answer. "
                                "Every later caller is served that failure and the lookup is never "
                                "retried -- one transient error pins the key for the process's "
                                "lifetime. If a negative cache is intended, give it a TTL or a "
                                "sentinel a reader can tell apart from a genuine empty result."
                            ),
                        )
                    )
        findings.extend(_kept_default_findings(tree, src_lines, rel, seen))

    each_py_file(root, exclude_dirs, visit)
    return findings
