"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import NamedTuple, Optional

from .._core.node_index import nodes_of
from ._base import _rel, walk_tree, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, child_nodes
from .._core.aliases import ImportAliases
from .._core.node_index import tree_memo
from .._core.shared_helpers import ASSIGNMENTS, assigned, constant_of

__all__ = ["scan_missing_network_timeout"]

# --- network call with no timeout= ----------------------------------------
#
# Class of bug found repeatedly in the 2026-07-21 web/cloud audit (the single most
# High-finding-dense domain in the whole audit): web.py's urllib.request.urlopen() calls in
# get_external_ip()/get_ipinfo() had no timeout, and download_in_parallel()'s grequests.get()
# call had none either -- a single unresponsive URL could hang the whole batch/process
# indefinitely on a real network failure (not a hypothetical -- both were flagged High).


# Functions of requests, grequests and httpx, and methods of their clients, that accept timeout= as a kwarg.
_NETWORK_CALL_ATTRS = frozenset({"get", "post", "put", "delete", "patch", "head", "options", "request"})
_NETWORK_MODULE_ROOTS = frozenset({"requests", "grequests", "httpx"})
# Constructors whose instances carry a timeout that every method call inherits.
_SESSION_CONSTRUCTORS = frozenset({"requests.Session", "requests.session", "requests.sessions.Session", "httpx.Client", "httpx.AsyncClient"})
# Callables of the standard library that open a connection and wait as long as the socket default, which is no limit, with the place of ``timeout`` among
# their positional arguments. Newer Python versions take it by keyword only in some of them; a call written for those never reaches the place named here.
_STDLIB_OPENERS = {
    "socket.create_connection": 1,
    "urllib.request.urlopen": 2,
    "http.client.HTTPConnection": 2,
    "http.client.HTTPSConnection": 4,
    "ftplib.FTP": 4,
    "ftplib.FTP_TLS": 7,
    "smtplib.SMTP": 3,
    "smtplib.SMTP_SSL": 5,
    "smtplib.LMTP": 4,
    "poplib.POP3": 2,
    "poplib.POP3_SSL": 4,
    "imaplib.IMAP4": 2,
    "imaplib.IMAP4_SSL": 5,
    "telnetlib.Telnet": 2,
}


class _Client(NamedTuple):
    """What an expression builds: a session of requests or httpx (or something else that was given a timeout), and whether its calls wait for a limited time."""

    is_session: bool
    limited: bool


#: The bindings of each function, the function each call sits in, the bindings of the module, and the attributes bound anywhere in the file.
_ScopeTables = tuple[dict[int, dict[str, _Client]], dict[int, ast.AST], dict[str, _Client], dict[str, _Client]]


def _timeout_of(call: ast.Call, tree: ast.AST, position: Optional[int] = None) -> Optional[bool]:
    """``True`` for a timeout that limits the wait, ``False`` for ``timeout=None``, ``None`` when *call* passes no timeout, by keyword or at *position*."""
    value = next((kw.value for kw in call.keywords if kw.arg == "timeout"), None)
    if value is None and position is not None and len(call.args) > position:
        value = call.args[position]
    if value is None:
        return None
    constant = constant_of(value, tree)
    return constant is None or constant.value is not None


def _is_limited(given: Optional[bool], name: str) -> bool:
    """Whether a call of requests or httpx that was *given* this timeout stops waiting. Without one, httpx stops after 5 seconds and requests never does."""
    return name.split(".")[0] == "httpx" if given is None else given


def _has_unknown_kwargs(call: ast.Call) -> bool:
    """``**kwargs`` may carry a timeout; the scanner cannot tell, so it does not judge the call."""
    return any(kw.arg is None for kw in call.keywords)


def _receiver_key(expr: ast.expr) -> Optional[str]:
    """``name`` or dotted ``self.session`` for a receiver expression, else ``None``."""
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        inner = _receiver_key(expr.value)
        return f"{inner}.{expr.attr}" if inner is not None else None
    return None


