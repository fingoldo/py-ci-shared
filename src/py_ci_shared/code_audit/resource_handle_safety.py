"""(internal) part of pyutilz.dev.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional

from ._base import walk_tree, Finding, _DEFAULT_EXCLUDE_DIRS, _iter_py_files, _line_text, _read_src_lines, _safe_parse, is_line_exempt, walk_nodes, child_nodes

__all__ = ["scan_resource_handle_safety"]

# --- resource-acquisition calls not wrapped in `with` ----------------------


def _is_resource_call(call: ast.Call) -> bool:
    """Match the resource-acquisition calls this scanner audits:
    * bare ``open(...)``
    * ``tempfile.NamedTemporaryFile(...)`` / ``tempfile.TemporaryFile(...)`` /
      ``tempfile.SpooledTemporaryFile(...)``
    * ``subprocess.Popen(...)``
    * any attribute-form ``.open(...)`` -- ``Path(p).open()`` (the spelling this codebase prefers),
      ``io.open``, ``gzip.open``, ``codecs.open``: each leaks a handle exactly as bare ``open`` does
    * ``socket.socket(...)``
    * ``urlopen(...)``, ``urllib.request.urlopen(...)`` and wrappers whose name ends in ``_urlopen``: the response holds a socket
    """
    func = call.func
    name = getattr(func, "attr", None) or getattr(func, "id", "")
    if name == "urlopen" or str(name).endswith("_urlopen"):
        return True
    if isinstance(func, ast.Name):
        return func.id == "open"
    if isinstance(func, ast.Attribute):
        if func.attr in {"NamedTemporaryFile", "TemporaryFile", "SpooledTemporaryFile"}:
            return True
        if func.attr in {"Popen", "open"}:
            return True
        # `socket.socket(...)` only -- a bare `socket(...)` name is too ambiguous to claim.
        if func.attr == "socket" and isinstance(func.value, ast.Name) and func.value.id == "socket":
            return True
    return False


def _build_parent_map(tree: ast.AST) -> dict:
    """Return ``{id(child): parent_node}`` for every node in ``tree``."""
    parent_map: dict = {}
    for parent in walk_tree(tree):
        for child in child_nodes(parent):
            parent_map[id(child)] = parent
    return parent_map


def _ancestor_chain_via_parent_map(node: ast.AST, parent_map: dict) -> list:
    """Return ``node``'s ancestor chain (root last excluded implicitly by the map running out)."""
    chain: list = []
    cur: Optional[ast.AST] = node
    while id(cur) in parent_map:
        cur = parent_map[id(cur)]
        chain.append(cur)
    return chain


def _is_under_with_statement(call: ast.Call, chain: list) -> bool:
    """True if any ancestor of ``call`` is a ``with`` statement and the call appears inside one
    of its ``items`` (the context-manager position)."""
    for ancestor in chain:
        if isinstance(ancestor, (ast.With, ast.AsyncWith)):
            for item in ancestor.items:
                for sub in walk_nodes(item.context_expr):
                    if sub is call:
                        return True
    return False


def _is_entered_later(call: ast.Call, parent_map: dict) -> bool:
    """``x = open(...)`` whose ``with x:`` follows in the same function: the block closes it."""
    parent = parent_map.get(id(call))
    if not (isinstance(parent, ast.Assign) and len(parent.targets) == 1 and isinstance(parent.targets[0], ast.Name)):
        return False
    name = parent.targets[0].id
    scope = next((a for a in _ancestor_chain_via_parent_map(call, parent_map) if isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module))), None)
    if scope is None:
        return False
    return any(
        isinstance(item.context_expr, ast.Name) and item.context_expr.id == name
        for node in walk_nodes(scope)
        if isinstance(node, (ast.With, ast.AsyncWith)) and node.lineno > call.lineno
        for item in node.items
    )


def _names_closed_by_atexit(tree: ast.AST) -> set[str]:
    """Names ``X`` for which the module registers ``atexit.register(X.close)``: a handle kept open for the whole
    process and closed at interpreter exit is released by its owner's documented choice."""
    names: set[str] = set()
    for node in walk_tree(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "register"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "atexit"
            and node.args
            and isinstance(node.args[0], ast.Attribute)
            and node.args[0].attr == "close"
            and isinstance(node.args[0].value, ast.Name)
        ):
            names.add(node.args[0].value.id)
    return names


def _is_bound_to_closed_at_exit(call: ast.Call, parent_map: dict, closed_at_exit: set[str]) -> bool:
    """True when the call is the value of ``X = open(...)`` and ``X`` is closed by ``atexit`` in this module."""
    parent = parent_map.get(id(call))
    return isinstance(parent, ast.Assign) and len(parent.targets) == 1 and isinstance(parent.targets[0], ast.Name) and parent.targets[0].id in closed_at_exit


def scan_resource_handle_safety(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find resource-acquisition calls (``open()``/``tempfile.NamedTemporaryFile()``/
    ``tempfile.TemporaryFile()``/``tempfile.SpooledTemporaryFile()``/``subprocess.Popen()``) used
    outside a ``with`` block, i.e. as a bare expression or plain assignment.

    The classic failure modes: ``f = open(path)`` -> the caller forgets ``f.close()``, and on
    Windows the file lock survives until GC, so downstream code that tries to delete/overwrite the
    path fails with ``PermissionError``. ``tmp = tempfile.NamedTemporaryFile()`` -> the temp file
    persists past the function until GC. ``proc = subprocess.Popen(...)`` outside ``with`` ->
    zombie process risk on parent crash.

    False-negative-biased by design (matches this package's other heuristic scanners): a handle
    returned through a ``return`` statement as part of a public API (legitimate) is still flagged,
    since this scanner can't distinguish "caller now owns the handle" from "forgotten cleanup" --
    snapshot/baseline usage is expected to accumulate a few such known-safe sites.
    """
    findings: list[Finding] = []
    for py in _iter_py_files(root, exclude_dirs):
        tree = _safe_parse(py)
        if tree is None:
            continue
        src_lines = _read_src_lines(py)
        rel = py.relative_to(root).as_posix()
        parent_map = _build_parent_map(tree)
        closed_at_exit = _names_closed_by_atexit(tree)
        for node in walk_tree(tree):
            if not isinstance(node, ast.Call) or not _is_resource_call(node):
                continue
            chain = _ancestor_chain_via_parent_map(node, parent_map)
            if _is_under_with_statement(node, chain):
                continue
            if _is_entered_later(node, parent_map) or _is_bound_to_closed_at_exit(node, parent_map, closed_at_exit):
                continue
            if is_line_exempt(src_lines, node.lineno, "resource_handle_safety"):
                continue
            findings.append(
                Finding(
                    check="resource_handle_safety",
                    severity="P2",
                    file=rel,
                    line=node.lineno,
                    snippet=_line_text(src_lines, node.lineno),
                    detail=(
                        "resource-acquisition call (open()/Popen()/NamedTemporaryFile()) outside a "
                        "`with` block; handle close/cleanup on exception is not guaranteed. Use "
                        "`with open(...) as f:` form, OR this is a confirmed intentional case (e.g. "
                        "handle returned as part of a public API)."
                    ),
                )
            )
    return findings
