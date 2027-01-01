"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from pathlib import Path

from .._core.node_index import nodes_of
from .._core.shared_helpers import ASSIGNMENTS, assigned
from ._base import _rel, each_py_file, _safe_parse, Finding, _DEFAULT_EXCLUDE_DIRS, _line_text, _read_src_lines, is_line_exempt

__all__ = ["scan_sentinel_guard_mismatch"]

# --- a falsy in-band sentinel meeting a caller guard that tests `is None` ----------------------
#
# A function signals "unknown" or "failed" by returning `0`, `""`, `[]` or `-1` from an except
# handler, while its callers guard with `if X is None`. The sentinel satisfies neither branch of
# that guard, so the failure is indistinguishable from a legitimate value and the guard never
# fires.
#
# Confirmed instances in one audited codebase:
#
# * `wayback_cdx.py` returned `0` for a malformed numPages body. The caller guarded
#   `pages_total is None or (pages_total > 0 and ...)`, which `0` satisfies neither clause of --
#   so one transient HTML error page retired a discovery source PERMANENTLY.
# * A due-count probe returned `0` on exception, turning its own failure into "nothing is due".
#   The accepted fix was, verbatim, to make `None` a third answer.
#
# The same codebase also records two DELIBERATE choices in this space -- `get_count` returning
# `-1` rather than `0`, and a query returning `None` on error against `{}` on empty. Three separate
# occasions of having to reason about the distinction is the argument for checking it mechanically.

_FALSY_SENTINELS: tuple[object, ...] = (0, 0.0, "", -1)


def _returns_falsy_from_except(func: ast.AST) -> list[tuple[object, int]]:
    """Falsy constants returned from inside an `except` handler, with their lines.

    Restricted to except handlers on purpose: a function that returns `0` on the ordinary path is
    returning a number, not signalling anything. It is the FAILURE path returning a value
    indistinguishable from success that this rule is about.
    """
    out: list[tuple[object, int]] = []
    for node in nodes_of(func, ast.ExceptHandler):
        if not isinstance(node, ast.ExceptHandler):
            continue
        for sub in nodes_of(node, ast.Return):
            if not isinstance(sub, ast.Return) or sub.value is None:
                continue
            value = sub.value
            # `return -1` parses as UnaryOp(USub, Constant(1)), never as Constant(-1), so the
            # `-1` sentinel the module header cites as its motivating case never matched.
            if (
                isinstance(value, ast.UnaryOp)
                and isinstance(value.op, ast.USub)
                and isinstance(value.operand, ast.Constant)
                and isinstance(value.operand.value, (int, float))
                and not isinstance(value.operand.value, bool)
            ):
                value = ast.copy_location(ast.Constant(value=-value.operand.value), value)
            if isinstance(value, ast.Constant) and any(value.value is s or (type(value.value) is type(s) and value.value == s) for s in _FALSY_SENTINELS):
                out.append((value.value, sub.lineno))
            elif isinstance(value, (ast.List, ast.Dict, ast.Tuple)) and not getattr(value, "elts", getattr(value, "keys", [])):
                out.append(("empty container", sub.lineno))
    return out


def _returns_none_anywhere(func: ast.AST) -> bool:
    """Does this function also return None explicitly? Then `is None` guards are legitimate."""
    for node in nodes_of(func, ast.Return):
        if isinstance(node, ast.Return):
            if node.value is None:
                return True
            if isinstance(node.value, ast.Constant) and node.value.value is None:
                return True
    return False


def _is_none_guards(tree: ast.AST) -> dict[str, int]:
    """{name: line} for every `X is None` / `X is not None` guard, keyed by the name tested."""
    guards: dict[str, int] = {}
    for node in nodes_of(tree, ast.Compare):
        if len(node.ops) != 1:
            continue
        if not isinstance(node.ops[0], (ast.Is, ast.IsNot)):
            continue
        right = node.comparators[0]
        if not (isinstance(right, ast.Constant) and right.value is None):
            continue
        left = node.left
        name = None
        if isinstance(left, ast.Name):
            name = left.id
        elif isinstance(left, ast.Attribute):
            name = left.attr
        if name:
            guards.setdefault(name, node.lineno)
    return guards