def _client(value: Optional[ast.expr], tree: ast.AST, aliases: ImportAliases) -> Optional[_Client]:
    """The client that the call *value* builds, else ``None``. A helper that was given a timeout builds a configured client: a same-file heuristic."""
    if not isinstance(value, ast.Call):
        return None
    name, given = aliases.qualified_name(value.func), _timeout_of(value, tree)
    if name in _SESSION_CONSTRUCTORS:
        return _Client(True, _is_limited(given, name))
    return _Client(False, True) if given else None


def _bindings_in(nodes: list[ast.AST], tree: ast.AST, aliases: ImportAliases) -> dict[str, _Client]:
    """``{receiver key -> the client bound to it}`` for every assignment or ``with ... as`` among ``nodes``."""
    out: dict[str, _Client] = {}
    for node in nodes:
        pairs = assigned(node) if isinstance(node, ASSIGNMENTS) else []
        if isinstance(node, ast.withitem) and node.optional_vars is not None:
            pairs = [(node.optional_vars, node.context_expr)]
        for target, value in pairs:
            key = _receiver_key(target)
            client = _client(value, tree, aliases)
            if key is not None and client is not None:
                out[key] = client
    return out


def _scope_tables(tree: ast.Module, aliases: ImportAliases) -> _ScopeTables:
    """Per-function binding tables, the scope each call sits in, the module table, and the file-wide
    attribute table (``self.session`` is bound in ``__init__`` and used in another method)."""
    walked = list(walk_tree(tree))
    functions = [n for n in walked if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    per_function: dict[int, dict[str, _Client]] = {}
    call_scope: dict[int, ast.AST] = {}
    for func in functions:  # BFS order: an inner function comes after its outer one, so it wins below
        inner = list(walk_tree(func))
        per_function[id(func)] = _bindings_in(inner, tree, aliases)
        for node in inner:
            if isinstance(node, ast.Call):
                call_scope[id(node)] = func
    module_table = {k: v for k, v in _bindings_in(_top_level(tree), tree, aliases).items() if "." not in k}
    attr_table = {k: v for k, v in _bindings_in(walked, tree, aliases).items() if "." in k}
    return per_function, call_scope, module_table, attr_table


_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _top_level(tree: ast.Module) -> list[ast.AST]:
    """Nodes of the module outside any def, class or lambda body (a manual walk, so bodies can be pruned)."""
    out: list[ast.AST] = []
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        out.append(node)
        if not isinstance(node, _SCOPE_NODES):
            stack.extend(child_nodes(node))
    return out


def _bound_client(recv: ast.expr, call: ast.Call, scope_tables: _ScopeTables) -> Optional[_Client]:
    """The client that the receiver of *call* is bound to: in the same function, else in the module, or as an attribute anywhere in the file."""
    per_function, call_scope, module_table, attr_table = scope_tables
    key = _receiver_key(recv)
    if key is None:
        return None
    if "." in key:
        return attr_table.get(key)
    scope = call_scope.get(id(call))
    table = per_function.get(id(scope), {}) if scope is not None else {}
    return table[key] if key in table else module_table.get(key)


def _sets_socket_default(tree: ast.Module, aliases: ImportAliases) -> bool:
    """Whether the module calls ``socket.setdefaulttimeout`` with a limit, which every callable of ``_STDLIB_OPENERS`` then uses."""

    def look() -> bool:
        calls = [n for n in nodes_of(tree, ast.Call) if aliases.qualified_name(n.func) == "socket.setdefaulttimeout" and n.args]
        return any(constant is None or constant.value is not None for constant in (constant_of(call.args[0], tree) for call in calls))

    return tree_memo(tree, "network_timeout.socket_default", look)


def _opens_without_limit(call: ast.Call, name: str, tree: ast.Module, aliases: ImportAliases) -> bool:
    """Whether the standard library callable *name* opens a connection here that nothing limits. Without a host ``FTP()`` and ``SMTP()`` open nothing yet."""
    names_a_host = bool(call.args) or any(kw.arg in ("host", "address", "url") for kw in call.keywords)
    if not names_a_host or any(isinstance(arg, ast.Starred) for arg in call.args):
        return False
    return not _timeout_of(call, tree, _STDLIB_OPENERS[name]) and not _sets_socket_default(tree, aliases)


def _network_verdict(node: ast.Call, tree: ast.Module, aliases: ImportAliases, scope_tables: _ScopeTables) -> Optional[str]:
    """A label naming the call when it is a network call with no timeout, else ``None``."""
    if _has_unknown_kwargs(node):
        return None
    func, given = node.func, _timeout_of(node, tree)
    name = aliases.qualified_name(func) or ""
    if name in _STDLIB_OPENERS:
        return name if _opens_without_limit(node, name, tree, aliases) else None
    if name.split(".")[0] in _NETWORK_MODULE_ROOTS and name.rsplit(".", 1)[-1] in _NETWORK_CALL_ATTRS:
        return None if _is_limited(given, name) else name
    if not isinstance(func, ast.Attribute) or func.attr not in _NETWORK_CALL_ATTRS:
        return None
    client = _client(func.value, tree, aliases) or _bound_client(func.value, node, scope_tables)
    if client is None or (client.limited if given is None else given or not client.is_session):
        return None
    receiver = f"{aliases.qualified_name(func.value.func)}(...)" if isinstance(func.value, ast.Call) else _receiver_key(func.value)
    return f"{receiver}.{func.attr}"


_ROOTS = frozenset(name.partition(".")[0] for name in (*_SESSION_CONSTRUCTORS, *_STDLIB_OPENERS, *_NETWORK_MODULE_ROOTS))


def _names_a_network_module(tree: ast.Module) -> bool:
    """Whether the file imports, or uses as a bare name, one of the modules that a call has to come from to be reported."""
    for node in nodes_of(tree, ast.Import, ast.ImportFrom):
        dotted = [alias.name for alias in node.names] + ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
        if any(not _ROOTS.isdisjoint(name.split(".")) for name in dotted):
            return True
    return not _ROOTS.isdisjoint([node.id for node in nodes_of(tree, ast.Name)])


def scan_missing_network_timeout(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find network calls that can hang forever on a real network failure instead of raising after a bounded wait.

    - ``requests.get/post/...``, ``grequests.get/post/...`` and the methods of a ``requests.Session``: no ``timeout=``, or ``timeout=None``.
    - ``httpx.get/post/...`` and the methods of an ``httpx.Client`` or ``AsyncClient``: ``timeout=None`` only, in the call or in the client's constructor.
      Without a ``timeout=`` httpx stops after 5 seconds.
    - The callables of the standard library that open a connection (``socket.create_connection``, ``urllib.request.urlopen`` and the classes of
      ``http.client``, ``ftplib``, ``smtplib``, ``poplib``, ``imaplib`` and ``telnetlib``): no timeout by keyword or by position, or ``None``. A module that
      calls ``socket.setdefaulttimeout`` with a limit has one for all of them.

    Callees are resolved through the module's import aliases (``import requests as rq``,
    ``from requests import Session``). A session receiver is judged by its own binding in the same
    function (or at module level, or a ``self.x`` attribute anywhere in the file); a binding built
    with a real ``timeout=`` exempts its calls, and it is per function, not file-wide.

    Severity: P2 (a real, if narrow, hang risk -- not a crash, so lower than a correctness bug).
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        if not _names_a_network_module(tree):
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        scope_tables = _scope_tables(tree, aliases)
        for node in nodes_of(tree, ast.Call):
            label = _network_verdict(node, tree, aliases, scope_tables)
            if label is None:
                continue
            findings.append(
                Finding(
                    check="missing_network_timeout",
                    severity="P2",
                    file=rel,
                    line=node.lineno,
                    snippet=_line_text(src_lines, node.lineno),
                    detail=(
                        f"`{label}(...)` has no `timeout=` other than None -- can hang "
                        "indefinitely on an unresponsive server/black-holed connection instead of "
                        "raising after a bounded wait."
                    ),
                )
            )

    each_py_file(root, exclude_dirs, visit)
    return findings
