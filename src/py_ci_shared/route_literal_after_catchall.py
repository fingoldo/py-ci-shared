"""A literal route must not come after a same-shape parameter route that shadows it.

Starlette and FastAPI match routes in registration order. ``@router.get("/words/{sense_id}")`` declared before
``@router.get("/words/search")`` answers every request to ``/words/search`` with the catch-all and raises no error (glossum
2026-07-21 API audit finding 14).

Per router object and HTTP method, in the order the routes are registered, a later route is shadowed by an earlier one when both
have the same number of segments, every segment of the earlier one matches whatever the later one matches there, and the two paths
are not the same shape. A plain ``{param}`` (or ``{param:str}``) matches any segment, ``{param:int}`` only digits, and a literal only
itself. A ``{name:path}`` converter matches several segments, so a route that has one is not compared: it neither shadows a
sibling here nor counts as shadowed.

A route is read from every spelling that registers one: the method decorators, ``api_route`` and ``route`` with ``methods=`` (GET
without it), the ``websocket`` forms, ``router.add_api_route(...)`` and its siblings, and ``path=`` given by keyword. Two routes are
compared only when they sit on the same object: a local ``router`` in one factory function is not the ``router`` of another, and the
order in which two functions run is not known here. Not judged: a ``methods=`` that is no literal list, a part of the path that is
computed (``f"/{PREFIX}/{{id}}"`` is compared with routes that have the same ``{PREFIX}`` there), and a ``routes=[Route(...)]`` table.

Router objects are opt-in by name, because a router is only known by the variable it is bound to: pass
``router_names=("router",)`` (an empty tuple is a usage error, not a pass); ``self.router`` and ``app.router`` go by their last name.
Accepted deliberately with ``# route-order-ok: <reason>`` on the decorator's line or the line above; a marker with no reason is a finding.

Usage::

    from py_ci_shared.route_literal_after_catchall import assert_route_literal_after_catchall

    def test_routes_are_not_shadowed():
        assert_route_literal_after_catchall("mypackage", router_names=("router", "api"), min_files=20)
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ParsedFile, Scope, iter_scopes
from ._core.gate_contract import check_scan
from ._core.markers import marker_hint, marker_reason
from ._core.node_index import dotted_name
from ._core.scopes import function_param_names
from ._core.shared_helpers import argument, constant_of
from ._core.unparse import unparse_stable
from ._gate_report import collect_findings

__all__ = ["MARKER", "RULE", "assert_route_literal_after_catchall", "find_route_literal_after_catchall"]

RULE = "route-literal-after-catchall"
MARKER = "route-order-ok"
_VERBS = frozenset({"get", "post", "put", "delete", "patch", "head", "options", "trace"})
_SOCKETS = frozenset({"websocket", "websocket_route", "add_websocket_route", "add_api_websocket_route"})
#: Registrations that name their methods themselves, with the position ``methods`` has in the call.
_METHODS_AT = {"api_route": 1, "route": 1, "add_api_route": 2, "add_route": 2}
#: What the converter of a path parameter matches in Starlette; ``path`` crosses a slash and is never compared.
_CONVERTERS = {
    "str": "[^/]+",
    "int": "[0-9]+",
    "float": r"[0-9]+(?:\.[0-9]+)?",
    "uuid": "[0-9a-fA-F]{8}-?(?:[0-9a-fA-F]{4}-?){3}[0-9a-fA-F]{12}",
}
_PARAM = re.compile(r"\{[^{}:]+(?::([^{}]+))?\}")
#: Stands around the source of a path part that cannot be read here, so that it equals only itself.
_UNREAD = "\0"


@dataclass(frozen=True)
class _Route:
    line: int
    #: The place of the registration in the order the file runs.
    order: tuple[int, int, int]
    #: The object it is made on: the scope that binds the name, the name as written, the line that bound it last.
    router: tuple[int, str, int]
    #: The scope it is written in and the ones around it.
    scopes: tuple[int, ...]
    methods: frozenset[str]
    path: str

    @property
    def segments(self) -> list[str]:
        """The path by segment, with ``{id}`` and ``{name:str}`` both as ``{str}`` and ``{n:int}`` as ``{int}``."""
        return _PARAM.sub(lambda param: "{" + (param[1] or "str") + "}", self.path).split("/")


def _registrations(scope: Scope) -> Iterator[tuple[tuple[int, int, int], bool, ast.Call]]:
    """``(order, whether it is a decorator, call)`` of the calls in *scope* that can register a route; the lowest decorator of a function is applied first."""
    for node in scope.nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for index, decorator in enumerate(node.decorator_list):
                if isinstance(decorator, ast.Call):
                    yield (node.lineno, node.col_offset, -index), True, decorator
        elif isinstance(node, ast.Call):
            applied = isinstance(node.func, ast.Call)  # router.get("/words")(handler)
            yield (node.lineno, node.col_offset, 0), applied, node.func if isinstance(node.func, ast.Call) else node


def _methods(call: ast.Call, name: str) -> frozenset[str]:
    """The methods the registration *name* answers; none when they are not written out."""
    if name in _VERBS:
        return frozenset({name})
    if name in _SOCKETS:
        return frozenset({"websocket"})
    if name not in _METHODS_AT:
        return frozenset()
    given = argument(call, _METHODS_AT[name], "methods")
    if given is None or (isinstance(given, ast.Constant) and given.value is None):
        return frozenset({"get"})
    listed = given.elts if isinstance(given, (ast.List, ast.Tuple, ast.Set)) else []
    return frozenset(item.value.lower() for item in listed if isinstance(item, ast.Constant) and isinstance(item.value, str))


def _path_text(node: ast.expr, tree: ast.Module) -> str:
    """The text of a path; a part that cannot be read here stays as its source between two ``_UNREAD``."""
    if isinstance(node, ast.JoinedStr):
        return "".join(_path_text(part, tree) for part in node.values)
    if isinstance(node, ast.FormattedValue):
        return _path_text(node.value, tree)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _path_text(node.left, tree) + _path_text(node.right, tree)
    known = constant_of(node, tree)
    return known.value if known is not None and isinstance(known.value, str) else f"{_UNREAD}{unparse_stable(node)}{_UNREAD}"


def _bound_at(name: str, scope: Scope) -> list[int]:
    """The lines on which *scope* itself binds *name*; a parameter counts for the line of the ``def``."""
    lines = [node.lineno for node in scope.nodes if isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, ast.Store)]
    if scope.node is not None and name in function_param_names(scope.node):
        lines.append(scope.node.lineno)
    return lines


def _router_of(owner: ast.expr, scope: Scope, line: int, names: frozenset[str]) -> Optional[tuple[int, str, int]]:
    """Which object *owner* is when a statement of *scope* on *line* reads it, or None when it is not one of the named routers."""
    written = dotted_name(owner)
    if written.rpartition(".")[2] not in names:
        return None
    name, home = written.partition(".")[0], scope
    bound = _bound_at(name, home)
    while not bound and home.parent is not None:
        home = home.parent
        bound = [] if isinstance(home.node, ast.ClassDef) else _bound_at(name, home)  # a method does not see the names of its class
    return id(home), written, max((at for at in bound if home is not scope or at <= line), default=0)


def _route_of(
    call: ast.Call, decorates: bool, names: frozenset[str], scope: Scope, tree: ast.Module
) -> Optional[tuple[tuple[int, str, int], frozenset[str], str]]:
    """``(router, methods, path)`` when *call* registers a route on one of the named routers, else None."""
    func = call.func
    if not isinstance(func, ast.Attribute) or func.attr.startswith("add_") is decorates:
        return None
    router = _router_of(func.value, scope, call.lineno, names)
    methods = _methods(call, func.attr) if router else frozenset()
    path = argument(call, 0, "path") if methods else None
    return None if router is None or path is None else (router, methods, _path_text(path, tree))


def _routes(tree: ast.Module, names: frozenset[str]) -> list[_Route]:
    """Every route the file registers on a named router, in the order it registers them."""
    routes: list[_Route] = []
    around: dict[int, tuple[int, ...]] = {}
    for scope in iter_scopes(tree):
        around[id(scope)] = (id(scope), *(around[id(scope.parent)] if scope.parent is not None else ()))
        for order, decorates, call in _registrations(scope):
            found = _route_of(call, decorates, names, scope, tree)
            if found is not None:
                routes.append(_Route(call.lineno, order, found[0], around[id(scope)], found[1], found[2]))
    return sorted(routes, key=lambda route: route.order)


def _covers(earlier: str, later: str) -> bool:
    """True when the segment *earlier* matches every text the segment *later* matches."""
    if earlier == later or (earlier, later) == ("{float}", "{int}"):
        return True
    if _UNREAD in earlier + later:
        return False
    if earlier == "{str}":
        return later != ""
    pieces = re.split(r"\{([^{}]+)\}", earlier)
    pattern = "".join(_CONVERTERS.get(piece, "(?!)") if index % 2 else re.escape(piece) for index, piece in enumerate(pieces))
    return "{" not in later and re.fullmatch(pattern, later) is not None


def _shadows(earlier: _Route, later: _Route) -> bool:
    """True when *earlier* answers every request to the path *later* was registered for."""
    if earlier.router != later.router or earlier.scopes[0] not in later.scopes or not earlier.methods & later.methods:
        return False
    wide, narrow = earlier.segments, later.segments
    if ":path}" in earlier.path + later.path or len(wide) != len(narrow) or wide == narrow:
        return False
    return all(map(_covers, wide, narrow))


def _shown(path: str) -> str:
    """*path* for a message, a part nobody can read here as ``<its source>``."""
    return re.sub(f"{_UNREAD}(.*?){_UNREAD}", r"<\1>", path)


def _shadowed_routes(parsed: ParsedFile, names: frozenset[str]) -> list[Finding]:
    lines, routes = parsed.lines, _routes(parsed.tree, names)
    out: list[Finding] = []
    for index, later in enumerate(routes):
        shadow = next((earlier for earlier in routes[:index] if _shadows(earlier, later)), None)
        if shadow is None:
            continue
        reason = marker_reason(lines, MARKER, later.line)
        if reason:
            continue
        methods = ", ".join(sorted(method.upper() for method in shadow.methods & later.methods))
        message = f"`{methods} {_shown(later.path)}` is registered after `{_shown(shadow.path)}`, which answers it first; move the literal above the parameter route"
        out.append(Finding(parsed.rel, later.line, RULE, message + marker_hint(MARKER, reason)))
    return out


def find_route_literal_after_catchall(
    root: Union[str, Path],
    *,
    router_names: Sequence[str],
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every route under *root* that a same-shape parameter route registered earlier shadows, sorted by path and line."""
    names = frozenset(router_names)
    if not names:
        raise ValueError("route_literal_after_catchall: pass the router variable names, e.g. router_names=('router',)")
    found, scan = collect_findings(
        root, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git, file_findings=lambda parsed: _shadowed_routes(parsed, names)
    )
    check_scan(scan, min_files=min_files, allow_unparsed=allow_unparsed)
    return found


def assert_route_literal_after_catchall(
    root: Union[str, Path],
    *,
    router_names: Sequence[str],
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any route shadowed by an earlier same-shape parameter route."""
    found = find_route_literal_after_catchall(
        root,
        router_names=router_names,
        skip_dir_names=skip_dir_names,
        include_tests=include_tests,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )
    if found:
        raise AssertionError(f"{len(found)} {RULE} finding(s):\n  " + "\n  ".join(f.render() for f in found))
