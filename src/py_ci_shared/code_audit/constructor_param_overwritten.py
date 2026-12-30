"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations


import ast

from pathlib import Path
from typing import Any, Optional


from .._core.node_index import nodes_of
from .._core.shared_helpers import assigned, bindings, head_name, target_parts, value_behind
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, _arg_names, each_py_file, _line_text, _read_src_lines, _safe_parse, walk_nodes

__all__ = ["scan_constructor_param_overwritten"]

# --- a constructor argument another method overwrites from configuration -----------------------

#

# `__init__` stores a parameter on `self`; another method of the same class later reassigns that

# same attribute from `cfg()`, the environment, or a module global. The constructor argument is

# therefore ADVISORY -- it holds until the first call that refreshes it.

#

# That is often the intended design (a hot-reloading rate limiter is exactly this), which is why

# this is reported as informational rather than as a defect. What makes it worth reporting at all

# is the test-side consequence, confirmed in the upwork scrapers:

#

#     tb = _TokenBucket(5.0)

#     ...

#     assert tb._tokens < 1.0

#

# `acquire()` self-refreshes the rate from live config on its first call, so the 5.0 was replaced

# by the deployed 50 before anything was measured. Both assertions were measuring the DEPLOYMENT,

# not the object -- and they passed, on a machine whose config happened to make them pass.

#

# This is `CLAUDE.md`'s "a fix in a default is not a fix if a caller overrides it" seen from the

# mirror side: here the object overrode the test.

#

# A repo-local meta-test can intersect this with "a test constructs this class with an explicit

# value for that parameter and asserts on it", which is where the precision comes from. This

# scanner supplies the production half.


_CONFIG_READS = {"cfg", "config", "getenv", "environ", "get_config", "settings", "get_setting"}


def _reads_config(node: ast.AST, tree: ast.Module) -> bool:
    """Does this subtree read configuration or the environment, also through a name (``c = cfg()``, then ``c.get("rps")``)?"""
    todo: list[ast.AST] = [node]
    seen: set[int] = set()
    while todo:
        part = todo.pop()
        if id(part) in seen:
            continue
        seen.add(id(part))
        for sub in walk_nodes(part):
            name = sub.attr if isinstance(sub, ast.Attribute) else head_name(sub.func) if isinstance(sub, ast.Call) else None
            if name in _CONFIG_READS:
                return True
            if isinstance(sub, ast.Name):
                todo.append(value_behind(sub, tree))
    return False


def _own_attribute(node: ast.AST) -> Optional[str]:
    """`x` for `self.x`, else None."""
    return node.attr if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self" else None


def _self_writes(stmt: ast.Assign | ast.AnnAssign | ast.AugAssign) -> list[tuple[str, ast.expr]]:
    """`(x, value)` for each `self.x` that this statement writes, `self.x += value` and unpacking included."""
    pairs = [(stmt.target, stmt.value)] if isinstance(stmt, ast.AugAssign) else assigned(stmt)
    found = [(_own_attribute(part), value) for target, value in pairs for part in target_parts(target)]
    return [(attr, value) for attr, value in found if attr is not None]


def _param_backed_attributes(init: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, str]:
    """`self.x = param` bindings in `__init__`, as {attribute: parameter}."""
    # `_arg_names` rather than args+kwonlyargs: PEP 570 positional-only parameters
    # (`def __init__(self, rate, /)`) are valid on this project's 3.8 floor and were invisible here.
    params = set(_arg_names(init))
    found = [(_own_attribute(target), value) for target, value in bindings(init)]
    return {attr: value.id for attr, value in found if attr is not None and isinstance(value, ast.Name) and value.id in params}


def _assigns_by_method(methods: list, init: ast.AST, bound: dict) -> "dict[str, list[tuple[str, int]]]":
    """{method name -> [(constructor-bound attribute, line)]} for every non-``__init__`` assignment.


    Which method assigns which constructor-bound attribute, and which methods read configuration,

    are frequently NOT the same method: `_TokenBucket`, the case this rule was written for, reads

    `cfg()` in `_refresh_rate` and assigns `self._rate` inside `update_rate(rate)` one call further

    down. Requiring both in one statement missed this rule's own worked example.

    """
    out: "dict[str, list[tuple[str, int]]]" = {}
    for method in methods:
        if method is init:
            continue
        for stmt in nodes_of(method, ast.Assign, ast.AnnAssign, ast.AugAssign):
            if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                for attr in sorted({attr for attr, _ in _self_writes(stmt)} & set(bound)):
                    out.setdefault(method.name, []).append((attr, stmt.lineno))
    return out


