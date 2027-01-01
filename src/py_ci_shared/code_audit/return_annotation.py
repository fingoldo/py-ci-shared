"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""
from __future__ import annotations

import ast
from pathlib import Path

from .._core.node_index import nodes_of
from .._core.scopes import body_nodes
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse

__all__ = ["scan_return_annotation_mismatch"]

# --- return-annotation / actual-return-shape mismatch -----------------------
#
# CLAUDE.md's own mypy-discipline rule calls this out as a real, recurring category: "return-type
# annotations that didn't match the actual return statements (`-> float` on a function that returns
# a tuple)". mypy catches type MISMATCHES it can statically prove, but a lazy/stale annotation that
# was never updated after a refactor (declared `-> float`, one code path added later that returns a
# tuple, mypy's inference through a helper call masked it) can still slip through. This scanner is
# a narrow, syntactic double-check independent of mypy's type inference: it flags the specific
# shape of a declared concrete (non-Optional, non-``Any``, non-``None``) scalar return type
# co-occurring with a ``return`` statement whose literal shape is structurally a DIFFERENT kind
# (a tuple/list/dict/set literal, or a bare ``return``/``return None``) -- these are almost always
# either a copy-paste-stale annotation or a forgotten ``Optional[...]`` wrapper, not a legitimate
# use of duck typing.

_SCALAR_ANNOTATION_NAMES = frozenset({"int", "float", "str", "bool", "bytes"})
_CONTAINER_LITERAL_TYPES = (ast.Tuple, ast.List, ast.Dict, ast.Set)


def _annotation_name(node: ast.AST) -> str | None:
    """Return the bare name of a simple ``ast.Name`` annotation (``-> float``), else None --
    deliberately does not attempt to resolve subscripted/union annotations (``Optional[float]``,
    ``float | None``, ``Union[...]``), which are legitimate multi-shape returns by design."""
    if isinstance(node, ast.Name):
        return node.id
    return None


def _own_returns(function: "ast.FunctionDef | ast.AsyncFunctionDef") -> "list[ast.Return]":
    """The ``return`` statements of the function itself: those of a function inside it answer to that one's annotation."""
    returns = nodes_of(function, ast.Return)
    if len(nodes_of(function, ast.FunctionDef, ast.AsyncFunctionDef)) > 1:
        own = {id(node) for node in body_nodes(function)}
        returns = [node for node in returns if id(node) in own]
    return sorted(returns, key=lambda node: (node.lineno, node.col_offset))


def _mismatch_detail(func_name: str, ann_name: str, ret: ast.Return) -> str | None:
    """Why this ``return`` contradicts the scalar annotation ``ann_name``, or None when it does not."""
    if ret.value is None:
        return (
            f"`{func_name}` is annotated `-> {ann_name}` but has a bare `return` "
            f"(implicitly returns None) -- either the annotation should be "
            f"`Optional[{ann_name}]`, or this path should return a real {ann_name}."
        )
    if isinstance(ret.value, ast.Constant) and ret.value.value is None:
        return (
            f"`{func_name}` is annotated `-> {ann_name}` but has `return None` -- "
            f"either the annotation should be `Optional[{ann_name}]`, or this path "
            f"should return a real {ann_name}."
        )
    if isinstance(ret.value, _CONTAINER_LITERAL_TYPES):
        container_kind = type(ret.value).__name__.lower()
        return (
            f"`{func_name}` is annotated `-> {ann_name}` but returns a {container_kind} "
            f"literal here -- the declared return type doesn't match what this path "
            f"actually hands back."
        )
    return None


def scan_return_annotation_mismatch(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a function declared with a concrete SCALAR return annotation (``-> float``/``-> int``/
    ``-> str``/``-> bool``/``-> bytes`` -- never a subscripted/union type, which legitimately allows
    multiple shapes) that has a ``return`` statement returning a container literal
    (tuple/list/dict/set) or a bare ``return``/``return None`` -- a structural mismatch between the
    declared type and what the function actually hands back on at least one path.

    Only checks module-level and class-level ``def``s with an explicit, simple (non-subscripted)
    return annotation -- deliberately conservative to keep false positives near zero; a function
    with NO return annotation, or an ``Optional``/``Union``/generic one, is never flagged.

    Severity: P2 (a real caller-facing type contract violation, but not silent data corruption --
    the caller gets an object of the wrong shape and usually fails fast on the next attribute
    access, rather than propagating corrupted data silently).
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
            if node.returns is None:
                continue
            ann_name = _annotation_name(node.returns)
            if ann_name not in _SCALAR_ANNOTATION_NAMES:
                continue
            for ret in _own_returns(node):
                detail = _mismatch_detail(node.name, ann_name, ret)
                if detail is not None:
                    findings.append(Finding(
                        check="return_annotation_mismatch",
                        severity="P2",
                        file=rel,
                        line=ret.lineno,
                        snippet=_line_text(src_lines, ret.lineno),
                        detail=detail,
                    ))

    each_py_file(root, exclude_dirs, visit)
    return findings
