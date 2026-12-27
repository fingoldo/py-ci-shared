"""A name, a path or a password spliced into a URL, a connection string or a ``glob`` pattern as it is.

A password with "@" breaks the engine address or moves its tail into the host, a file name with "#" addresses another file, and a folder name with
brackets is empty for ``glob``.

Reported, in f-strings, ``+``, ``%`` and ``format``: a value right after ``scheme://`` or ``file:``, or after ``:`` or ``@`` in the same string, that is not
wrapped in a call with ``quote`` or ``encode`` in its name; and ``glob``/``iglob`` on a pattern built from a value without ``glob.escape``. A line marked
``# url-part-ok: <reason>`` is left out. Host and port values (their name says so) are not reported.

Usage in a consumer's meta test::

    from py_ci_shared.unescaped_url_part import assert_unescaped_url_part

    def test_unescaped_url_part():
        assert_unescaped_url_part("src")
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Optional, Union

from ._core.node_index import nodes_of
from ._core.scan import ParsedFile
from ._core.gate_scan import findings_over
from ._core.markers import has_marker
from ._core.node_index import walk
from ._core import Baseline, Finding
from ._core.source import text_lines
from ._core.unparse import unparse_stable

__all__ = ["RULE", "assert_unescaped_url_part", "find_unescaped_url_part"]

RULE = "unescaped-url-part"


_SCHEME = re.compile(r"(?:[a-z][a-z0-9+.\-]*://|\bfile:)[^\s/?#]*$|(?:[a-z][a-z0-9+.\-]*://\S*[:@])$|\bfile:$", re.IGNORECASE)
_SAFE_CALL = re.compile(r"quote|encode|escape", re.IGNORECASE)
_SAFE_NAME = re.compile(r"(?:^|_)(?:host|port|scheme|netloc|url|uri|base)(?:_|$)|quoted|encoded|escaped", re.IGNORECASE)
_PERCENT = re.compile(r"%(?:\([^)]*\))?[sdr]")


def _pieces(node: ast.expr) -> list[object]:
    """The string being built, as literal texts and the expressions between them; empty when nothing is built."""
    if isinstance(node, ast.JoinedStr):
        return [v.value for v in node.values]  # type: ignore[attr-defined]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _pieces(node.left) or [node.left.value if isinstance(node.left, ast.Constant) else node.left]
        right = _pieces(node.right) or [node.right.value if isinstance(node.right, ast.Constant) else node.right]
        return left + right
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod) and isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
        texts = _PERCENT.split(node.left.value)
        values = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
        out: list[object] = [texts[0]]
        for value, text in zip(values, texts[1:]):
            out += [value, text]
        return out
    return []


def _is_safe(value: ast.expr, assigned: dict[str, list[ast.expr]], seen: frozenset[str] = frozenset()) -> bool:
    if isinstance(value, ast.Constant):
        return True
    if isinstance(value, ast.BinOp) and not isinstance(value.op, ast.Mod):
        return _is_safe(value.left, assigned, seen)
    if isinstance(value, ast.Call):
        return bool(_SAFE_CALL.search(unparse_stable(value.func))) or unparse_stable(value.func) in ("int", "len")
    name = value.id if isinstance(value, ast.Name) else value.attr if isinstance(value, ast.Attribute) else ""
    if _SAFE_NAME.search(name):
        return True
    if not isinstance(value, ast.Name) or name not in assigned or name in seen:
        return False
    # a name that is built here: every value it gets is a constant, or quotes its parts
    return all(isinstance(v, ast.Constant) or bool(_SAFE_CALL.search(unparse_stable(v))) or _is_built(v, assigned, seen | {name}) for v in assigned[name])


def _is_built(value: ast.expr, assigned: dict[str, list[ast.expr]], seen: frozenset[str]) -> bool:
    values = [p for p in _pieces(value) if isinstance(p, ast.expr)]
    return bool(values) and all(_is_safe(p, assigned, seen) for p in values)


def _unquoted(node: ast.expr, assigned: dict[str, list[ast.expr]]) -> Iterator[ast.expr]:
    """The values of a built string that stand where they change the meaning of a URL."""
    text = ""
    for piece in _pieces(node):
        if not isinstance(piece, ast.expr):
            text += str(piece)
            continue
        if _SCHEME.search(text) and not _is_safe(piece, assigned):
            yield piece
        text += "x"


def _raw_pattern(call: ast.Call, assigned: dict[str, list[ast.expr]]) -> bool:
    name = call.func.attr if isinstance(call.func, ast.Attribute) else call.func.id if isinstance(call.func, ast.Name) else ""
    owner = unparse_stable(call.func.value) if isinstance(call.func, ast.Attribute) else ""
    if name not in ("glob", "iglob") or owner not in ("", "glob", "_glob") or not call.args:
        return False
    pattern = call.args[0]
    if isinstance(pattern, ast.Name):
        pattern = assigned.get(pattern.id, [pattern])[-1]
    if isinstance(pattern, ast.Constant):
        return False
    return "escape" not in unparse_stable(pattern)


def _findings_in(parsed: ParsedFile) -> list[Finding]:
    """The findings in one parsed file."""
    tree, rel, lines = parsed.tree, parsed.rel, text_lines(parsed.source)
    assigned: dict[str, list[ast.expr]] = {}
    for n in nodes_of(tree, ast.Assign):
        if len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            assigned.setdefault(n.targets[0].id, []).append(n.value)
    found: dict[int, str] = {}
    inner: set[int] = set()
    for node in walk(tree):
        if isinstance(node, ast.BinOp):
            inner.update(id(c) for c in (node.left, node.right) if isinstance(c, ast.BinOp))
        if isinstance(node, ast.Call) and _raw_pattern(node, assigned):
            found.setdefault(node.lineno, f"`{unparse_stable(node.args[0])}` is a glob pattern: brackets in a folder name change what it matches")
        elif isinstance(node, (ast.JoinedStr, ast.BinOp)) and id(node) not in inner:
            for value in _unquoted(node, assigned):
                found.setdefault(node.lineno, f"`{unparse_stable(value)}` goes into a URL or connection string as it is")
    return [Finding(rel, line, RULE, message) for line, message in sorted(found.items()) if not has_marker(lines, "url-part-ok", line)]


def find_unescaped_url_part(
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


def assert_unescaped_url_part(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_unescaped_url_part(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = "quote the part (urllib.parse.quote(x, safe='')), use glob.escape for patterns, or mark the line # url-part-ok: <reason>"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="unescaped_url_part", refresh_command="PY_CI_SHARED_REFRESH=unescaped_url_part")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} unescaped-url-part finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
