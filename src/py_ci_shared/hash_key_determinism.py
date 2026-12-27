"""JSON serialised for a hash, a cache key or a dedup comparison without sorting its keys.

``json.dumps(d)`` follows the dict's insertion order, so two equal dicts built in a different order (a config merged in
another sequence, a payload rebuilt by another code path, another process) serialise differently and hash differently:
the cache silently misses, or a dedup keeps both copies. ``sort_keys=True`` (``orjson.OPT_SORT_KEYS``) makes the text a
function of the value.

A ``json.dumps``/``orjson.dumps``/``simplejson.dumps`` call without key sorting is reported when its result reaches a
hash in the same function:

* directly or through ``.encode()`` as an argument of a ``hashlib`` constructor, ``.update(...)``, ``hash(...)``,
  ``zlib.crc32``/``adler32``, ``xxhash``/``mmh3``/``blake3``, or any callee whose name says hash/digest/fingerprint/
  checksum; or
* through a local name that later reaches one of those; or
* as a subscript or ``.get``/``setdefault``/``pop``/``add`` key of a mapping or set, or assigned to a name ending in
  ``key``/``fingerprint``/``digest``/``hash``. (``x in container`` is not judged: ``json.dumps(s) in script`` is a
  substring test as often as a set lookup.)

Not reported: a dict display with string-constant keys and ``dataclasses.asdict(obj)`` (their key order is fixed by the source);
payloads whose order is the value (a list/tuple display, a comprehension, ``sorted(...)``, a string or
number), as long as no dict literal is inside; a call whose line carries ``# unsorted-ok: <reason>``; and an exact-bytes payload:
the dump is the text sent on the wire (it reaches a send, write or request call, directly or through a local name, or is passed
as a ``data``/``content``/``body`` keyword). That text must stay byte-identical to what the peer received, so its digest names the
exact artifact archived; sorting its keys would change the bytes sent. A dump that is hashed for a key and never sent is the
content-normalising case and is still reported.
"""

from __future__ import annotations

import ast
from ._core.node_index import nodes_of
from ._core.unparse import unparse_stable
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional, Union

from ._core import DEFAULT_EXCLUDE, Finding, ImportAliases, ParsedFile, ScanResult, child_nodes
from ._core.node_index import walk as _fast_walk
from ._core.markers import has_marker, own_lines
from ._core.shared_helpers import argument, assigned_names
from ._core.source import spelled_out
from ._gate_run import enforce_findings
from ._core.vocabulary import TEST_DIR_NAMES
from ._core.perfile import FileCheck, checked_per_file, run_check

__all__ = ["REFRESH_FLAG", "assert_hash_keys_are_deterministic", "find_unsorted_hash_keys"]

REFRESH_FLAG = "--refresh-hash-key-determinism-baseline"
GATE = "hash-key-determinism"
RULE = "unsorted-json-key"
_DUMPS = frozenset({"json.dumps", "orjson.dumps", "simplejson.dumps", "ujson.dumps", "rapidjson.dumps"})
_HASH_PREFIXES = ("hashlib.", "xxhash.", "mmh3.", "blake3.", "zlib.crc32", "zlib.adler32", "binascii.crc32")
_HASHY_NAME = re.compile(r"hash|digest|fingerprint|checksum|crc32|sha\d|md5|blake", re.IGNORECASE)
_KEY_NAME = re.compile(r"(^|_)(key|cache_key|dedup_key|fingerprint|digest|hash)$", re.IGNORECASE)
_WIRE_SINK_NAMES = frozenset(
    {"send", "sendall", "send_bytes", "post", "put", "patch", "request", "urlopen", "write", "write_bytes", "write_text", "publish", "produce"}
)
_WIRE_KEYWORDS = frozenset({"data", "content", "body"})
_MAP_KEY_METHODS = frozenset({"get", "setdefault", "pop", "add", "__contains__"})
_MARKER = "unsorted-ok"
_DEFAULT_EXCLUDE = TEST_DIR_NAMES | {"testing"}
_NESTED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_FunctionNode = Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.Module]


def _sorts_keys(call: ast.Call, name: str) -> bool:
    for kw in call.keywords:
        if kw.arg == "sort_keys":
            return not (isinstance(kw.value, ast.Constant) and not kw.value.value)
        if kw.arg == "option" and name.startswith("orjson"):
            return "OPT_SORT_KEYS" in unparse_stable(kw.value)
        if kw.arg is None:
            return True  # **kwargs may carry sort_keys: not provable either way, so not reported
    if name.startswith("orjson") and len(call.args) > 2:
        return "OPT_SORT_KEYS" in unparse_stable(call.args[2])
    return False


