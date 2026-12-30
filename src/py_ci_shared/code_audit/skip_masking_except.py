"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import os
from .._core.folders import Listing
from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from .._core.ast_try import TRY_NODES
from pathlib import Path

from ._base import _rel, Finding, is_line_exempt, is_test_file, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse

__all__ = ["scan_except_skip_masks_call_under_test"]

# --- except-block that masks a real test failure as a skip ---------------


def _except_body_calls_pytest_skip(handler: ast.ExceptHandler, aliases: ImportAliases) -> bool:
    """True if ``handler``'s body contains a call to ``pytest.skip(...)`` (module-attribute form)
    or a bare ``skip(...)`` (``from pytest import skip``)."""
    calls = [n for stmt in handler.body for n in nodes_of(stmt, ast.Call) if isinstance(n, ast.Call)]
    return any(aliases.qualified_name(call) in ("pytest.skip", "skip") for call in calls)


def _first_party_names(root: Path) -> frozenset[str]:
    """The top-level names that belong to the project: its packages under ``root`` or ``root/src``. A folder without ``__init__.py`` is not counted."""
    there = Listing()
    names: set[str] = set()
    for base in map(str, (root, root / "src")):
        folders = (name for name in there.names(base) if there.kind(os.path.join(base, name)) == "folder")
        names.update(name for name in folders if there.kind(os.path.join(base, name, "__init__.py")) == "file")
    return frozenset(names - {"test", "tests"})


def _imported_top_names(statement: ast.stmt) -> list[str]:
    """The top-level names an import statement loads; a relative import is given as ``"."``."""
    if isinstance(statement, ast.Import):
        return [alias.name.split(".")[0] for alias in statement.names]
    if isinstance(statement, ast.ImportFrom):
        return ["." if statement.level else str(statement.module).split(".")[0]]
    return []


def _body_is_optional_imports(body: list[ast.stmt], first_party: frozenset[str]) -> bool:
    """True if every statement in ``body`` imports a third-party module -- the optional-dep guard shape, where masking an ImportError as a skip is the point.

    For the project's own modules a failed import is the defect, not a missing option."""
    if not body or not all(isinstance(s, (ast.Import, ast.ImportFrom)) for s in body):
        return False
    return not any(name == "." or name in first_party for s in body for name in _imported_top_names(s))


def scan_except_skip_masks_call_under_test(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a ``try:`` block in a ``test_*.py`` file whose body does MORE than import a module
    (i.e. actually calls the function/class under test, or any other real work) and whose
    ``except`` handler calls ``pytest.skip(...)`` -- a genuine API break (a renamed kwarg, a moved
    function, a signature change) is silently reclassified as "environment doesn't support this,"
    identical to a missing optional dependency, and the test suite goes green while the regression
    it exists to catch ships unnoticed.

    The legitimate shape, a try body that ONLY imports third-party modules, is exempted: masking
    that import failure as a skip is the point of the pattern. An import of the project's own
    package (found as a package under ``root`` or ``root/src``) is reported: a renamed function
    would turn its tests into skips.

    Severity: P1 -- this is the same class of bug as a defensive test wrapper hiding a real
    regression, confirmed in the wild (mlframe repository, audits/full_audit_2026-07-21/x_test_suite_architecture.md
    F1-F3 in the downstream mlframe project: three files where this exact shape silently skipped a
    genuine kwarg-contract break in a public training API instead of failing loudly).
    """
    findings: list[Finding] = []
    first_party = _first_party_names(root)

    def visit(py: Path) -> None:
        if not is_test_file(py, root):
            return
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        for node in nodes_of(tree, *TRY_NODES):
            if _body_is_optional_imports(node.body, first_party):
                continue
            for handler in node.handlers:
                if not _except_body_calls_pytest_skip(handler, aliases):
                    continue
                if is_line_exempt(src_lines, node.lineno, "except_skip_masks_call_under_test"):
                    continue
                findings.append(
                    Finding(
                        check="except_skip_masks_call_under_test",
                        severity="P1",
                        file=rel,
                        line=node.lineno,
                        snippet=_line_text(src_lines, node.lineno),
                        detail=(
                            "try-block does more than import a module (calls the function/class under "
                            "test or other real work) and its except handler calls pytest.skip(...) -- "
                            "a genuine API break gets silently reclassified as a skip instead of failing "
                            "the test. If this really is an optional-dependency guard, narrow the try "
                            "body to just the import."
                        ),
                    )
                )

    each_py_file(root, exclude_dirs, visit)
    return findings
