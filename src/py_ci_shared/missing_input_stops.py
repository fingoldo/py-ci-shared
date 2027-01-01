"""A missing input file stops the program instead of being read as an empty one.

"The file is not here" and "the file has no rows" are two facts. A reader that answers both with ``[]`` makes the program that asked
write a poorer result, and nothing says so. Reported:

* ``absent-is-empty``: a branch taken because ``X.exists()`` (``is_file``, ``is_dir``, ``os.path.exists``, ``os.path.isfile``, ``os.path.isdir``) is false
  that ends in an empty answer: ``if not X.exists(): return []``, ``return load(X) if X.exists() else {}``, ``if X.exists(): return load(X)``
  followed by ``return []``, ``rows = {}`` in the ``else``, a loop that goes on with ``continue``;
* ``absent-is-skipped``: ``if X.exists():`` without an ``else`` around the reading of ``X``, so that a missing file leaves no trace;
* ``unreadable-is-empty``: ``except OSError`` (``FileNotFoundError``, ``PermissionError``, ``IOError``) with an empty answer, ``pass`` or ``continue``
  and no word of it: one that logs at WARNING or above, prints, writes to stderr or passes the caught error on (``failed.append(str(exc))``) is
  heard, and so is one with the reason of another gate
  (``# best-effort:``, ``# swallow-ok:``, ``# fail-closed:``).

Empty is ``0``, ``""``, ``[]``, ``{}``, ``()``, ``set()`` and the like, a name that was set to one of them and not used since (``rows = []`` above the
branch, ``return rows`` in it), a container of empty values, and the bare ``return`` of a generator. Printing a
line before an ``absent-`` branch changes nothing: the result is as poor. Nearest correct code, not reported:

* a branch that raises, exits or makes the file;
* ``None`` and ``False``, which the caller can tell from a file without rows;
* a file that the same module writes (``OUT.write_text``, ``OUT.open("a")``, ``write_rows(OUT, rows)``): before the first run there is none. A parameter
  counts as its default, so ``def load(path=OUT)`` is covered;
* ``for child in folder.iterdir(): if not child.is_file(): continue`` (``glob``, ``rglob``): the path was found, and the question is what it is.

Where nothing is the right answer (a cache, the first run of a program that appends, a file that not every installation has), the place says so:
``# absent-ok: <reason>`` on the line of the branch or directly above it.

Usage in a consumer's meta test::

    from py_ci_shared.missing_input_stops import assert_missing_inputs_stop

    def test_a_missing_input_stops_the_builder():
        assert_missing_inputs_stop("src/builders", remedy="raise InputsUnavailableError")
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ParsedFile
from ._core.markers import has_marker, marker_hint, marker_reason, own_lines
from ._core.node_index import child_nodes, walk
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check

__all__ = ["MARKER", "assert_missing_inputs_stop", "find_missing_inputs_read_as_empty"]

MARKER = "absent-ok"
RULE_EMPTY = "absent-is-empty"
RULE_SKIPPED = "absent-is-skipped"
RULE_UNREADABLE = "unreadable-is-empty"
_ASKS = frozenset({"exists", "is_file", "is_dir", "isfile", "isdir"})
_ERRORS = frozenset({"OSError", "IOError", "EnvironmentError", "FileNotFoundError", "PermissionError"})
_MAKERS = frozenset({"set", "frozenset", "dict", "list", "tuple", "Counter", "defaultdict", "iter"})
_READS = frozenset({"open", "read_text", "read_bytes", "iterdir", "glob", "rglob", "load", "loads"})
_WRITES = re.compile(r"(?:^|_)(?:write|append|save|dump|store|replace|publish)|to_csv|to_parquet")
_SAYS_SO = frozenset({"warning", "warn", "error", "exception", "critical", "print", "write"})
_OTHER_MARKERS = ("best-effort", "swallow-ok", "fail-closed")
_Roots = Union[str, Path, Iterable[Union[str, Path]]]


def _empty(node: Optional[ast.expr], blank: frozenset[str] = frozenset()) -> bool:
    """Whether *node* looks like the content of a file that has none; *blank* are the names that hold nothing here.

    ``None`` and ``False`` can be told from it, so they are no empty content."""
    if isinstance(node, ast.Name):
        return node.id in blank
    if isinstance(node, ast.Constant):
        return type(node.value) in (int, float, str, bytes) and not node.value
    if isinstance(node, ast.Dict):
        return all(_empty(value, blank) for value in node.values)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_empty(value, blank) for value in node.elts)
    if isinstance(node, ast.Call):
        name = str(getattr(node.func, "id", None) or getattr(node.func, "attr", ""))
        return name in _MAKERS and not node.keywords and all(_empty(arg, blank) or (name == "defaultdict" and isinstance(arg, ast.Name)) for arg in node.args)
    return False


def _asked(node: ast.expr) -> Optional[str]:
    """The path whose presence the call *node* asks about, as source text."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _ASKS):
        return None
    path = node.args[0] if node.args else node.func.value
    if isinstance(path, ast.Call) and getattr(path.func, "id", "") == "Path" and len(path.args) == 1:
        path = path.args[0]
    return ast.unparse(path)


