"""splitlines()/aiter_lines() on JSON records or on source indexed by ast line numbers

``str.splitlines`` and httpx's ``aiter_lines`` also break at U+2028, U+2029, U+0085, form feed and more. JSON may carry these unescaped inside a string, and
``ast`` does not count them as line ends. A reader that splits that way cuts a record in two, or takes the wrong lines for ``lineno``.

Reported: a ``.splitlines()``, ``.aiter_lines()`` or ``.iter_lines()`` call in a scope (a function, or the module) that also parses JSON (``loads``,
``raw_decode``, ``model_validate_json``) or reads ``lineno``/``end_lineno``; ``.aiter_lines()`` is reported in any scope, because it cuts the records of
a stream that a helper often parses. Nearest correct code, not reported: ``text.split("\\n")`` for records, and
``splitlines`` on text that is only shown or counted. A deliberate site is marked ``# split-ok: <reason>`` on the line of the call.

Usage in a consumer's meta test::

    from py_ci_shared.unicode_line_split import assert_unicode_line_split

    def test_unicode_line_split():
        assert_unicode_line_split("src")
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional, Union
from collections.abc import Iterator

from ._core.node_index import nodes_of
from ._core.scan import ParsedFile
from ._core.gate_scan import findings_over
from ._core.markers import has_marker, own_lines
from ._core import Baseline, Finding, ImportAliases, child_nodes

__all__ = ["RULE", "assert_unicode_line_split", "find_unicode_line_split"]

RULE = "unicode-line-split"
_SPLITTERS = frozenset({"splitlines", "aiter_lines", "iter_lines"})
_JSON_PARSERS = frozenset({"loads", "raw_decode", "model_validate_json"})
_LINE_NUMBERS = frozenset({"lineno", "end_lineno"})
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef)


def _own_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    """The nodes of one scope; a nested function is a scope of its own."""
    todo = list(child_nodes(scope))
    while todo:
        node = todo.pop()
        if not isinstance(node, _SCOPES):
            yield node
            todo.extend(child_nodes(node))


def _called_name(node: ast.AST, aliases: ImportAliases) -> str:
    """The last part of the name of what is called, as it was imported: ``loads`` also for ``from json import loads as read``."""
    if not isinstance(node, ast.Call):
        return ""
    if isinstance(node.func, ast.Name):
        return (aliases.qualified_name(node.func) or node.func.id).rsplit(".", 1)[-1]
    return str(getattr(node.func, "attr", ""))


def _findings_in(parsed: ParsedFile) -> list[Finding]:
    """The findings in one parsed file."""
    if not any(name in parsed.source for name in _SPLITTERS):
        return []
    tree, rel, source = parsed.tree, parsed.rel, parsed.source
    out: list[Finding] = []
    lines = source.split("\n")
    aliases = ImportAliases.from_tree(tree)
    scopes: list[ast.AST] = [tree, *(node for node in nodes_of(tree, *_SCOPES) if isinstance(node, _SCOPES))]
    for scope in scopes:
        nodes = list(_own_nodes(scope))
        parses = any(_called_name(node, aliases) in _JSON_PARSERS for node in nodes)
        numbered = any(isinstance(node, ast.Attribute) and node.attr in _LINE_NUMBERS for node in nodes)
        reason = "parses JSON" if parses else "reads ast line numbers" if numbered else ""
        for node in nodes:
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _SPLITTERS):
                continue
            if not (reason or node.func.attr == "aiter_lines"):
                continue
            if has_marker(lines, "split-ok", *own_lines(node)):
                continue
            where = f"in a scope that {reason}" if reason else "of a stream of records"
            message = f'{node.func.attr}() {where} also splits at U+2028, U+0085 and form feed; split on "\\n"'
            out.append(Finding(rel, node.lineno, RULE, message))
    return out


def find_unicode_line_split(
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


def assert_unicode_line_split(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_unicode_line_split(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = 'split records on "\\n" and source the way ast does, or mark the line "# split-ok: <reason>"'
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="unicode_line_split", refresh_command="PY_CI_SHARED_REFRESH=unicode_line_split")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} unicode-line-split finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
