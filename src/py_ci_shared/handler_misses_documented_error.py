"""A ``try`` with named handlers and a fallback, whose list lacks the documented exception of a call inside.

The caller then gets the exception instead of the promised None or default.

Reported, when the nearest ``try`` with handlers in the same function does not name the exception or a base of it, and no enclosing one does:
``json.load``/``loads`` and ``.json()`` (ValueError, of which JSONDecodeError is enough), ``read_text`` and text ``open`` without ``errors`` and ``.decode()`` without ``errors``
(UnicodeDecodeError), ``ElementTree`` parsing (ParseError), and a ``with`` on a call with ``urlopen`` in its name (HTTPException). A call in the
``else`` clause is not covered by that ``try``. Calls outside of any ``try`` are not judged. ``# handler-ok: <reason>`` leaves a line out.

Usage in a consumer's meta test::

    from py_ci_shared.handler_misses_documented_error import assert_handler_misses_documented_error

    def test_handler_misses_documented_error():
        assert_handler_misses_documented_error("src")
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Optional, Union

from ._core.ast_try import TRY_NODES
from ._core.scan import ParsedFile
from ._core.gate_scan import findings_over
from ._core.markers import has_marker, own_lines
from ._core import child_nodes
from ._core import Baseline, Finding
from ._core.source import text_lines
from ._core.unparse import unparse_stable

__all__ = ["RULE", "assert_handler_misses_documented_error", "find_handler_misses_documented_error"]

RULE = "handler-misses-documented-error"


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_ALL = {"Exception", "BaseException"}
_BASES = {
    "ValueError": {"ValueError", "JSONDecodeError"},
    "UnicodeDecodeError": {"UnicodeDecodeError", "UnicodeError", "ValueError"},
    "ParseError": {"ParseError", "SyntaxError"},
    "HTTPException": {"HTTPException"},
}


def _text_read(call: ast.Call, name: str) -> bool:
    """A read of text that raises on a byte of another encoding."""
    if any(k.arg == "errors" for k in call.keywords):
        return False
    if name == "read_text":
        return True
    if name == "decode":
        return isinstance(call.func, ast.Attribute) and len(call.args) < 2
    if name != "open" or not any(k.arg == "encoding" for k in call.keywords):
        return False
    index = 1 if isinstance(call.func, ast.Name) else 0
    mode = call.args[index] if len(call.args) > index else next((k.value for k in call.keywords if k.arg == "mode"), None)
    return mode is None or (isinstance(mode, ast.Constant) and not set(str(mode.value)) & set("wax"))


def _raised_by(call: ast.Call) -> str:
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
    owner = unparse_stable(func.value).lower() if isinstance(func, ast.Attribute) else ""
    if (name in ("load", "loads") and "json" in owner) or (name == "json" and owner and not call.args):
        return "ValueError"
    if name in ("parse", "fromstring") and owner in ("et", "elementtree", "xml.etree.elementtree"):
        return "ParseError"
    return "UnicodeDecodeError" if _text_read(call, name) else ""


def _names(handler: ast.ExceptHandler) -> set[str]:
    if handler.type is None:
        return set(_ALL)
    caught = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return {c.attr if isinstance(c, ast.Attribute) else c.id if isinstance(c, ast.Name) else "" for c in caught}


def _walk_try(node: ast.Try, handled: list[set[str]]) -> Iterator[tuple[ast.Call, str, list[set[str]]]]:
    """Only the body is covered by the handlers of its own ``try``."""
    inner = handled + ([set().union(*map(_names, node.handlers))] if node.handlers else [])
    for statement in node.body:
        yield from _walk(statement, inner)
    for part in (*node.handlers, *node.orelse, *node.finalbody):
        yield from _walk(part, handled)


def _walk(node: ast.AST, handled: list[set[str]]) -> Iterator[tuple[ast.Call, str, list[set[str]]]]:
    """``(call, exception it documents, what each enclosing try of the same function catches)``."""
    if isinstance(node, _SCOPES):
        handled = []
    if isinstance(node, TRY_NODES):
        yield from _walk_try(node, handled)
        return
    if isinstance(node, (ast.With, ast.AsyncWith)):
        for item in node.items:
            call = item.context_expr
            if isinstance(call, ast.Call) and "urlopen" in unparse_stable(call.func).lower():
                yield call, "HTTPException", handled
    if isinstance(node, ast.Call):
        raised = _raised_by(node)
        if raised:
            yield node, raised, handled
    for child in child_nodes(node):
        yield from _walk(child, handled)


def _findings_in(parsed: ParsedFile) -> list[Finding]:
    """The findings in one parsed file."""
    tree, rel, lines = parsed.tree, parsed.rel, text_lines(parsed.source)
    out: list[Finding] = []
    for call, raised, handled in _walk(tree, []):
        accepted = _BASES[raised] | _ALL
        # a try with handlers was written around the call, so its author expected a failure to be handled there
        if not handled or any(caught & accepted for caught in handled) or has_marker(lines, "handler-ok", *own_lines(call)):
            continue
        message = f"`{unparse_stable(call.func)}` raises {raised}, which no handler around it names"
        out.append(Finding(rel, call.lineno, RULE, message))
    return sorted(out, key=lambda f: f.line)


def find_handler_misses_documented_error(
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
    return findings_over(root, _findings_in, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


def assert_handler_misses_documented_error(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_handler_misses_documented_error(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = "name the exception in the handler, or mark the line # handler-ok: <reason>"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="handler_misses_documented_error", refresh_command="PY_CI_SHARED_REFRESH=handler_misses_documented_error")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} handler-misses-documented-error finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
