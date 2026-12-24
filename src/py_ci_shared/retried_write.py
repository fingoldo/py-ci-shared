"""A retry that sends a write again, with nothing saying why that is safe.

After a lost answer the same statement, command or record goes out a second time: a row is inserted twice, a counter is raised twice.

Reported:

* a loop whose ``try`` (with a handler) calls something with ``execute``, ``commit``, ``post``, ``put``, ``patch``, ``delete`` or ``send`` as a word of its
  name (``execute``, ``_post_chat``), any call with ``verb="post"``, or a plain function with ``*args, **kwargs``;
* a function with a retry decorator (its name has ``retry`` or ``backoff``) that does so anywhere in its body.

Accepted: ``# retry-safe: <reason>`` on the line of the loop, of the ``def`` or of the reported call, or a function with a parameter whose name has
``idempot`` in it.

Usage in a consumer's meta test::

    from py_ci_shared.retried_write import assert_retried_write

    def test_retried_write():
        assert_retried_write("src")
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Optional, Union

from ._core import Baseline, Finding, scan_python
from ._core.unparse import unparse_stable

__all__ = ["RULE", "assert_retried_write", "find_retried_write"]

RULE = "retried-write"
_WRITE_NAME = re.compile(r"(?:^|_)(?:execute|executemany|commit|post|put|patch|delete|send)(?:_|$)")
_RETRY = re.compile(r"retry|retries|backoff", re.IGNORECASE)
_MARKER = re.compile(r"#\s*retry-safe:\s*\S")
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_Func = Union[ast.FunctionDef, ast.AsyncFunctionDef]


def _own(nodes: list[ast.stmt]) -> Iterator[ast.AST]:
    """Every node below *nodes* that belongs to the same function."""
    todo: list[ast.AST] = list(nodes)
    while todo:
        node = todo.pop()
        if isinstance(node, _SCOPES):
            continue
        yield node
        todo.extend(ast.iter_child_nodes(node))


def _is_write(call: ast.Call) -> bool:
    func = call.func
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
    if _WRITE_NAME.search(name):
        return True
    if any(k.arg == "verb" and isinstance(k.value, ast.Constant) and str(k.value.value).lower() == "post" for k in call.keywords):
        return True
    # the caller's own function, called with the caller's own arguments: nobody here knows what it does
    return isinstance(func, ast.Name) and any(isinstance(a, ast.Starred) for a in call.args) and any(k.arg is None for k in call.keywords)


def _retried_bodies(fn: _Func) -> Iterator[tuple[int, list[ast.stmt]]]:
    """``(line that carries the marker, statements that may run again)``."""
    if any(_RETRY.search(unparse_stable(d)) for d in fn.decorator_list):
        yield fn.lineno, fn.body
    for node in _own(fn.body):
        if isinstance(node, (ast.While, ast.For, ast.AsyncFor)):
            for inner in _own(node.body):
                if isinstance(inner, ast.Try) and inner.handlers:
                    yield node.lineno, inner.body


def _findings_in(tree: ast.Module, rel: str, lines: list[str]) -> list[Finding]:
    """The findings in one parsed file, at most one for each function."""
    out: list[Finding] = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        a = fn.args
        params = {p.arg for p in a.posonlyargs + a.args + a.kwonlyargs}
        if any("idempot" in p.lower() for p in params) or _MARKER.search(lines[fn.lineno - 1]):
            continue
        writes = [
            node
            for line, body in _retried_bodies(fn)
            if not _MARKER.search(lines[line - 1])
            for node in _own(body)
            if isinstance(node, ast.Call) and _is_write(node) and not _MARKER.search(lines[node.lineno - 1])
        ]
        if writes:
            first = min(writes, key=lambda n: (n.lineno, n.col_offset))
            message = f"{fn.name}: `{unparse_stable(first.func)}` is sent again by a retry, and nothing says why that is safe"
            out.append(Finding(rel, first.lineno, RULE, message))
    return out


def find_retried_write(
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


def assert_retried_write(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_retried_write(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = "retry only what can be sent twice, and say why on the line: # retry-safe: <reason>"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="retried_write", refresh_command="PY_CI_SHARED_REFRESH=retried_write")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} retried-write finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