def _overwrite_candidates(methods: list, init: ast.AST, bound: dict, tree: ast.Module) -> "list[tuple[str, str, str, int]]":
    """(reader method, via method, attribute, line) for every config-sourced overwrite.

    The config read has to REACH the value being stored -- either it is in the assigned expression
    itself, or it is in an argument handed to the sibling method that stores it (`_refresh_rate`
    reading `cfg()` and calling `update_rate(new)`, the worked example). Accepting any mention of
    `config`/`settings`/`environ` anywhere in the method reported a method that merely LOGS
    `self.config` and separately assigns an unrelated parameter.
    """
    assigns = _assigns_by_method(methods, init, bound)

    candidates: "list[tuple[str, str, str, int]]" = []

    for method in methods:
        if method is init:
            continue
        candidates.extend(_direct_config_overwrites(method, bound, tree))
        candidates.extend(_config_via_sibling_calls(method, assigns, tree))

    return candidates


def _direct_config_overwrites(method: Any, bound: dict, tree: ast.Module) -> "list[tuple[str, str, str, int]]":
    """Overwrites inside ``method`` whose assigned expression itself reads config."""
    out: "list[tuple[str, str, str, int]]" = []
    for stmt in nodes_of(method, ast.Assign, ast.AnnAssign, ast.AugAssign):
        if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            for attr in sorted({attr for attr, value in _self_writes(stmt) if attr in bound and _reads_config(value, tree)}):
                out.append((method.name, method.name, attr, stmt.lineno))
    return out


def _config_via_sibling_calls(method: Any, assigns: dict, tree: ast.Module) -> "list[tuple[str, str, str, int]]":
    """Overwrites ``method`` makes indirectly: a ``self.<sibling>(...)`` call fed a config read."""
    out: "list[tuple[str, str, str, int]]" = []
    for call in nodes_of(method, ast.Call):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
            continue
        if not (isinstance(call.func.value, ast.Name) and call.func.value.id == "self"):
            continue
        if not any(_reads_config(arg, tree) for arg in [*call.args, *(kw.value for kw in call.keywords)]):
            continue
        for attr, line in assigns.get(call.func.attr, []):
            out.append((method.name, call.func.attr, attr, line))
    return out


def scan_constructor_param_overwritten(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find constructor arguments that another method later overwrites from configuration.


    The argument is advisory: it holds until the first call that refreshes it. That is frequently

    the intended design, so this is INFORMATIONAL -- it is reported so that a test passing an

    explicit value for such a parameter can be recognised as measuring the deployment rather than

    the object, which is how two assertions in the upwork scrapers came to measure a config file.


    A repo-local meta-test that intersects this with "a test constructs the class with that

    parameter and asserts on the value" is where the precision lives; this is the production half.

    """

    findings: list[Finding] = []

    def visit(py: Path) -> None:

        tree = _safe_parse(py)

        if tree is None:

            return

        src_lines = _read_src_lines(py)

        rel = _rel(py, root)

        for cls in nodes_of(tree, ast.ClassDef):

            methods = [m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]

            init = next((m for m in methods if m.name == "__init__"), None)

            if init is None:

                continue

            bound = _param_backed_attributes(init)

            if not bound:

                continue

            reported: set[tuple[str, int]] = set()

            for method_name, via, attr, stmt_line in sorted(_overwrite_candidates(methods, init, bound, tree)):

                if (attr, stmt_line) in reported:

                    continue

                reported.add((attr, stmt_line))

                through = "" if via == method_name else f" (via `{via}`)"

                findings.append(
                    Finding(
                        check="constructor_param_overwritten",
                        severity="Low",
                        file=rel,
                        line=stmt_line,
                        snippet=_line_text(src_lines, stmt_line),
                        detail=(
                            f"`{cls.name}.__init__` stores its `{bound[attr]}` parameter as "
                            f"`self.{attr}`, and `{method_name}` reassigns it from "
                            f"configuration{through}. The constructor argument is advisory -- it "
                            "holds only until this runs. A test that passes one and asserts on it "
                            "is measuring the deployment, not the object."
                        ),
                    )
                )

    each_py_file(root, exclude_dirs, visit)

    return findings
