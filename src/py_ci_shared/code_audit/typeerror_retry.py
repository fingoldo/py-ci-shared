"""The same call again with fewer arguments after ``except TypeError``.

``try: model.fit(X, y)`` / ``except TypeError: model.fit(X)`` means "fit may not take y". A ``TypeError`` raised inside ``fit`` looks the same, so a real defect
turns into a second run without the target, the weights or the keyword, and nothing says so.

Reported when the handler calls what the ``try`` body called with a strict subset of its arguments, both results are used the same way, the callee was supplied
by the caller (an estimator method, or a name the module neither imports nor defines), and the handler neither raises nor reads the caught error. A version shim
for a library function (``X.to_pandas(split_blocks=True)`` / ``X.to_pandas()``) is not reported. Decide by signature instead, or re-raise unless the message
names the keyword.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional

from .._core.aliases import ImportAliases
from .._core.ast_try import TRY_NODES
from .._core.node_index import nodes_of
from .._core.shared_helpers import ASSIGNMENTS, assigned, head_name
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, is_line_exempt, module_level_names, walk_nodes

__all__ = ["scan_typeerror_retry_with_fewer_arguments"]

_CHECK = "typeerror_retry_with_fewer_arguments"
_PROTOCOL = frozenset({"fit", "partial_fit", "fit_transform", "fit_predict", "predict", "predict_proba", "decision_function", "transform", "score"})


def _catches_type_error(handler: ast.ExceptHandler) -> bool:
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(isinstance(kind, ast.Name) and kind.id == "TypeError" for kind in kinds)


def _drops_arguments(first: ast.Call, again: ast.Call) -> bool:
    """Whether *again* passes what *first* passed, less something: the positional arguments from the end, or keywords."""
    given, kept = [ast.dump(arg) for arg in first.args], [ast.dump(arg) for arg in again.args]
    named = {f"{kw.arg}={ast.dump(kw.value)}" for kw in first.keywords}
    still = {f"{kw.arg}={ast.dump(kw.value)}" for kw in again.keywords}
    return given[: len(kept)] == kept and still <= named and (len(kept), len(still)) != (len(given), len(named))


def _used_as(statement: ast.stmt) -> "Optional[tuple[str, ast.Call]]":
    """``(what happens to the result, the call)`` for a return, a bare call or an assignment of a call."""
    if isinstance(statement, ASSIGNMENTS):
        # `p = f()`, `p: T = f()` and `p, q = f(), None` all give the result of the call to `p`.
        calls = [(target, value) for target, value in assigned(statement) if isinstance(value, ast.Call)]
        return ("=" + ast.dump(calls[0][0]), calls[0][1]) if len(calls) == 1 else None
    value = getattr(statement, "value", None)
    return (type(statement).__name__, value) if isinstance(statement, (ast.Return, ast.Expr)) and isinstance(value, ast.Call) else None


def _supplied(func: ast.expr, aliases: ImportAliases, defined: "frozenset[str]") -> bool:
    """Whether the callee is an object of the caller: an estimator method, or a name that is neither imported nor defined here."""
    head = head_name(func)
    if isinstance(func, ast.Attribute):
        return func.attr in _PROTOCOL and (head is None or not aliases.is_imported(head))
    return head is not None and not aliases.is_imported(head) and head not in defined


def _retries(node: ast.AST, aliases: ImportAliases, defined: "frozenset[str]") -> "list[ast.ExceptHandler]":
    body = [used for used in map(_used_as, getattr(node, "body")) if used]
    out = []
    for handler in getattr(node, "handlers"):
        inside = [n for stmt in handler.body for n in walk_nodes(stmt)]
        if not _catches_type_error(handler) or any(isinstance(n, ast.Raise) or (isinstance(n, ast.Name) and n.id == handler.name) for n in inside):
            continue
        for again in filter(None, map(_used_as, handler.body)):
            for first in body:
                callee = ast.dump(first[1].func)
                if first[0] == again[0] and callee == ast.dump(again[1].func) and _drops_arguments(first[1], again[1]):
                    if _supplied(first[1].func, aliases, defined):
                        out.append(handler)
    return out


def scan_typeerror_retry_with_fewer_arguments(root: Path, exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS) -> "list[Finding]":
    """Find a call repeated with fewer arguments after ``except TypeError``. P1: a wrong result instead of an error."""
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        tries = list(nodes_of(tree, *TRY_NODES))
        if not tries:
            return
        aliases, defined = ImportAliases.from_tree(tree), module_level_names(tree)
        src_lines = _read_src_lines(py)
        for node in tries:
            for handler in _retries(node, aliases, defined):
                if is_line_exempt(src_lines, handler.lineno, _CHECK):
                    continue
                detail = "the call is repeated with fewer arguments after any TypeError, also one raised inside it; decide by signature, or re-raise unless the message names the argument"
                findings.append(
                    Finding(check=_CHECK, severity="P1", file=_rel(py, root), line=handler.lineno, snippet=_line_text(src_lines, handler.lineno), detail=detail)
                )

    each_py_file(root, exclude_dirs, visit)
    return findings