def _fixed_key_order(payload: ast.expr) -> bool:
    """A dict display whose keys are all string constants (nested displays likewise), or ``dataclasses.asdict(obj)``: the order is fixed by
    the source text or the field declaration order, so the text is the same in every process."""
    if isinstance(payload, ast.Call):
        func = payload.func
        return (isinstance(func, ast.Attribute) and func.attr == "asdict" and isinstance(func.value, ast.Name) and func.value.id == "dataclasses") or (
            isinstance(func, ast.Name) and func.id == "asdict"
        )
    if not isinstance(payload, ast.Dict):
        return False
    if not all(isinstance(k, ast.Constant) and isinstance(k.value, str) for k in payload.keys):
        return False  # a ``None`` key is a ``**`` unpacking
    nested = [v for v in payload.values if isinstance(v, (ast.Dict, ast.DictComp))]
    return all(isinstance(v, ast.Dict) and _fixed_key_order(v) for v in nested)


def _order_is_the_value(payload: ast.expr) -> bool:
    if _fixed_key_order(payload):
        return True
    if any(isinstance(n, (ast.Dict, ast.DictComp)) for n in _fast_walk(payload)):
        return False
    if isinstance(payload, (ast.List, ast.Tuple, ast.ListComp, ast.GeneratorExp, ast.Constant, ast.JoinedStr)):
        return True
    return isinstance(payload, ast.Call) and isinstance(payload.func, ast.Name) and payload.func.id in ("sorted", "list", "tuple", "str", "repr")


def _is_hash_sink(call: ast.Call, aliases: ImportAliases) -> bool:
    name = aliases.qualified_name(call.func) or ""
    if name.startswith(_HASH_PREFIXES) or name == "hash":
        return True
    if isinstance(call.func, ast.Attribute) and call.func.attr == "update":
        return True
    leaf = name.rsplit(".", 1)[-1]
    return bool(_HASHY_NAME.search(leaf))


def _arg_nodes(call: ast.Call) -> Iterable[ast.AST]:
    for a in [*call.args, *(k.value for k in call.keywords)]:
        yield from _fast_walk(a)


class _Scope:
    """One function (or the module body): its own nodes, not nested functions."""

    def __init__(self, fn: _FunctionNode) -> None:
        self.nodes: list[ast.AST] = []
        stack: list[ast.AST] = [s for s in fn.body if not isinstance(s, _NESTED)]
        while stack:
            node = stack.pop()
            self.nodes.append(node)
            stack.extend(c for c in child_nodes(node) if not isinstance(c, _NESTED))
        self.parents: dict[int, ast.AST] = {}
        for node in self.nodes:
            for child in child_nodes(node):
                self.parents[id(child)] = node


def _sink_reason(dumps: ast.Call, scope: _Scope, aliases: ImportAliases, tainted_names: dict[str, str]) -> Optional[str]:
    node: ast.AST = dumps
    below = node
    while id(node) in scope.parents:
        parent = scope.parents[id(node)]
        if isinstance(parent, ast.Call) and node is not parent.func and _is_hash_sink(parent, aliases):
            return f"hashed by {unparse_stable(parent.func)}(...)"
        if isinstance(parent, ast.Subscript) and node is parent.slice:
            return f"used as the key of {unparse_stable(parent.value)}[...]"
        if (
            isinstance(parent, ast.Call)
            and isinstance(parent.func, ast.Attribute)
            and parent.func.attr in _MAP_KEY_METHODS
            and parent.args
            and node is parent.args[0]
        ):
            return f"used as the key of {unparse_stable(parent.func)}(...)"
        for name in _names_of(parent, node, below):
            if _KEY_NAME.search(name):
                return f"assigned to key variable `{name}`"
            if name in tainted_names:
                return tainted_names[name]
        if isinstance(parent, (ast.stmt,)):
            return None
        below, node = node, parent
    return None


def _is_wire_call(call: ast.Call) -> bool:
    leaf = call.func.attr if isinstance(call.func, ast.Attribute) else (call.func.id if isinstance(call.func, ast.Name) else "")
    if leaf in _WIRE_SINK_NAMES:
        return True
    # ``sha256(data=...)`` hashes: a hash takes its input under the same name as a request takes its body
    return not _HASHY_NAME.search(leaf) and any(kw.arg in _WIRE_KEYWORDS for kw in call.keywords)


def _wire_names(scope: _Scope) -> frozenset[str]:
    """Local names whose value is an argument of a call that sends or writes it."""
    names: set[str] = set()
    for n in scope.nodes:
        if isinstance(n, ast.Call) and _is_wire_call(n):
            names.update(a.id for a in _arg_nodes(n) if isinstance(a, ast.Name))
    return frozenset(names)


