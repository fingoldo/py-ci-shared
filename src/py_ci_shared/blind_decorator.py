"""For ``async def`` and for a generator function the call only creates an object: a wrapper takes that for success and is done before the body has run.
A ``functools.partial`` has no ``__name__``.

Reported, for a public module-level decorator (also one built by a factory):

* a ``functools.wraps`` wrapper that is not ``async`` and calls the decorated function, when the decorator asks nothing about the kind of the function
  (``iscoroutinefunction``, ``isgeneratorfunction``, ``isasyncgenfunction``, or a helper whose name says coroutine, generator or awaitable);
* ``f.__name__`` of the decorated function, read directly and not with ``getattr``.

Nearest correct code, not reported: a decorator that asks about the kind, a private helper, ``getattr(f, "__name__", ...)``. A decorator for plain functions
only is marked ``# sync-only: <reason>`` on its ``def`` line.

Usage in a consumer's meta test::

    from py_ci_shared.blind_decorator import assert_blind_decorator

    def test_blind_decorator():
        assert_blind_decorator("src")
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional, Union

from ._core.node_index import nodes_of
from ._core.scan import ParsedFile
from ._core.gate_scan import findings_over
from ._core.node_index import walk
from ._core import Baseline, Finding, ImportAliases

__all__ = ["RULE", "assert_blind_decorator", "find_blind_decorator"]

RULE = "blind-decorator"
SUPPRESSION = "# sync-only:"
_KIND_WORDS = ("coroutine", "generator", "asyncgen", "awaitable", "isasync", "is_async")
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _name_of(node: ast.AST) -> str:
    return str(getattr(node, "attr", None) or getattr(node, "id", ""))


def _wraps_target(function: ast.AST, aliases: ImportAliases) -> str:
    """``f`` for a function decorated with ``wraps(f)``, "" otherwise."""
    for decorator in getattr(function, "decorator_list", []):
        if not isinstance(decorator, ast.Call):
            continue
        if _name_of(decorator.func) != "wraps" and aliases.qualified_name(decorator.func) != "functools.wraps":
            continue
        wrapped = [*decorator.args[:1], *(keyword.value for keyword in decorator.keywords if keyword.arg == "wrapped")]
        if wrapped and isinstance(wrapped[0], ast.Name):
            return wrapped[0].id
    return ""


def _asks_the_kind(outer: ast.AST) -> bool:
    return any(isinstance(node, ast.Call) and any(word in _name_of(node.func).lower() for word in _KIND_WORDS) for node in walk(outer))


def _decorator_problems(outer: ast.AST, aliases: ImportAliases) -> list[tuple[int, str]]:
    """``(line, what)`` for one public module-level function and the wrappers it defines."""
    inner = [node for node in walk(outer) if node is not outer and isinstance(node, _FUNCTIONS)]
    wrappers = [(node, target) for node in inner for target in [_wraps_target(node, aliases)] if target]
    if not wrappers:
        return []
    targets = {target for _wrapper, target in wrappers}
    out = [
        (node.lineno, f"{node.value.id}.__name__ of the decorated callable: a partial has none, use getattr with a fallback")
        for node in nodes_of(outer, ast.Attribute)
        if isinstance(node, ast.Attribute) and node.attr == "__name__" and isinstance(node.value, ast.Name) and node.value.id in targets
    ]
    if _asks_the_kind(outer):
        return out
    for wrapper, target in wrappers:
        calls = any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == target for node in walk(wrapper))
        if isinstance(wrapper, ast.FunctionDef) and calls:
            out.append(
                (
                    wrapper.lineno,
                    f"the wrapper of {target} is for plain functions only, and nothing asks whether it was given a coroutine or generator function",
                )
            )
    return out


def _marked(line: str) -> bool:
    at = line.find(SUPPRESSION)
    return at >= 0 and bool(line[at + len(SUPPRESSION) :].strip())


def _findings_in(parsed: ParsedFile) -> list[Finding]:
    """The findings in one parsed file."""
    tree, rel, source = parsed.tree, parsed.rel, parsed.source
    lines = source.split("\n")
    aliases = ImportAliases.from_tree(tree)
    return [
        Finding(rel, line, RULE, message)
        for outer in tree.body
        if isinstance(outer, _FUNCTIONS) and not outer.name.startswith("_") and not _marked(lines[outer.lineno - 1])
        for line, message in _decorator_problems(outer, aliases)
    ]


def find_blind_decorator(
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


def assert_blind_decorator(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_blind_decorator(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = 'handle or refuse coroutine and generator functions, or mark the def "# sync-only: <reason>"'
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="blind_decorator", refresh_command="PY_CI_SHARED_REFRESH=blind_decorator")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} blind-decorator finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
