"""A config rebuilt with ``model_copy(update=...)`` into a local must reach something, or the override is lost.

``cfg2 = cfg.model_copy(update={"enabled": True})`` makes a new object; the caller's ``cfg`` is untouched. When the local
copy is never returned, stored on an object or container, or passed to a call, the effective config exists only inside
that function and every later consumer reads the original. The shipped instance was discovery auto-enabled on a copy
that post-processing never saw, so the cross-target ensemble and the lag failsafe were skipped.

The check flags a function-scope ``name = <expr>.model_copy(update=...)`` whose ``name`` is afterwards neither returned
(or yielded), nor assigned into an attribute or subscript, nor used as a call argument. A copy intentionally scoped to one
statement is listed in ``allowed`` as ``path::function`` with a reason.

Usage from a repository's meta tests::

    from py_ci_shared.discarded_model_copy import assert_no_discarded_model_copy

    def test_no_discarded_model_copy():
        assert_no_discarded_model_copy(files=..., repo_root=REPO_ROOT, allowed={})
"""

from __future__ import annotations
from ._core.scan import unparsed_listing

import ast
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Optional, Union

from ._core import ScanResult, nodes_of, qualified_functions
from ._core.scopes import SCOPE_TYPES, body_nodes, functions_around, own_nodes
from ._core.node_index import walk as _fast_walk
from ._core.node_index import dotted_chain
from ._core.vocabulary import SERIOUS_LOG_METHODS
from ._core.perfile import FileCheck, checked_per_file, listed_check, run_check
from ._core import ParsedFile

__all__ = ["DiscardedCopy", "find_discarded_model_copies", "assert_no_discarded_model_copy"]

_FunctionNode = Union[ast.FunctionDef, ast.AsyncFunctionDef]

#: Calls that only DISPLAY a value. Passing the copy to one of these does not hand the override to any consumer.
_LOG_METHODS = SERIOUS_LOG_METHODS | {"debug", "info", "warn", "log", "fatal"}
_SINK_FUNCTIONS = frozenset({"print", "repr", "str", "len", "id", "type", "isinstance", "hash", "bool"})


class DiscardedCopy:
    """One finding: the file, the function (qualified: ``Class.method``, ``outer.<locals>.inner``) and the line."""

    __slots__ = ("function", "lineno", "name", "path")

    def __init__(self, path: str, function: str, lineno: int, name: str) -> None:
        self.path = path
        self.function = function
        self.lineno = lineno
        self.name = name

    @property
    def key(self) -> str:
        """``path::function``: what an ``allowed`` entry names, so an entry covers one function in one file."""
        return f"{self.path}::{self.function}"

    def __repr__(self) -> str:
        return f"{self.path}:{self.lineno} {self.function}(): {self.name} = ...model_copy(update=...) reaches nothing"


_COPYING = frozenset({"model_copy", "replace"})


