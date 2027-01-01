"""A threading.Thread must be daemonised, joined, or owned by a context manager.

A non-daemon thread keeps the interpreter alive at exit. pyutilz's ``UtilizationMonitor`` started a sampler thread that
hung exit whenever a caller forgot ``.stop()`` (2026-07-21 round 2).

Judged: each call of ``threading.Thread``, of ``threading.Timer`` and of a class of the same module that derives from one of
them. The call is accepted when one of these holds:

* it passes ``daemon=True``, or the class makes itself a daemon (``super().__init__(daemon=True)``, ``self.daemon = True``);
* its object is joined, or has ``.daemon = True`` assigned, in the enclosing function (source files), or anywhere in the
  module for a test file (test helpers start a thread and the test joins it); a timer may also be cancelled;
* it is created inside a class that defines both ``__enter__`` and ``__exit__``, or in a ``with`` statement;
* it is assigned to ``self.<attr>``, or to a name of the module, and that name is joined or made a daemon anywhere in the module.

A thread kept in a container (``ts.append(Thread(...))``, ``ts = [Thread(...) for ...]``, ``self._by_name[name] = Thread(...)``,
also by way of a local name) is joined by a loop over that container. A method of a thread class that calls ``self.join()``
counts as a join.

Default scope is source files only: test directories are skipped unless ``include_tests=True``, in which case a test file
gets the module-wide join rule. Accepted deliberately with ``# thread-ok: <reason>`` on the call's line or the line above;
a marker with no reason is a finding.

Usage::

    from py_ci_shared.thread_lifecycle import assert_thread_lifecycle

    def test_threads_are_owned():
        assert_thread_lifecycle("mypackage", min_files=20)
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ImportAliases, ParsedFile, child_nodes, nodes_of, walk
from ._core.gate_contract import check_scan
from ._core.markers import marker_hint, marker_reason, own_lines
from ._core.shared_helpers import assigned, assigned_names, constant_of, is_test_path
from ._gate_report import collect_findings
from ._core.vocabulary import COLLECTION_ADDERS

__all__ = ["MARKER", "RULE", "assert_thread_lifecycle", "find_thread_lifecycle"]

RULE = "thread-lifecycle"
MARKER = "thread-ok"

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
#: Thread class -> the methods that end one of its objects.
_ENDS = {"threading.Thread": frozenset({"join"}), "threading.Timer": frozenset({"join", "cancel"})}
_ADDERS = COLLECTION_ADDERS
#: Methods and calls that hand out the elements of a container.
_ELEMENTS = frozenset({"values", "items", "copy", "pop", "popleft", "get"})
_WRAPPERS = frozenset({"list", "tuple", "set", "reversed", "sorted", "enumerate"})
_DISPLAYS = (ast.List, ast.Tuple, ast.Set, ast.Dict, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.IfExp)
_NESTED_LOOPS = 3


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: parent for parent in walk(tree) for child in child_nodes(parent)}


def _enclosing(node: ast.AST, parents: dict[ast.AST, ast.AST], kinds: tuple[type, ...]) -> Optional[ast.AST]:
    cur = parents.get(node)
    while cur is not None and not isinstance(cur, kinds):
        cur = parents.get(cur)
    return cur


def _is_true(expr: ast.expr) -> bool:
    return isinstance(expr, ast.Constant) and expr.value is True


def _is_daemon_kw(call: ast.Call, tree: ast.Module) -> bool:
    flags = [constant_of(kw.value, tree) for kw in call.keywords if kw.arg == "daemon"]
    return any(flag is not None and flag.value is True for flag in flags)


def _key(expr: ast.expr) -> Optional[tuple[str, ...]]:
    """A context-free identity for a Name (``("n", id)``) or a Name attribute (``("a", id, attr)``); None for anything else."""
    if isinstance(expr, ast.Name):
        return ("n", expr.id)
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
        return ("a", expr.value.id, expr.attr)
    return None


def _container(expr: ast.expr) -> ast.expr:
    """What *expr* takes its thread from: ``ts`` for ``ts[0]``, ``ts.pop()``, ``list(ts)`` and ``ts.values()``, else *expr* itself."""
    while True:
        if isinstance(expr, ast.Subscript):
            expr = expr.value
        elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr in _ELEMENTS:
            expr = expr.func.value
        elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id in _WRAPPERS and expr.args:
            expr = expr.args[0]
        else:
            return expr


def _loop_variables(node: ast.AST, key: tuple[str, ...]) -> Iterator[ast.Name]:
    """The variables that a loop or a comprehension starting at *node* binds to the elements of the container *key*."""
    loops = [(node.target, node.iter)] if isinstance(node, (ast.For, ast.AsyncFor)) else [(g.target, g.iter) for g in getattr(node, "generators", ())]
    for target, source in loops:
        if _key(_container(source)) == key:
            yield from (n for n in nodes_of(target, ast.Name))


def _ends_it(node: ast.AST, key: tuple[str, ...], ends: frozenset[str]) -> bool:
    """*node* joins the thread *key* names (or an element of the container it names), or makes it a daemon."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        ended = node.func.attr in ends or (node.func.attr == "setDaemon" and any(map(_is_true, node.args)))
        return ended and _key(_container(node.func.value)) == key
    return any(isinstance(t, ast.Attribute) and t.attr == "daemon" and _is_true(value) and _key(_container(t.value)) == key for t, value in assigned(node))