def _names_of(statement: ast.AST, node: ast.AST, below: ast.AST) -> "list[str]":
    """The names that *statement* binds to what the climb came from: of ``key, payload = str(k), json.dumps(v)`` only ``payload`` gets the dump."""
    pairs = list(assigned_names(statement))
    own = [name for name, value in pairs if value is node or value is below]
    return own or ([] if any(isinstance(value, ast.AST) and isinstance(node, (ast.Tuple, ast.List)) for _, value in pairs) else [name for name, _ in pairs])


def _is_exact_bytes(dumps: ast.Call, scope: _Scope, wire: frozenset[str]) -> bool:
    node: ast.AST = dumps
    below = node
    while id(node) in scope.parents:
        parent = scope.parents[id(node)]
        if isinstance(parent, ast.Call) and node is not parent.func and _is_wire_call(parent):
            return True
        if any(name in wire for name in _names_of(parent, node, below)):
            return True
        if isinstance(parent, ast.stmt):
            return False
        below, node = node, parent
    return False


def _tainted_names(scope: _Scope, aliases: ImportAliases) -> dict[str, str]:
    """Local names that reach a hash sink (``h.update(text.encode())``) -> why."""
    out: dict[str, str] = {}
    for n in scope.nodes:
        if isinstance(n, ast.Call) and _is_hash_sink(n, aliases):
            for sub in _arg_nodes(n):
                if isinstance(sub, ast.Name):
                    out.setdefault(sub.id, f"reaches {unparse_stable(n.func)}(...) through `{sub.id}`")
    return out


def _scope_findings(f: ParsedFile, fn: _FunctionNode, aliases: ImportAliases, lines: list[str]) -> list[Finding]:
    scope = _Scope(fn)
    tainted = _tainted_names(scope, aliases)
    wire = _wire_names(scope)
    where = getattr(fn, "name", "<module>")
    out: list[Finding] = []
    for n in scope.nodes:
        name = (aliases.qualified_name(n.func) or "") if isinstance(n, ast.Call) else ""
        if not isinstance(n, ast.Call) or name not in _DUMPS or _sorts_keys(n, name):
            continue
        payload = argument(n, 0, "obj")
        if payload is None or _order_is_the_value(payload):
            continue
        if has_marker(lines, _MARKER, *own_lines(n)):
            continue
        reason = _sink_reason(n, scope, aliases, tainted)
        if reason is not None and not _is_exact_bytes(n, scope, wire):
            out.append(Finding(f.rel, n.lineno, RULE, f"{where}: `{name}({unparse_stable(payload)[:60]})` without key sorting is {reason}"))
    return out


def _find_check(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    use_git: Optional[bool] = None,
) -> FileCheck:
    findings: list[Finding] = []

    def visit(f: ParsedFile) -> None:
        if "dumps" not in spelled_out(f.source):
            return  # a finding starts at a json/orjson/simplejson/ujson/rapidjson dumps call, which spells dumps under any import alias
        aliases = ImportAliases.from_tree(f.tree)
        lines = f.lines
        scopes: list[_FunctionNode] = [f.tree, *(n for n in nodes_of(f.tree, ast.FunctionDef, ast.AsyncFunctionDef))]
        for fn in scopes:
            findings.extend(_scope_findings(f, fn, aliases, lines))

    def finish(scan: ScanResult) -> "tuple[list[Finding], ScanResult]":
        findings.sort(key=lambda x: (x.path, x.line))
        return findings, scan

    return FileCheck(root, visit, finish, keep_files=True, exclude=DEFAULT_EXCLUDE | frozenset(exclude_parts), use_git=use_git)


def find_unsorted_hash_keys(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    use_git: Optional[bool] = None,
) -> tuple[list[Finding], ScanResult]:
    """``(findings, scan)`` over the Python files under *root*; tests are excluded by default, since a test that
    builds an unsorted key usually does so to prove the sorted one differs."""
    return run_check(_find_check(root, exclude_parts=exclude_parts, use_git=use_git))


def _assert_check(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(result: Any) -> "None":
        findings, scan = result
        if allow_unparsed:
            scan.unparsed = []
        enforce_findings(
            findings,
            scan,
            gate=GATE,
            flag=REFRESH_FLAG,
            min_files=min_files,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
            guidance="pass sort_keys=True (orjson: option=orjson.OPT_SORT_KEYS) so equal values hash equally; accept one with `# unsorted-ok: <reason>`",
        )

    return _find_check(root, exclude_parts=exclude_parts, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_hash_keys_are_deterministic(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on an unsorted JSON hash/cache key not accepted by *baseline_path*. Missing baseline fails; refresh with
    ``REFRESH_FLAG`` or ``PY_CI_SHARED_REFRESH=hash-key-determinism``."""
    run_check(
        _assert_check(
            root,
            baseline_path=baseline_path,
            exclude_parts=exclude_parts,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            refresh=refresh,
            request=request,
            use_git=use_git,
        )
    )
