"""``type(x)`` compared with ``list``, ``tuple``, ``dict``, ``set`` or ``frozenset`` is false for a subclass, and ``type(x)(generator)`` calls a
namedtuple with one argument.

Reported: ``type(x) is/==/in`` such a type (also ``type(x).__name__`` against its name), and ``type(x)(<generator expression>)``. Nearest correct code, not
reported: ``isinstance(x, dict)``, ``type(x) is type(None)``, a comparison with a class of the project, ``type(x)([...])`` of a list. A deliberate site is
marked ``# exact-type-ok: <reason>`` on the line.

Usage in a consumer's meta test::

    from py_ci_shared.exact_container_type import assert_exact_container_type

    def test_exact_container_type():
        assert_exact_container_type("src")
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional, Union

from ._core import Baseline, Finding, scan_python

__all__ = ["RULE", "assert_exact_container_type", "find_exact_container_type"]

RULE = "exact-container-type"
SUPPRESSION = "# exact-type-ok:"
_CONTAINERS = frozenset({"list", "tuple", "dict", "set", "frozenset"})


def _is_type_of(node: ast.AST) -> bool:
    """``type(x)``."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "type" and len(node.args) == 1 and not node.keywords


def _names_a_container(node: ast.AST, by_name: bool) -> bool:
    """A builtin container (``dict``, or ``"dict"`` when its name is compared), alone or in a list, tuple or set display."""
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return any(_names_a_container(element, by_name) for element in node.elts)
    if by_name:
        return isinstance(node, ast.Constant) and node.value in _CONTAINERS
    return isinstance(node, ast.Name) and node.id in _CONTAINERS


def _problem(node: ast.AST) -> str:
    if isinstance(node, ast.Compare):
        left = node.left
        by_name = isinstance(left, ast.Attribute) and left.attr == "__name__" and _is_type_of(left.value)
        if (by_name or _is_type_of(left)) and any(_names_a_container(other, by_name) for other in node.comparators):
            return "the exact type of a container is compared, so a subclass is turned away; use isinstance"
    elif isinstance(node, ast.Call) and _is_type_of(node.func) and len(node.args) == 1 and isinstance(node.args[0], ast.GeneratorExp):
        return "type(x)(generator) hands a namedtuple one argument; unpack it, or build the builtin container"
    return ""


def _marked(line: str) -> bool:
    at = line.find(SUPPRESSION)
    return at >= 0 and bool(line[at + len(SUPPRESSION) :].strip())


def _findings_in(tree: ast.Module, rel: str, source: str) -> list[Finding]:
    """The findings in one parsed file."""
    lines = source.split("\n")
    out: list[Finding] = []
    for node in ast.walk(tree):
        message = _problem(node)
        if message and not _marked(lines[getattr(node, "lineno", 1) - 1]):
            out.append(Finding(rel, getattr(node, "lineno", 0), RULE, message))
    return out


def find_exact_container_type(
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
        out.extend(_findings_in(parsed.tree, parsed.rel, parsed.source))
    return sorted(out, key=lambda f: (f.path, f.line))


def assert_exact_container_type(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_exact_container_type(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = 'use isinstance, or mark the line "# exact-type-ok: <reason>"'
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="exact_container_type", refresh_command="PY_CI_SHARED_REFRESH=exact_container_type")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} exact-container-type finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
