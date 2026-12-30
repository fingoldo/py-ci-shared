"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs.

Shared-gate counterpart: py_ci_shared.drifted_duplicate_functions reports same-named module-level copies
that drifted apart. This scanner reports identical bodies under any name, which the gate never does.
"""

from __future__ import annotations

import ast
import hashlib
from collections import defaultdict
from itertools import chain, islice
from pathlib import Path
from typing import NamedTuple

from .._core.node_index import _walk, nodes_of, tree_memo
from ..drifted_duplicate_functions import _canonical
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, is_line_exempt

__all__ = ["scan_duplicate_function_body"]

_MIN_BODY_NODES = 8  # skip trivial bodies (pass, ..., a bare `return None`/`return False`/`return self._x`)


def _stripped_body(func_node: "ast.FunctionDef | ast.AsyncFunctionDef") -> list:
    """``func_node``'s body statements with a leading docstring (if any) removed."""
    body = list(getattr(func_node, "body", []))
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    return body


def _has_nodes(body: list, least: int) -> bool:
    """Whether the statements of ``body`` have at least *least* AST nodes together, themselves included -- a proxy for
    real logical complexity. Counting only TOP-LEVEL statements undercounts a single
    ``try/except`` with substantial nested logic as "1 statement" (trivially filtered by a
    statement-count gate even though it's genuinely non-trivial code); counting LINES
    overcounts a one-line ``return None`` that happens to sit under a multi-line decorated
    signature. A recursive node count avoids both traps. It stops at *least* and leaves no list of nodes behind."""
    return sum(1 for _ in islice(chain.from_iterable(map(_walk, body)), least)) >= least


def _rendered_body(tree: ast.Module, func_node: "ast.FunctionDef | ast.AsyncFunctionDef", body: list) -> str:
    """:func:`_normalized_body` of ``func_node``, whose stripped body is ``body``: rendered once for both scanners that compare bodies and let go with the tree."""
    rendered: dict[int, str] = tree_memo(tree, "code_audit._rendered_body", dict)
    known = rendered.get(id(func_node))
    if known is None:
        known = rendered[id(func_node)] = _normalized_body(body)
    return known


def _normalized_body(body: list) -> str:
    """Structural rendering of a (docstring-stripped) body -- ``drifted_duplicate_functions._canonical``, stable across
    interpreters unlike ``ast.dump`` -- not the function's
    name/signature/decorators -- with no line/col metadata, so two functions whose logic
    is byte-identical normalize to the same string regardless of name, file, formatting,
    comments, or docstring prose."""
    if not body:
        return ""
    return _canonical(ast.Module(body=body, type_ignores=[]))


class _Occurrence(NamedTuple):
    """Where one function is defined. It holds no AST node, so the file's tree can be released before the next file is read."""

    path: Path
    name: str
    lineno: int
    line: str  # the text of that line: a finding quotes it, and going back to the file for it reads every file with a copy in every run


def _group_by_body(
    root: Path,
    exclude_dirs: frozenset[str],
    min_nodes: int,
) -> defaultdict[bytes, list[_Occurrence]]:
    """Every non-dunder function over ``min_nodes`` AST nodes, grouped by the digest of its normalized body."""
    by_hash: defaultdict[bytes, list[_Occurrence]] = defaultdict(list)

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
            if node.name.startswith("__") and node.name.endswith("__"):
                continue
            body = _stripped_body(node)
            if not _has_nodes(body, min_nodes):
                continue
            normalized = _rendered_body(tree, node, body)
            if not normalized:
                continue
            key = hashlib.sha256(normalized.encode("utf-8", "surrogatepass")).digest()
            by_hash[key].append(_Occurrence(py, node.name, node.lineno, _line_text(src_lines, node.lineno)))

    each_py_file(root, exclude_dirs, visit)
    return by_hash


def scan_duplicate_function_body(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
    min_nodes: int = _MIN_BODY_NODES,
) -> list[Finding]:
    """Find functions/methods with a STRUCTURALLY IDENTICAL body defined more than once
    across the tree (any file, any name) -- copy-pasted logic instead of one shared
    definition every call site imports.

    Confirmed in the wild during this session: a `_need_cuda()` helper (checks real CUDA  # audit-exempt: comment_names_missing_symbol -- prose names a helper whose defect the comment describes, defined outside this tree
    device availability, not just that ``cupy`` is importable) got its exact body pasted
    into a dozen-plus test files instead of living once in a shared conftest.py -- each
    copy now silently drifts independently the moment one gets updated (a bug fix, a new
    edge case) and the others don't. The SAME risk applies to any helper, not just test
    fixtures: two production call sites solving the same problem identically, in two
    places, is exactly the case a later fix updates one copy and forgets the other.

    Matching is on BODY only (decorators, name, docstring, and parameter names are all
    ignored) -- two functions named differently, in different files, with different
    docstrings, but doing the exact same thing statement-for-statement, are flagged.
    Renaming a copy or wrapping it in a different docstring does not evade this check;
    only actually sharing the definition does.

    ``min_nodes`` filters out trivial matches (``pass``, ``...``, a bare ``return None``/
    ``return False``/``return self._x``) -- these are legitimate stub/interface boilerplate
    that coincidentally match ACROSS UNRELATED functions (confirmed during this scanner's
    own self-test: two IPython-notebook-detection stubs both doing nothing but
    ``return None`` matched a dozen structurally-unrelated one-line getters/setters
    elsewhere in the tree). Gating on LINE COUNT undercounts (a single-statement body can
    span several lines purely from decorator/signature formatting) and gating on TOP-LEVEL
    STATEMENT COUNT also undercounts (a single ``try/except`` with substantial nested logic
    counts as "1 statement"). Recursive AST node count avoids both traps.

    Dunder methods (``__init__``, ``__getstate__``, ``__eq__``, ...) are always skipped,
    mirroring this project's own ``ignore-magic`` docstring-coverage convention: their
    bodies routinely and LEGITIMATELY converge on the same shape by design (e.g. every
    ``__getstate__`` that drops one unpicklable attribute and returns ``self.__dict__.copy()``
    minus that key looks alike across unrelated classes) -- that's the language's own
    protocol working as intended, not copy-paste drift risk.

    Severity: P2 -- each copy still works today; the risk is silent future drift.
    """
    by_hash = _group_by_body(root, exclude_dirs, min_nodes)
    findings: list[Finding] = []
    for occurrences in by_hash.values():
        if len(occurrences) < 2:
            continue
        first = occurrences[0]
        first_rel = _rel(first.path, root)
        for py, name, lineno, line in occurrences[1:]:
            if is_line_exempt([line], 1, "duplicate_function_body"):
                continue
            findings.append(
                Finding(
                    check="duplicate_function_body",
                    severity="P2",
                    file=_rel(py, root),
                    line=lineno,
                    snippet=line,
                    detail=(
                        f"def {name}(...) has a structurally identical body to "
                        f"{first_rel}:{first.lineno} (def {first.name}) -- extract into one "
                        "shared function/module and import it from both call sites instead of "
                        "maintaining copies that can silently drift apart."
                    ),
                )
            )
    return findings
