"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from pathlib import Path

from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, _subscript_index

__all__ = ["scan_dead_endpoint_parameters"]

# --- an HTTP endpoint parameter the handler never reads ------------------------------------------

# Decorator attributes that register a FastAPI / Starlette-style route: `@router.get(...)`, `@app.post(...)`.
_ROUTE_METHODS = frozenset({"get", "post", "put", "delete", "patch", "head", "options", "trace", "api_route", "websocket"})
# Parameter sources that bind a value from the request. `Depends` / `Security` are deliberately absent: a
# dependency is often wanted only for its side effect (an auth check, a session), so an unused one is not dead.
_REQUEST_SOURCES = frozenset({"Query", "Path", "Header", "Cookie", "Body", "Form", "File"})


def _is_route(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True if a decorator of *fn* is a call like ``router.get(...)`` / ``app.post(...)``."""
    for deco in fn.decorator_list:
        if isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute) and deco.func.attr in _ROUTE_METHODS:
            return True
    return False


def _source_of(node: ast.expr | None, aliases: ImportAliases) -> str:
    """The request source that a call like ``Query(...)`` names, else ``""``; ``Path`` of pathlib is none."""
    if not isinstance(node, ast.Call) or aliases.qualified_name(node) == "pathlib.Path":
        return ""
    written = (node.func.id,) if isinstance(node.func, ast.Name) else ()  # ``QueryParam as Query``
    return next((name for name in (*aliases.called_names(node), *written) if name in _REQUEST_SOURCES), "")


def _annotated_source(annotation: ast.expr | None, aliases: ImportAliases) -> str:
    """The request source named in ``Annotated[T, Query(...)]`` metadata, else ``""``."""
    if not isinstance(annotation, ast.Subscript) or not aliases.is_called(annotation.value, "Annotated"):
        return ""
    index = _subscript_index(annotation)  # 3.8 wraps the tuple in ast.Index; reading .slice directly never saw it
    sources = [_source_of(item, aliases) for item in index.elts[1:]] if isinstance(index, ast.Tuple) else []
    return next(filter(None, sources), "")


def _request_bound_params(fn: ast.FunctionDef | ast.AsyncFunctionDef, aliases: ImportAliases) -> list[tuple[ast.arg, str]]:
    """``(parameter, source)`` for each parameter bound from the request by a default or an ``Annotated`` marker."""
    args = fn.args
    positional = args.posonlyargs + args.args
    defaults: list[ast.expr | None] = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    pairs = list(zip(positional, defaults)) + list(zip(args.kwonlyargs, args.kw_defaults))
    out = []
    for arg, default in pairs:
        if arg.arg.startswith("_"):
            continue
        source = _source_of(default, aliases) or _annotated_source(arg.annotation, aliases)
        if source:
            out.append((arg, source))
    return out


def _loaded_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Every name read in *fn*'s body, nested functions included. The docstring is a string, not a name."""
    return {n.id for stmt in fn.body for n in nodes_of(stmt, ast.Name) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}


def scan_dead_endpoint_parameters(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find an HTTP endpoint parameter bound from the request that the handler never reads.

    A route handler declares ``strategy: str = Query(default="random", description="...")``: the parameter
    appears in the OpenAPI schema, clients send it, and nothing in the handler uses it. The endpoint's
    documented behaviour and its real behaviour have diverged, silently -- ``dead_cli_flag`` for the HTTP
    surface. Real case (glossum 2026-09-01 audit, 05-F3 / 11-F4): ``strategy: Literal["random", "easy", "hard"]``
    on ``/batch/learning`` was accepted and documented, and the only other place its name appeared was the
    handler's docstring.

    The population is a parameter of a route-decorated function (``@router.get``, ``@app.post``,
    ``api_route``, ``websocket``...) whose value comes from the request: a ``Query`` / ``Path`` / ``Header`` /
    ``Cookie`` / ``Body`` / ``Form`` / ``File`` default, or the same marker in ``Annotated[...]``. It is
    reported when no ``Name`` load of it occurs anywhere in the body; walking names rather than text is what
    keeps a docstring mention from counting.

    Not in the population: ``Depends`` / ``Security`` parameters (a dependency may be wanted only for its side
    effect), names starting with ``_`` (the conventional "deliberately unused"), and ``request: Request`` /
    ``response: Response``, which are annotation-typed rather than request-bound. Known blind spot: a value
    read only through ``locals()`` or a decorator is reported as dead.

    Severity: P2 -- a documented request parameter that silently does nothing is a behaviour-vs-contract gap,
    not a crash.
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        # Read once per file rather than lazily: _read_src_lines returns an empty list on a read failure, not
        # None, so a "have I read it yet" guard could not tell the two apart.
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        for fn in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
            if not _is_route(fn):
                continue
            params = _request_bound_params(fn, aliases)
            if not params:
                continue
            loaded = _loaded_names(fn)
            for arg, source in params:
                if arg.arg in loaded:
                    continue
                findings.append(
                    Finding(
                        check="dead_endpoint_parameter",
                        severity="P2",
                        file=rel,
                        line=arg.lineno,
                        snippet=_line_text(src_lines, arg.lineno),
                        detail=(
                            f"`{fn.name}` takes `{arg.arg}` from the request ({source}) but never reads it: clients see it "
                            f"in the API schema and send it, and it changes nothing. Use it, or remove it from the endpoint."
                        ),
                    )
                )

    each_py_file(root, exclude_dirs, visit)
    return findings
