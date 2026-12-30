"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of, parent_of
from .._core.source import parse_source, spelled_out
from .._core.shared_helpers import argument, assigned_names
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, _words, is_line_exempt, walk_nodes

__all__ = ["scan_resource_handle_safety"]

# --- resource-acquisition calls not wrapped in `with` ----------------------


_HANDLE_MAKERS = frozenset({"open", "Popen", "NamedTemporaryFile", "TemporaryFile", "SpooledTemporaryFile"})


def _is_resource_call(call: ast.Call, aliases: ImportAliases) -> bool:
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
    if aliases.is_called(call, _HANDLE_MAKERS):
        return not (aliases.qualified_name(call) or "").startswith("webbrowser.")  # opens a page, not a handle
    # `socket.socket(...)` only -- a bare `socket(...)` that no import explains is too ambiguous to claim.
    return aliases.called(call) == "socket" and aliases.qualified_name(call) == "socket.socket"


_URLOPEN = re.compile(r"urlopen\b")


def _may_open(py: Path, tree: ast.Module) -> bool:
    """Whether the file says one of the names that :func:`_is_resource_call` knows."""
    words = _words(py, tree)
    return not words.isdisjoint(_HANDLE_MAKERS) or "socket" in words or _URLOPEN.search(spelled_out(parse_source(py)[0])) is not None


def _ancestors(node: ast.AST, tree: ast.Module) -> "list[ast.AST]":
    """The nodes around *node*, from its parent up to *tree*."""
    chain: "list[ast.AST]" = []
    around = parent_of(tree, node)
    while around is not None:
        chain.append(around)
        around = parent_of(tree, around)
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


def _is_entered_later(call: ast.Call, chain: "list[ast.AST]") -> bool:
    """``x = open(...)`` whose ``with x:`` follows in the same function: the block closes it."""
    parent = chain[0] if chain else None
    if not (isinstance(parent, ast.Assign) and len(parent.targets) == 1 and isinstance(parent.targets[0], ast.Name)):
        return False
    name = parent.targets[0].id
    scope = next((a for a in chain if isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module))), None)
    if scope is None:
        return False
    return any(
        isinstance(item.context_expr, ast.Name) and item.context_expr.id == name
        for node in walk_nodes(scope)
        if isinstance(node, (ast.With, ast.AsyncWith)) and node.lineno > call.lineno
        for item in node.items
    )


def _names_closed_by_atexit(py: Path, tree: ast.Module, aliases: ImportAliases) -> set[str]:
    """Names ``X`` for which the module registers ``atexit.register(X.close)``: a handle kept open for the whole
    process and closed at interpreter exit is released by its owner's documented choice."""
    if not {"atexit", "close"} <= _words(py, tree):
        return set()
    registered = [argument(call, 0, "func") for call in nodes_of(tree, ast.Call) if aliases.qualified_name(call) == "atexit.register"]
    return {func.value.id for func in registered if isinstance(func, ast.Attribute) and func.attr == "close" and isinstance(func.value, ast.Name)}


def _is_bound_to_closed_at_exit(call: ast.Call, chain: list, closed_at_exit: set[str]) -> bool:
    """True when the call is the value of ``X = open(...)`` and ``X`` is closed by ``atexit`` in this module."""
    return any(value is call and name in closed_at_exit for ancestor in chain for name, value in assigned_names(ancestor))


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

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None or not _may_open(py, tree):
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        closed_at_exit = _names_closed_by_atexit(py, tree, aliases)
        for node in nodes_of(tree, ast.Call):
            if not _is_resource_call(node, aliases):
                continue
            chain = _ancestors(node, tree)
            if _is_under_with_statement(node, chain):
                continue
            if _is_entered_later(node, chain) or _is_bound_to_closed_at_exit(node, chain, closed_at_exit):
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

    each_py_file(root, exclude_dirs, visit)
    return findings