def _ended(scope: ast.AST, key: tuple[str, ...], ends: frozenset[str], depth: int = 0) -> bool:
    """Whether *scope* ends the thread *key* names, directly or in a loop over the container it names."""
    for node in walk(scope):
        if _ends_it(node, key, ends):
            return True
        if depth < _NESTED_LOOPS and any(_ended(node, ("n", variable.id), ends, depth + 1) for variable in _loop_variables(node, key)):
            return True
    return False


def _is_wrapper(node: ast.AST) -> bool:
    return isinstance(node, _DISPLAYS) or (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _WRAPPERS)


def _receivers(value: ast.AST, parents: dict[ast.AST, ast.AST]) -> list[ast.expr]:
    """Where *value* is stored: ``t = <value>``, ``self.t: T = <value>``, ``ts = [<value> for ...]``, ``ts.append(<value>)``, ``by_name[n] = <value>``."""
    parent = parents.get(value)
    while parent is not None and _is_wrapper(parent):
        parent = parents.get(parent)
    if parent is None:
        return []
    if isinstance(parent, ast.Call) and isinstance(parent.func, ast.Attribute) and parent.func.attr in _ADDERS:
        return [_container(parent.func.value)]
    targets = [parent.target] if isinstance(parent, ast.AugAssign) else [target for target, _ in assigned(parent)]
    return [_container(part) for target in targets for part in (target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target])]


def _owners(call: ast.Call, parents: dict[ast.AST, ast.AST], scope: ast.AST) -> list[ast.expr]:
    """The names and attributes the thread object is stored in, also when a local name hands it on (``t = Thread(...); ts.append(t)``)."""
    direct = _receivers(call, parents)
    local = {owner.id for owner in direct if isinstance(owner, ast.Name)}
    uses = [node for node in nodes_of(scope, ast.Name) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in local]
    return [*direct, *(owner for use in uses for owner in _receivers(use, parents))]


def _binds(function: ast.AST, name: str) -> bool:
    """*name* is a local of *function*; one it declares ``global`` or ``nonlocal``, or only reads, belongs to a scope further out."""
    nodes = list(walk(function))
    if any(isinstance(node, (ast.Global, ast.Nonlocal)) and name in node.names for node in nodes):
        return False
    written = (node for node in nodes if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load))
    return any(node.id == name for node in written) or any(node.arg == name for node in nodes if isinstance(node, ast.arg))


def _scope_of(key: tuple[str, ...], function: ast.AST, tree: ast.Module, parents: dict[ast.AST, ast.AST]) -> ast.AST:
    """Where to look for the end of the thread: the function that binds the name, or the whole module for a module name and an attribute."""
    if key[0] == "a":
        return tree
    while function is not tree and not _binds(function, key[1]):
        function = _enclosing(function, parents, _FUNCTIONS) or tree
    return function


def _in_context_manager_class(call: ast.Call, parents: dict[ast.AST, ast.AST]) -> bool:
    cls = _enclosing(call, parents, (ast.ClassDef,))
    if not isinstance(cls, ast.ClassDef):
        return False
    names = {n.name for n in cls.body if isinstance(n, _FUNCTIONS)}
    return {"__enter__", "__exit__"} <= names


