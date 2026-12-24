"""``float()`` of outside text in a ``try`` that waits for ``ValueError``: "nan", "inf" and "-inf" do not raise it.

The author expected bad text to raise. A ``Retry-After`` of "nan" then makes ``time.sleep`` raise, a limit of "nan" switches the limit off (every
comparison with it is False), and one NaN price turns a running total into NaN for good.

Reported: ``float(x)`` in the body of a ``try`` with a handler for ``ValueError``, when ``x`` is not a number written in the code and the enclosing
function never asks whether the result is finite (``isfinite``, ``isnan``, ``isinf``, or a helper with ``finite`` in its name). A line marked
``# non-finite-ok: <reason>`` is left out.

Usage in a consumer's meta test::

    from py_ci_shared.non_finite_float_parse import assert_non_finite_float_parse

    def test_non_finite_float_parse():
        assert_non_finite_float_parse("src")
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Optional, Union

from ._core import Baseline, Finding, scan_python
from ._core.unparse import unparse_stable

__all__ = ["RULE", "assert_non_finite_float_parse", "find_non_finite_float_parse"]

RULE = "non-finite-float-parse"
_CHECKS = re.compile(r"isfinite|isnan|isinf|finite", re.IGNORECASE)
_MARKER = re.compile(r"#\s*non-finite-ok:\s*\S")
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _own(nodes: list[ast.stmt]) -> Iterator[ast.AST]:
    """Every node below *nodes* that belongs to the same function."""
    todo: list[ast.AST] = list(nodes)
    while todo:
        node = todo.pop()
        if isinstance(node, _SCOPES):
            continue
        yield node
        todo.extend(ast.iter_child_nodes(node))


def _waits_for_value_error(node: ast.Try) -> bool:
    for handler in node.handlers:
        caught = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        if any(isinstance(c, ast.Name) and c.id == "ValueError" for c in caught):
            return True
    return False


def _is_number_in_code(node: ast.expr) -> bool:
    if isinstance(node, ast.UnaryOp):
        node = node.operand
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float))


def _asks_for_finite(body: list[ast.stmt]) -> bool:
    for node in _own(body):
        name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
        if _CHECKS.search(name):
            return True
    return False


def _findings_in(tree: ast.Module, rel: str, lines: list[str]) -> list[Finding]:
    """The findings in one parsed file, one function (or the module's own code) at a time."""
    out: list[Finding] = []
    scopes: list[tuple[str, list[ast.stmt]]] = [("<module>", tree.body)]
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            scopes.append((node.name, node.body))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scopes.append((node.name, node.body))
    for name, body in scopes:
        tries = [n for n in _own(body) if isinstance(n, ast.Try) and _waits_for_value_error(n)]
        if not tries or _asks_for_finite(body):
            continue
        calls = {
            id(n): n
            for t in tries
            for n in _own(t.body)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "float" and n.args and not _is_number_in_code(n.args[0])
        }
        for call in calls.values():
            if _MARKER.search(lines[call.lineno - 1]):
                continue
            text = unparse_stable(call.args[0])
            message = f'{name}: float({text}) accepts "nan" and "inf", and the handler for ValueError does not see them'
            out.append(Finding(rel, call.lineno, RULE, message))
    return out


def find_non_finite_float_parse(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    scan = scan_python(root, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    out: list[Finding] = []
    for parsed in scan:
        out.extend(_findings_in(parsed.tree, parsed.rel, parsed.source.splitlines()))
    return sorted(out, key=lambda f: (f.path, f.line))


def assert_non_finite_float_parse(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_non_finite_float_parse(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = "check math.isfinite on the result, or mark the line # non-finite-ok: <reason>"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="non_finite_float_parse", refresh_command="PY_CI_SHARED_REFRESH=non_finite_float_parse")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} non-finite-float-parse finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