def _assigned_from_call(tree: ast.AST) -> dict[str, set[str]]:
    """{callee name: names it was assigned to} -- `pages = fetch_pages()` -> {"fetch_pages": {"pages"}}."""
    out: dict[str, set[str]] = {}
    for node in nodes_of(tree, *ASSIGNMENTS):
        for target, value in assigned(node):
            callee = value.func if isinstance(value, ast.Call) else None
            name = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", None)
            bound = getattr(target, "attr", getattr(target, "id", None))
            if name and bound:
                out.setdefault(name, set()).add(bound)
    return out


def _sentinel_returners_in(tree: ast.Module, rel: str) -> dict[str, tuple[str, object, int]]:
    """``{function name: (file, sentinel, line)}`` for the functions in *tree* that return a falsy sentinel from except."""
    out: dict[str, tuple[str, object, int]] = {}
    for func in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        if _returns_none_anywhere(func):
            continue
        sentinels = _returns_falsy_from_except(func)
        if sentinels:
            value, line = sentinels[0]
            out[func.name] = (rel, value, line)
    return out


def _guards_on_call_results(py: Path, tree: ast.Module, rel: str) -> "list[tuple[str, str, str, int, str]]":
    """``(callee, name, file, line, snippet)`` for the ``is None`` guards in one file whose guarded name comes from a call: the first name of each callee, unless exempt."""
    guards = _is_none_guards(tree)
    if not guards:
        return []
    src_lines = _read_src_lines(py)
    out: "list[tuple[str, str, str, int, str]]" = []
    for callee, names in sorted(_assigned_from_call(tree).items()):
        name = min(names & set(guards), default=None)
        if name is not None and not is_line_exempt(src_lines, guards[name], "sentinel_guard_mismatch"):
            out.append((callee, name, rel, guards[name], _line_text(src_lines, guards[name])))
    return out


def _guard_mismatch_finding(guard: "tuple[str, str, str, int, str]", returned: "tuple[str, object, int]") -> Finding:
    """The finding for one ``is None`` guard on the result of a function that returns a falsy sentinel from except."""
    callee, name, rel, line, snippet = guard
    where, value, ret_line = returned
    return Finding(
        check="sentinel_guard_mismatch",
        severity="P1",
        file=rel,
        line=line,
        snippet=snippet,
        detail=(
            f"`{name}` comes from `{callee}`, which returns {value!r} from an except "
            f"handler ({where}:{ret_line}) and never returns None -- so this `is None` "
            "guard cannot see the failure, and it reads as a legitimate value. Return "
            "None for the failure, or test for the sentinel the function actually uses."
        ),
    )


def scan_sentinel_guard_mismatch(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find failure sentinels a caller's `is None` guard cannot see.

    A function returns `0`/`""`/`[]`/`-1` from an except handler; a caller assigns that result and
    guards it with `is None`. The sentinel passes the guard, so the failure reads as a legitimate
    value -- which is how a transient error page permanently retired a discovery source.

    Not reported when the function ALSO returns `None` somewhere: then `is None` is a guard against
    a real outcome and the falsy return is a second, deliberate answer. That is the shape the
    audited codebase chose twice on purpose.
    """
    sentinel_returners: dict[str, tuple[str, object, int]] = {}
    guards: "list[tuple[str, str, str, int, str]]" = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        rel = _rel(py, root)
        sentinel_returners.update(_sentinel_returners_in(tree, rel))
        guards.extend(_guards_on_call_results(py, tree, rel))

    each_py_file(root, exclude_dirs, visit)
    return [_guard_mismatch_finding(guard, sentinel_returners[guard[0]]) for guard in guards if guard[0] in sentinel_returners]
