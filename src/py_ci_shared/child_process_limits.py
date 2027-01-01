"""A child process that has no time limit can block its caller for ever; output decoded with the code page of the locale is garbled or raises.

Reported: ``subprocess.run``/``check_output``/``check_call``/``call`` without ``timeout=``; the same calls (and ``Popen``) with ``text=True`` or
``universal_newlines=True`` and no ``encoding=``; and ``.decode()`` with neither encoding nor ``errors`` on the result of ``check_output``. Nearest correct
code, not reported: a call with ``timeout=`` and, when it reads text, ``encoding=``; a call that passes ``**kwargs``, which may hold them. A deliberate site
is marked ``# child-ok: <reason>`` on a line of the call.

Usage in a consumer's meta test::

    from py_ci_shared.child_process_limits import assert_child_process_limits

    def test_child_process_limits():
        assert_child_process_limits("src")
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional, Union

from ._core.node_index import nodes_of
from ._core.scan import ParsedFile
from ._core.gate_scan import findings_over
from ._core.markers import has_marker, own_lines
from ._core.node_index import walk
from ._core import Baseline, Finding, ImportAliases

__all__ = ["RULE", "assert_child_process_limits", "find_child_process_limits"]

RULE = "child-process-limits"
_WAITS = frozenset({"run", "check_output", "check_call", "call"})
_STARTS = _WAITS | {"Popen"}


def _child_call(node: ast.AST, aliases: ImportAliases) -> str:
    """The name in ``subprocess`` that ``node`` calls, "" when it is no such call."""
    if not isinstance(node, ast.Call):
        return ""
    qualified = aliases.qualified_name(node.func) or ""
    module, _, function = qualified.rpartition(".")
    return function if module == "subprocess" and function in _STARTS else ""


def _named_true(tree: ast.Module) -> set[str]:
    """Names that the file binds to ``True`` and to nothing else, so that ``text=wanted`` reads as ``text=True``."""
    values: dict[str, list[bool]] = {}
    for node in nodes_of(tree, ast.Assign, ast.AnnAssign):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            is_true = isinstance(node.value, ast.Constant) and node.value.value is True
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    values.setdefault(target.id, []).append(is_true)
    return {name for name, seen in values.items() if all(seen)}


def _is_true(value: "ast.expr | None", true_names: set[str]) -> bool:
    if isinstance(value, ast.Name):
        return value.id in true_names
    return isinstance(value, ast.Constant) and value.value is True


def _problems(node: ast.AST, aliases: ImportAliases, true_names: set[str]) -> list[str]:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "decode" and not node.args and not node.keywords:
        if _child_call(node.func.value, aliases) == "check_output":
            return ["decode() of a child's output names no encoding: a byte outside it raises"]
    function = _child_call(node, aliases)
    if not function or not isinstance(node, ast.Call):
        return []
    given = {keyword.arg: keyword.value for keyword in node.keywords}
    if None in given:  # **kwargs
        return []
    out = []
    if function in _WAITS and "timeout" not in given:
        out.append(f"subprocess.{function}() without timeout= can block for ever")
    reads_text = any(_is_true(given.get(key), true_names) for key in ("text", "universal_newlines"))
    if reads_text and "encoding" not in given:
        out.append(f"subprocess.{function}() reads text with the code page of the locale: name encoding=")
    return out


def _findings_in(parsed: ParsedFile) -> list[Finding]:
    """The findings in one parsed file."""
    if "subprocess" not in parsed.source:
        return []
    tree, rel, source, aliases = parsed.tree, parsed.rel, parsed.source, ImportAliases.from_tree(parsed.tree)
    lines = source.split("\n")
    true_names = _named_true(tree)
    return [
        Finding(rel, getattr(node, "lineno", 0), RULE, message) for node in walk(tree) for message in _problems(node, aliases, true_names) if not has_marker(lines, "child-ok", *own_lines(node))
    ]


def find_child_process_limits(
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


def assert_child_process_limits(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_child_process_limits(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = 'give timeout= and encoding=, or mark the line "# child-ok: <reason>"'
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="child_process_limits", refresh_command="PY_CI_SHARED_REFRESH=child_process_limits")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} child-process-limits finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
