"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""
from __future__ import annotations

import ast
from pathlib import Path

from .._core.node_index import nodes_of
from .._core.shared_helpers import value_behind
from ._base import _rel, Finding, is_locals_or_globals_call, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse

__all__ = ["scan_locals_get_fragile_lookup"]


def scan_locals_get_fragile_lookup(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find ``locals().get(name, default)`` / ``globals().get(name, default)``
    used to read a conditionally-assigned local/global instead of a normal,
    pre-initialized variable.

    ``locals()``/``globals()`` return a snapshot dict at call time -- reading
    through ``.get(...)`` works today only because the name happens to
    already be bound in that snapshot. A refactor that renames the variable,
    moves the read to before the conditional assignment, or extracts the
    surrounding code into a helper (where ``locals()`` now snapshots a
    DIFFERENT, smaller scope) silently changes this from "read the real
    value" to "always get the default" -- no error, no warning, just a wrong
    value. A plain variable, initialized once (``x = default`` before the
    conditional, then reassigned inside it), doesn't have this fragility:
    a rename/reorder/extraction breaks it loudly (``NameError``/``UnboundLocalError``)
    instead of silently.

    Severity: P1 (silent wrong-value risk on a routine refactor, not an
    immediate bug -- the lookup is correct as written today).
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        for node in nodes_of(tree, ast.Call):
            if not (isinstance(node.func, ast.Attribute) and node.func.attr == "get"):
                continue
            namespace = value_behind(node.func.value, tree)
            if not is_locals_or_globals_call(namespace):
                continue
            scope_name = namespace.func.id  # type: ignore[attr-defined]  # narrowed by is_locals_or_globals_call above
            findings.append(Finding(
                check="locals_get_fragile_lookup",
                severity="P1",
                file=rel,
                line=node.lineno,
                snippet=_line_text(src_lines, node.lineno),
                detail=(
                    f"{scope_name}().get(...) reads a conditionally-assigned name via a "
                    f"scope-snapshot dict instead of a normal variable -- a rename, "
                    f"reorder, or extraction-into-a-helper silently changes this from "
                    f"'read the real value' to 'always get the default', with no error. "
                    f"Use a normally-initialized variable instead."
                ),
            ))

    each_py_file(root, exclude_dirs, visit)
    return findings