def _is_update_copy(node: Optional[ast.AST]) -> bool:
    """``<expr>.model_copy(update=...)`` or ``dataclasses.replace(obj, field=...)``."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    if node.func.attr == "model_copy":
        return any(k.arg == "update" for k in node.keywords)
    return node.func.attr == "replace" and dotted_chain(node.func.value) == "dataclasses" and bool(node.keywords)


def _loads_name(node: ast.AST | None, name: str) -> bool:
    """Whether ``name`` is loaded anywhere under ``node``."""
    return node is not None and any(isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load) for n in _fast_walk(node))


def _is_sink_call(call: ast.Call) -> bool:
    """``print(x)``, ``log.debug('%s', x)``, ``logging.info(x)``, ``self.logger.warning(x)``: displays, not consumers."""
    if isinstance(call.func, ast.Name):
        return call.func.id in _SINK_FUNCTIONS
    if isinstance(call.func, ast.Attribute) and call.func.attr in _LOG_METHODS:
        receiver = dotted_chain(call.func.value).rsplit(".", 1)[-1].lower()
        return "log" in receiver
    return False


def _hands_on(node: ast.AST, name: str) -> bool:
    """Whether this one node returns/yields ``name``, stores it into an attribute or subscript, or passes it to a call."""
    if isinstance(node, (ast.Return, ast.Yield, ast.YieldFrom)):
        return _loads_name(node.value, name)
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return any(isinstance(t, (ast.Attribute, ast.Subscript)) for t in targets) and _loads_name(node.value, name)
    if isinstance(node, ast.Call):
        if _is_sink_call(node):
            return False
        if any(_loads_name(a, name) for a in node.args) or any(_loads_name(k.value, name) for k in node.keywords):
            return True
        # ``name.method(...)`` hands the copy to its own method (e.g. ``cfg2.apply()``): the object is used.
        return isinstance(node.func, ast.Attribute) and node.func.attr != "model_copy" and _loads_name(node.func.value, name)
    return False


def _escapes(func: ast.AST, name: str, _seen: frozenset[str] = frozenset()) -> bool:
    """Whether ``name`` (or a local it is aliased to) reaches anything inside ``func`` (see :func:`_hands_on`)."""
    seen = _seen | {name}
    for node in _fast_walk(func):
        if _hands_on(node, name):
            return True
        # ``alias = name`` (or ``alias = name if c else other``) forwards the question to the alias.
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and not _is_update_copy(node.value) and _loads_name(node.value, name):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id not in seen and _escapes(func, t.id, seen) for t in targets):
                return True
    return False


def _own_scope(func: Union[_FunctionNode, ast.Module]) -> Iterator[ast.AST]:
    """Every node of *func* (a function or the module) that belongs to its own scope: nested functions, lambdas and classes are their own."""
    yield from body_nodes(func)
    if not isinstance(func, ast.Module):
        yield from own_nodes([*func.args.defaults, *[d for d in func.args.kw_defaults if d is not None]], SCOPE_TYPES)


_RESULT_DROPPED = "<result dropped>"


def _copies(func: Union[_FunctionNode, ast.Module]) -> Iterator[tuple[int, str]]:
    """``(line, local name)`` for each ``name = / name: T = / (name := ) <x>.model_copy(update=...)`` in *func*'s own scope,
    for a copy unpacked into a tuple target (``a, b = cfg.model_copy(...), 1``) and for a bare statement that drops the result."""
    for node in _own_scope(func):
        if isinstance(node, ast.Expr) and _is_update_copy(node.value):
            yield node.lineno, _RESULT_DROPPED
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple):
            for target in node.targets:
                if isinstance(target, ast.Tuple) and len(target.elts) == len(node.value.elts):
                    for tgt, val in zip(target.elts, node.value.elts):
                        if isinstance(tgt, ast.Name) and _is_update_copy(val):
                            yield node.lineno, tgt.id
        elif isinstance(node, ast.Assign) and _is_update_copy(node.value):
            yield from ((node.lineno, t.id) for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and _is_update_copy(node.value) and isinstance(node.target, ast.Name):
            yield node.lineno, node.target.id


def _find_in_file(parsed: ParsedFile) -> list[DiscardedCopy]:
    out: list[DiscardedCopy] = []
    if parsed.words.isdisjoint(_COPYING):
        return out
    copies = [call for call in nodes_of(parsed.tree, ast.Call) if _is_update_copy(call)]
    if not copies:
        return out
    holding = {id(function) for function in functions_around(parsed.tree, copies)}
    out.extend(DiscardedCopy(parsed.rel, "<module>", line, name) for line, name in _copies(parsed.tree) if not _escapes(parsed.tree, name))
    for qual, func in qualified_functions(parsed.tree):
        if id(func) not in holding:
            continue
        out.extend(DiscardedCopy(parsed.rel, qual, line, name) for line, name in _copies(func) if not _escapes(func, name))
    return out


def _find_check(files: Iterable[Path], repo_root: Path) -> FileCheck:
    return listed_check(
        [Path(p) for p in files], _find_in_file, lambda found, _scan: sorted(found, key=lambda d: (d.path, d.lineno)), min_files=1, rel_root=repo_root
    )


@checked_per_file(_find_check)
def find_discarded_model_copies(files: Iterable[Path], repo_root: Path) -> list[DiscardedCopy]:
    """Every local ``model_copy(update=...)`` result that is never returned, stored or passed on (logging it does not
    count). A copy is reported once, under the function whose scope it lives in. Unparsable files are not in this list;
    :func:`assert_no_discarded_model_copy` fails on them."""
    return run_check(_find_check(files, repo_root))


def _assert_check(files: Iterable[Path], repo_root: Path, allowed: Mapping[str, str], min_files: int = 1, allow_unparsed: bool = False) -> FileCheck:
    def report(unsorted: "list[DiscardedCopy]", scan: ScanResult) -> None:
        scan.assert_ok(allow_unparsed=allow_unparsed)
        found = sorted(unsorted, key=lambda d: (d.path, d.lineno))
        empty = sorted(k for k, v in allowed.items() if not str(v).strip())
        if empty:
            raise AssertionError(f"allowed entries need a reason: {empty}")
        bare = sorted(k for k in allowed if "::" not in k)
        if bare:
            raise AssertionError(f"allowed entries must name 'path::function' so they cover one function in one file, not every same-named one: {bare}")
        bad = [d for d in found if d.key not in allowed]
        stale = sorted(set(allowed) - {d.key for d in found})
        msgs = []
        if scan.unparsed:
            msgs.append(unparsed_listing(scan.unparsed, newline="\n  "))
        if bad:
            msgs.append("config copies built with model_copy(update=...) that no caller ever receives (the override is lost): " + "; ".join(map(repr, bad)))
        if stale:
            msgs.append(f"allowed entries with no discarded copy left: {stale}")
        if msgs:
            raise AssertionError("\n".join(msgs))

    return listed_check([Path(p) for p in files], _find_in_file, report, min_files=min_files, rel_root=repo_root)


@checked_per_file(_assert_check)
def assert_no_discarded_model_copy(
    files: Iterable[Path], repo_root: Path, allowed: Mapping[str, str], min_files: int = 1, allow_unparsed: bool = False
) -> None:
    """Fail on a discarded ``model_copy(update=...)`` outside ``allowed`` (``"path::function"`` -> reason; ``path`` is
    relative to *repo_root*, ``function`` qualified as in the finding); stale, unreasoned or bare-name entries fail too,
    as do unparsable files and fewer than *min_files* parsed files."""
    run_check(_assert_check(files, repo_root, allowed, min_files, allow_unparsed))