def _accepted(call: ast.Call, ends: frozenset[str], tree: ast.Module, parents: dict[ast.AST, ast.AST], test_file: bool) -> bool:
    if _is_daemon_kw(call, tree) or _in_context_manager_class(call, parents) or isinstance(parents.get(call), ast.withitem):
        return True
    function = _enclosing(call, parents, _FUNCTIONS) or tree
    for owner in _owners(call, parents, function):
        key = _key(owner)
        if key is not None and _ended(tree if test_file else _scope_of(key, function, tree, parents), key, ends):
            return True
    return False


def _is_daemon_class(cls: ast.ClassDef) -> bool:
    """The class makes its own objects daemons, or takes the flag from its caller (then this module does not tell)."""
    if any(name == "daemon" and _is_true(value) for stmt in cls.body for name, value in assigned_names(stmt)):
        return True
    for node in nodes_of(cls, ast.Call):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "__init__":
            if any(kw.arg == "daemon" and not (isinstance(kw.value, ast.Constant) and kw.value.value in (False, None)) for kw in node.keywords):
                return True
    return _ended(cls, ("n", "self"), frozenset())


def _thread_classes(tree: ast.Module, aliases: ImportAliases) -> dict[str, frozenset[str]]:
    """``{class: the methods that end its objects}`` for each class of the module that derives from a thread class and is no daemon."""
    known: dict[str, Optional[frozenset[str]]] = {}
    grew = True
    while grew:  # a base class may stand below the class that derives from it in walk order
        grew = False
        for cls in nodes_of(tree, ast.ClassDef):
            bases = [known.get(getattr(base, "id", ""), _ENDS.get(aliases.qualified_name(base) or "", frozenset())) for base in cls.bases]
            if cls.name in known or not any(ends is None or ends for ends in bases):
                continue
            inherited = frozenset(end for ends in bases for end in ends or ())
            own = {fn.name for fn in cls.body if isinstance(fn, _FUNCTIONS) and _ended(fn, ("n", "self"), inherited)}
            known[cls.name] = None if None in bases or _is_daemon_class(cls) else inherited | own
            grew = True
    return {name: ends for name, ends in known.items() if ends is not None}


def _constructed(tree: ast.Module, aliases: ImportAliases) -> Iterator[tuple[ast.Call, str, frozenset[str]]]:
    """``(call, thread class, the methods that end the object)`` for every call in *tree* that makes a thread."""
    own = _thread_classes(tree, aliases)
    for call in nodes_of(tree, ast.Call):
        name = getattr(call.func, "id", "")
        shown = name if name in own else aliases.qualified_name(call.func) or ""
        ends = own.get(shown) or _ENDS.get(shown)
        if ends is not None:
            yield call, shown, ends


def _file_findings(parsed: ParsedFile) -> list[Finding]:
    made = list(_constructed(parsed.tree, ImportAliases.from_tree(parsed.tree)))
    parents = _parents(parsed.tree) if made else {}
    test_file = is_test_path(parsed.rel)
    out: list[Finding] = []
    for call, shown, ends in made:
        if _accepted(call, ends, parsed.tree, parents, test_file):
            continue
        reason = marker_reason(parsed.lines, MARKER, *own_lines(call))
        if reason:
            continue
        ended = "never cancelled, joined" if "cancel" in ends else "never joined"
        out.append(
            Finding(
                parsed.rel,
                call.lineno,
                RULE,
                f"non-daemon `{shown}` is {ended}, daemonised, or owned by a context manager; it keeps the interpreter alive at exit{marker_hint(MARKER, reason)}",
            )
        )
    return out


def find_thread_lifecycle(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every thread made under *root* with no daemon flag, join, or context-manager owner, sorted by path and line."""
    found, scan = collect_findings(root, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git, file_findings=_file_findings)
    check_scan(scan, min_files=min_files, allow_unparsed=allow_unparsed)
    return found


def assert_thread_lifecycle(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any unowned non-daemon thread."""
    found = find_thread_lifecycle(
        root,
        skip_dir_names=skip_dir_names,
        include_tests=include_tests,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )
    if found:
        raise AssertionError(f"{len(found)} {RULE} finding(s):\n  " + "\n  ".join(f.render() for f in found))