def _paths(test: ast.expr, *, absent: bool) -> list[str]:
    """The paths whose absence (or presence) makes *test* true."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _paths(test.operand, absent=not absent)
    if isinstance(test, ast.BoolOp):
        return [path for value in test.values for path in _paths(value, absent=absent)]
    if isinstance(test, ast.Call) and getattr(test.func, "id", "") in {"all", "any"} and len(test.args) == 1:
        inner = getattr(test.args[0], "elt", None)
        return _paths(inner, absent=absent) if inner is not None else []
    path = None if absent else _asked(test)
    return [path] if path else []


def _ends_a_generator(statement: ast.Return, makers: frozenset[int]) -> bool:
    """Whether the bare *statement* ends a generator, whose caller then sees no items."""
    return statement.value is None and id(statement) in makers


def _gives_nothing(body: Sequence[ast.stmt], makers: frozenset[int], *, blank: frozenset[str] = frozenset(), falls_through: bool = False) -> bool:
    """Whether the branch *body* ends in an empty answer: an empty return, the next turn of a loop, or names set to nothing."""
    if not body:
        return falls_through
    last = body[-1]
    if any(isinstance(node, ast.Raise) for statement in body for node in walk(statement)):
        return False
    if isinstance(last, ast.Return):
        return _ends_a_generator(last, makers) if last.value is None else _empty(last.value, blank)
    if isinstance(last, ast.Continue):
        return True
    if isinstance(last, (ast.Assign, ast.AnnAssign)):
        return last.value is not None and _empty(last.value)
    return falls_through and isinstance(last, ast.Pass)


def _reads(body: Sequence[ast.stmt], paths: Sequence[str]) -> bool:
    """Whether *body* reads one of *paths*, itself or by handing it to a function that loads."""
    for statement in body:
        for node in walk(statement):
            if not isinstance(node, ast.Call):
                continue
            name = str(getattr(node.func, "id", None) or getattr(node.func, "attr", ""))
            if not (name in _READS or "read" in name or "load" in name):
                continue
            used = [ast.unparse(arg) for arg in node.args]
            if isinstance(node.func, ast.Attribute):
                used.append(ast.unparse(node.func.value))
            if any(path == text or path in text for path in paths for text in used):
                return True
    return False


def _written(tree: ast.Module) -> set[str]:
    """The paths that the code of *tree* writes, as source text."""
    found: set[str] = set()
    for node in walk(tree):
        if not isinstance(node, ast.Call):
            continue
        owner = node.func.value if isinstance(node.func, ast.Attribute) else None
        name = str(getattr(node.func, "id", None) or getattr(node.func, "attr", ""))
        if name == "open":
            mode = [arg.value for arg in [*node.args, *(word.value for word in node.keywords if word.arg == "mode")] if isinstance(arg, ast.Constant)]
            if not any(isinstance(text, str) and set(text) & set("wax+") and len(text) < 4 for text in mode):
                continue
            paths: list[Optional[ast.expr]] = [owner] if owner is not None and not node.args[1:] else [*node.args[:1]]
        elif name in {"write_text", "write_bytes", "touch"}:
            paths = [owner]
        elif _WRITES.search(name):
            paths = [*node.args, *(word.value for word in node.keywords)]
        else:
            continue
        found.update(ast.unparse(path) for path in paths if isinstance(path, (ast.Name, ast.Attribute)))
    return found


class _Module:
    """What the findings of one file need to know about the whole of it."""

    def __init__(self, tree: ast.Module) -> None:
        """Collect the written paths, the defaults of the parameters and the returns of generators."""
        written = _written(tree)
        self.own: dict[int, set[str]] = {}
        makers: set[int] = set()
        for function in (node for node in walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
            inside = list(_own_nodes(function))
            if any(isinstance(node, (ast.Yield, ast.YieldFrom)) for node in inside):
                makers.update(id(node) for node in inside if isinstance(node, ast.Return))
            parameters = function.args
            places = [*parameters.posonlyargs, *parameters.args]
            defaults = dict(zip([arg.arg for arg in places][::-1], parameters.defaults[::-1]))
            defaults.update({arg.arg: value for arg, value in zip(parameters.kwonlyargs, parameters.kw_defaults) if value is not None})
            named = {arg.arg for arg in [*places, *parameters.kwonlyargs]}
            # A parameter without a default may be any file, whatever another function does with a parameter of the same name.
            here = (written - named) | {name for name, value in defaults.items() if ast.unparse(value) in written}
            here |= named & _written_names(inside)
            self.own.update((id(node), here) for node in inside)
        self.written = written
        self.listed: set[int] = set()
        for loop in (node for node in walk(tree) if isinstance(node, ast.For) and isinstance(node.target, ast.Name)):
            if any(isinstance(node, ast.Attribute) and node.attr in {"iterdir", "glob", "rglob"} for node in walk(loop.iter)):
                found = loop.target.id  # type: ignore[attr-defined]
                self.listed.update(id(node) for statement in loop.body for node in walk(statement) if isinstance(node, ast.If) and _paths(node.test, absent=True) == [found])
        self.makers = frozenset(makers)

    def writes(self, node: ast.AST, path: str) -> bool:
        """Whether this module writes the *path* that the branch *node* asks about."""
        return path in self.own.get(id(node), self.written)


def _written_names(nodes: Iterable[ast.AST]) -> set[str]:
    """The paths that *nodes* write."""
    return _written(ast.Module(body=[node for node in nodes if isinstance(node, ast.Call)], type_ignores=[]))  # type: ignore[misc]


def _own_nodes(function: ast.AST) -> Iterator[ast.AST]:
    """The nodes of one function; a nested one is a function of its own."""
    todo = list(child_nodes(function))
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            todo.extend(child_nodes(node))


def _caught(handler: ast.ExceptHandler) -> bool:
    """Whether *handler* is for a file that cannot be opened."""
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any((getattr(kind, "id", None) or getattr(kind, "attr", "")) in _ERRORS for kind in kinds)


def _heard(handler: ast.ExceptHandler) -> bool:
    """Whether *handler* says that the file could not be read."""
    if handler.name and any(isinstance(node, ast.Name) and node.id == handler.name for statement in handler.body for node in walk(statement)):
        return True
    calls = [node.func for statement in handler.body for node in walk(statement) if isinstance(node, ast.Call)]
    return any((getattr(call, "id", None) or getattr(call, "attr", "")) in _SAYS_SO for call in calls)


def _blocks(tree: ast.Module) -> Iterator[list[ast.stmt]]:
    """Every list of statements of *tree*."""
    for node in walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if isinstance(block, list) and block and isinstance(block[0], ast.stmt):
                yield block


def _still_blank(blank: frozenset[str], statement: ast.stmt) -> frozenset[str]:
    """The names of *blank* that hold nothing after *statement* too, and the one that it sets to nothing."""
    returned = {id(node) for answer in walk(statement) if isinstance(answer, ast.Return) for node in walk(answer)}
    touched = {node.id for node in walk(statement) if isinstance(node, ast.Name) and id(node) not in returned}
    targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target] if isinstance(statement, ast.AnnAssign) else []
    made = {target.id for target in targets if isinstance(target, ast.Name)} if _empty(getattr(statement, "value", None)) else set()
    return (blank - touched) | made


def _of_if(node: ast.If, after: Optional[ast.stmt], makers: frozenset[int], blank: frozenset[str]) -> Optional[tuple[str, str]]:
    """``(rule, path)`` for one ``if`` and the statement that follows it; *blank* are the names that hold nothing at this point."""
    gone = _paths(node.test, absent=True)
    if gone:
        return (RULE_EMPTY, gone[0]) if _gives_nothing(node.body, makers, blank=blank) else None
    there = _paths(node.test, absent=False)
    if not there:
        return None
    if node.orelse:
        return (RULE_EMPTY, there[0]) if _gives_nothing(node.orelse, makers, blank=blank) else None
    if isinstance(node.body[-1], (ast.Return, ast.Continue)):
        return (RULE_EMPTY, there[0]) if isinstance(node.body[-1], ast.Return) and isinstance(after, ast.Return) and _gives_nothing([after], makers, blank=blank) else None
    return (RULE_SKIPPED, there[0]) if _reads(node.body, there) else None


_SAYS = {
    RULE_EMPTY: "when {} is missing the answer is an empty one",
    RULE_SKIPPED: "{} is read only if it is there, and nothing says that it was not",
    RULE_UNREADABLE: "a file that cannot be opened ({}) is answered with nothing",
}


def _of_statements(tree: ast.Module, makers: frozenset[int]) -> Iterator[tuple[ast.AST, str, str]]:
    """``(place, rule, path)`` of every ``if`` of *tree* that answers a missing file with nothing."""
    for block in _blocks(tree):
        blank: frozenset[str] = frozenset()
        for place, statement in enumerate(block):
            if isinstance(statement, ast.If):
                hit = _of_if(statement, block[place + 1] if place + 1 < len(block) else None, makers, blank)
                if hit:
                    yield (statement, *hit)
            blank = _still_blank(blank, statement)


def _of_expressions(tree: ast.Module, makers: frozenset[int]) -> Iterator[tuple[ast.AST, str, str]]:
    """The same for every conditional expression and every handler of *tree*."""
    for node in walk(tree):
        if isinstance(node, ast.IfExp):
            gone, there = _paths(node.test, absent=True), _paths(node.test, absent=False)
            if (gone and _empty(node.body)) or (there and _empty(node.orelse)):
                yield node, RULE_EMPTY, (gone or there)[0]
        elif isinstance(node, ast.ExceptHandler) and node.type is not None and _caught(node) and not _heard(node) and _gives_nothing(node.body, makers, falls_through=True):
            yield node, RULE_UNREADABLE, ast.unparse(node.type)


def _findings_in(parsed: ParsedFile) -> Iterator[Finding]:
    """The findings of one file."""
    module = _Module(parsed.tree)
    for node, rule, what in [*_of_statements(parsed.tree, module.makers), *_of_expressions(parsed.tree, module.makers)]:
        if id(node) in module.listed or module.writes(node, what):
            continue
        if rule == RULE_UNREADABLE and any(has_marker(parsed.lines, other, *own_lines(node)) for other in _OTHER_MARKERS):
            continue
        reason = marker_reason(parsed.lines, MARKER, *own_lines(node))
        if not reason:
            yield Finding(parsed.rel, getattr(node, "lineno", 1), rule, _SAYS[rule].format(what) + marker_hint(MARKER, reason))


def _check(root: _Roots, *, min_files: int = 1, allow_unparsed: bool = False, use_git: Optional[bool] = None) -> FileCheck:
    """The gate as a per-file check."""
    return findings_check(root, _findings_in, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


@checked_per_file(_check)
def find_missing_inputs_read_as_empty(root: _Roots, *, min_files: int = 1, allow_unparsed: bool = False, use_git: Optional[bool] = None) -> list[Finding]:
    """Every branch under *root* (a folder or a list of files) that answers a missing file with nothing, sorted by path and line."""
    found: list[Finding] = run_check(_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
    return found


def _assert_check(
    root: _Roots, *, remedy: str = "raise an error that names the file", min_files: int = 1, allow_unparsed: bool = False, use_git: Optional[bool] = None
) -> FileCheck:
    """The gate with its verdict."""

    def report(found: list[Finding]) -> None:
        """Fail on any finding."""
        if found:
            raise AssertionError(f"{len(found)} missing file(s) read as empty; {remedy}:\n  " + "\n  ".join(f.render() for f in found))

    return _check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_missing_inputs_stop(
    root: _Roots, *, remedy: str = "raise an error that names the file", min_files: int = 1, allow_unparsed: bool = False, use_git: Optional[bool] = None
) -> None:
    """Fail on a branch that answers a missing file with nothing and gives no reason. *remedy* is the repair that the message names."""
    run_check(_assert_check(root, remedy=remedy, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
