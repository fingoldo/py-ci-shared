"""Every call that opens a network database connection sets TCP keepalives.

A tunnel or NAT that silently drops an idle TCP connection leaves the client waiting for the OS keepalive timer, two
hours on Windows. A live integration test hung 7,210 s although its ``statement_timeout`` was 150 s: the server
could not answer on a connection that no longer existed, and libpq never noticed. Passing ``keepalives=1``,
``keepalives_idle``, ``keepalives_interval`` and ``keepalives_count`` makes a dead link fail in about 90 s.

Reported, for each call in *openers* (``psycopg2.connect``, ``psycopg2.pool.{Threaded,Simple,Persistent}ConnectionPool``,
``psycopg.connect``, ``psycopg.AsyncConnection.connect``, ``psycopg_pool.*ConnectionPool``), resolved through ``import ... as``,
``from psycopg2 import connect, pool`` and a simple ``connect = psycopg2.connect`` re-binding: a call that does not supply
every name in *required*. A call is accepted when it

* passes each required name as a literal keyword;
* unpacks ``**NAME`` where NAME is in *shared_dict_names* and its module-level literal definition (found in the scan, or
  :data:`KEEPALIVES` of this module imported from here, or an entry of *trusted_mappings*) holds every required key
  with a non-zero ``keepalives``;
* passes a DSN string literal (``"host=h keepalives=1 ..."``, a URL query, a module-level string constant, an f-string
  or concatenation whose literal parts hold them) that names every required key.

``psycopg_pool`` classes take the connection keywords in ``kwargs=``, so for them the mapping is read from there
(*kwargs_carriers*). A ``**mapping`` of unknown origin, a shared name with no definition in the scan, or a definition
that lacks a key is a finding: the gate cannot see that the keepalives are present. asyncpg has no keepalive keywords
and is not an opener by default.

Accepted deliberately with *exempt* (``{"path.py": reason}`` or ``{"path.py::function": reason}``; an unmatched entry
or an empty reason is itself reported) or ``# liveness-ok: <reason>`` on the call's line or the line above.

Usage::

    from py_ci_shared.connection_liveness_kwargs import KEEPALIVES, assert_every_connection_has_liveness_kwargs

    def test_every_connection_has_keepalives():
        assert_every_connection_has_liveness_kwargs(REPO / "mypackage", min_files=50)

A package defines its own ``KEEPALIVES = {...}`` literal (or imports the one here) and spreads it:
``psycopg2.connect(dsn, **KEEPALIVES)``. Scan a root that contains the module defining the mapping, or list it in
*trusted_mappings*.
"""

from __future__ import annotations

import ast
from ._core.node_index import nodes_of
from ._core.ast_try import TRY_NODES
from ._core.unparse import unparse_stable
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple, Optional, Union

from ._core import Baseline, Finding, ImportAliases, ParsedFile, ScanResult
from ._core.perfile import run_check
from ._core.gate_contract import check_scan
from ._core.markers import marker_hint, marker_reason, own_lines
from ._core.shared_helpers import assigned_names, name_bindings
from ._gate_report import enclosing_functions, skip_set, tree_check

__all__ = [
    "DEFAULT_KWARGS_CARRIERS",
    "DEFAULT_OPENERS",
    "DEFAULT_REQUIRED",
    "DEFAULT_SHARED_DICT_NAMES",
    "KEEPALIVES",
    "MARKER",
    "RULE",
    "assert_every_connection_has_liveness_kwargs",
    "find_connections_without_liveness_kwargs",
]

RULE = "connection-liveness-kwargs"
MARKER = "liveness-ok"
#: Probe after 60 s idle, then every 10 s, give up after 3 misses: a dead link fails in about 90 s, a live one is untouched.
KEEPALIVES: dict[str, int] = {"keepalives": 1, "keepalives_idle": 60, "keepalives_interval": 10, "keepalives_count": 3}
DEFAULT_REQUIRED: tuple[str, ...] = tuple(KEEPALIVES)
DEFAULT_SHARED_DICT_NAMES: frozenset[str] = frozenset({"KEEPALIVES"})
DEFAULT_OPENERS: frozenset[str] = frozenset(
    {
        "psycopg2.connect",
        "psycopg2.pool.ThreadedConnectionPool",
        "psycopg2.pool.SimpleConnectionPool",
        "psycopg2.pool.PersistentConnectionPool",
        "psycopg.connect",
        "psycopg.Connection.connect",
        "psycopg.AsyncConnection.connect",
        "psycopg_pool.ConnectionPool",
        "psycopg_pool.AsyncConnectionPool",
        "psycopg_pool.NullConnectionPool",
        "psycopg_pool.NullAsyncConnectionPool",
    }
)
#: Openers that take the connection keywords as one ``kwargs=`` mapping rather than directly.
DEFAULT_KWARGS_CARRIERS: frozenset[str] = frozenset(
    {"psycopg_pool.ConnectionPool", "psycopg_pool.AsyncConnectionPool", "psycopg_pool.NullConnectionPool", "psycopg_pool.NullAsyncConnectionPool"}
)
_LIBRARY_MAPPING = "py_ci_shared.connection_liveness_kwargs.KEEPALIVES"
_DSN_KEYWORDS = frozenset({"dsn", "conninfo"})


class _Keys:
    """What one call supplies: the keys it provably holds, and why part of it could not be read."""

    def __init__(self) -> None:
        self.keys: set[str] = set()
        self.problems: list[str] = []


def _text_parts(node: ast.AST) -> Iterable[str]:
    """Every string literal reachable through ``+``, ``%``, f-strings and a ``.format`` receiver, in source order.

    An explicit stack, not recursion: a long ``+`` chain is as deep as it is long and must not reach the recursion limit.
    """
    pending: list[ast.AST] = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, ast.Constant) and isinstance(current.value, str):
            yield current.value
        elif isinstance(current, ast.JoinedStr):
            pending.extend(reversed(current.values))
        elif isinstance(current, ast.BinOp):
            pending.append(current.right)
            pending.append(current.left)
        elif isinstance(current, ast.Call) and isinstance(current.func, ast.Attribute):
            pending.append(current.func.value)


def _module_strings(tree: ast.Module) -> dict[str, str]:
    """``NAME = "literal text"`` at module level, so ``DSN = "host=h keepalives=1 ..."; connect(DSN)`` is read."""
    out: dict[str, str] = {}
    for name, value in (pair for stmt in tree.body for pair in assigned_names(stmt)):
        text = "".join(_text_parts(value))
        if text:
            out[name] = text
    return out


def _off(value: Optional[ast.AST]) -> bool:
    """``keepalives=0`` or ``False`` switches the probes off: present, but not a fix."""
    return isinstance(value, ast.Constant) and value.value is not True and value.value in (0, False, None)


def _literal_mapping(node: ast.AST) -> Optional[tuple[set[str], bool]]:
    """``(keys, keepalives_disabled)`` of a dict literal or ``dict(k=v)`` call, ignoring splats; None for anything else."""
    values: dict[str, ast.AST] = {}
    if isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values):
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                values[key.value] = value
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
        values = {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}
    else:
        return None
    return set(values), _off(values.get("keepalives"))


def _definitions_in(tree: ast.Module, names: frozenset[str]) -> "list[tuple[str, frozenset[str], bool]]":
    """``(name, keys, disabled)`` for every module-level definition of a shared mapping name."""
    out: "list[tuple[str, frozenset[str], bool]]" = []
    stack: list[ast.stmt] = list(tree.body)
    while stack:
        stmt = stack.pop()
        if isinstance(stmt, ast.If) or isinstance(stmt, TRY_NODES):
            stack.extend(stmt.body + stmt.orelse + (stmt.finalbody if isinstance(stmt, TRY_NODES) else []))
            continue
        for name, value in assigned_names(stmt):
            if name in names:
                literal = _literal_mapping(value)
                keys, off = literal if literal is not None else (set(), False)
                out.append((name, frozenset(keys), off))
    return out


class _Spread(NamedTuple):
    """A shared mapping that a call spreads. What it holds may stand in another file, so it is looked up when all files are read."""

    name: str
    qualified: str


_Parts = list[Union[frozenset[str], str, _Spread]]


class _Opener(NamedTuple):
    """One call that opens a connection."""

    line: int
    qualified: str
    where: str  # the function around it
    reason: Optional[str]  # of its marker
    supplied: "tuple[Union[frozenset[str], str, _Spread], ...]"  # keys it holds, problems and mappings, in the order they stand


class _FileFacts(NamedTuple):
    rel: str
    definitions: "list[tuple[str, frozenset[str], bool]]"
    openers: "list[_Opener]"


class _Definitions:
    """Every module-level definition of a shared mapping, and what a call supplies in the light of them."""

    def __init__(self, files: "Iterable[_FileFacts]", required: "tuple[str, ...]") -> None:
        self.required = required
        self.definitions: "dict[str, list[tuple[str, frozenset[str], bool]]]" = {}
        for file in files:
            for name, keys, off in file.definitions:
                self.definitions.setdefault(name, []).append((file.rel, keys, off))

    def supplied(self, opener: _Opener, rel: str) -> _Keys:
        out = _Keys()
        for part in opener.supplied:
            if isinstance(part, str):
                out.problems.append(part)
            elif isinstance(part, _Spread):
                self._spread(part, rel, out)
            else:
                out.keys.update(part)
        return out

    def _spread(self, part: _Spread, rel: str, out: _Keys) -> None:
        for where, keys, off in self._candidates(part.name, part.qualified, rel, out):
            missing = [k for k in self.required if k not in keys]
            if missing:
                out.problems.append(f"**{part.name} as defined in {where} lacks {', '.join(missing)}")
            elif off:
                out.problems.append(f"**{part.name} as defined in {where} sets keepalives to a falsy value")
            else:
                out.keys.update(keys)

    def _candidates(self, name: str, qualified: str, rel: str, out: _Keys) -> "list[tuple[str, frozenset[str], bool]]":
        """The definitions a use of *name* in file *rel* can mean: this file's own, else those of the module it is imported
        from, else (a star import, an attribute chain) every one of that name. Empty, with a problem recorded, when none."""
        every = self.definitions.get(name, [])
        local = [d for d in every if d[0] == rel]
        if local:
            return local
        module = qualified.rsplit(".", 1)[0].lstrip(".") if "." in qualified else ""
        if module:
            suffix = module.replace(".", "/")
            found = [d for d in every if d[0].endswith((f"{suffix}.py", f"{suffix}/__init__.py"))]
            if found:
                return found
            out.problems.append(
                f"**{name} is imported from {module}, which defines no module-level literal {name} in the scanned code; scan a root that"
                " contains it or list it in trusted_mappings"
            )
            return []
        if every:
            return every
        out.problems.append(f"**{name} has no module-level literal definition in the scanned code, so its keys cannot be checked")
        return []


@dataclass(frozen=True)
class _Gate:
    """The settings, and how a call is read by them."""

    openers: frozenset[str]
    carriers: frozenset[str]
    required: tuple[str, ...]
    shared: frozenset[str]
    trusted: "tuple[tuple[str, frozenset[str]], ...]"

    def _shared_keys(self, node: ast.AST, aliases: ImportAliases, out: _Parts) -> None:
        qualified = aliases.qualified_name(node) or ""
        name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
        trusted = dict(self.trusted)
        if qualified == _LIBRARY_MAPPING:
            out.append(frozenset(KEEPALIVES))
        elif qualified in trusted:
            out.append(trusted[qualified])
        elif name in self.shared:
            out.append(_Spread(name, qualified))
        else:
            out.append(f"**{unparse_stable(node)} is a mapping of unknown origin; spread a shared mapping ({', '.join(sorted(self.shared))})")

    def _mapping(self, node: ast.AST, aliases: ImportAliases, out: _Parts) -> None:
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if key is None:
                    self._shared_keys(value, aliases, out)
                elif isinstance(key, ast.Constant) and isinstance(key.value, str):
                    self._literal_key(key.value, value, out)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
            for kw in node.keywords:
                if kw.arg is None:
                    self._shared_keys(kw.value, aliases, out)
                else:
                    self._literal_key(kw.arg, kw.value, out)
        else:
            self._shared_keys(node, aliases, out)

    def _literal_key(self, key: str, value: ast.AST, out: _Parts) -> None:
        off = key == "keepalives" and _off(value)
        out.append("keepalives is passed as a falsy value, which switches the probes off" if off else frozenset({key}))

    def supplied(self, call: ast.Call, qualified: str, aliases: ImportAliases, strings: dict[str, str]) -> _Parts:
        out: _Parts = []
        carried = qualified in self.carriers
        for kw in call.keywords:
            if kw.arg == "kwargs" and carried:
                self._mapping(kw.value, aliases, out)
            elif kw.arg is None:
                if not carried:
                    self._shared_keys(kw.value, aliases, out)
            elif kw.arg in _DSN_KEYWORDS:
                self._dsn_keys(kw.value, strings, out)
            elif not carried:
                self._literal_key(kw.arg, kw.value, out)
        for arg in call.args:
            self._dsn_keys(arg, strings, out)
        return out

    def _dsn_keys(self, node: ast.AST, strings: dict[str, str], out: _Parts) -> None:
        text = "".join(_text_parts(node)) or (strings.get(node.id, "") if isinstance(node, ast.Name) else "")
        for key in self.required:
            match = re.search(rf"(?<![\w.]){re.escape(key)}\s*=\s*(\w*)", text)
            if match is None:
                continue
            if key == "keepalives" and match.group(1).lower() in ("0", "false", "off", "no"):
                out.append("the DSN sets keepalives=0, which switches the probes off")
            else:
                out.append(frozenset({key}))


def _rebound(tree: ast.Module, aliases: ImportAliases, openers: frozenset[str]) -> dict[str, str]:
    """``connect = psycopg2.connect`` (any scope): the bare name now opens a connection. Two passes reach a chain."""
    out: dict[str, str] = {}
    pairs = list(name_bindings(tree))
    for _ in range(2):
        for name, value in pairs:
            if not isinstance(value, (ast.Name, ast.Attribute)):
                continue
            qualified = out.get(value.id) if isinstance(value, ast.Name) and value.id in out else aliases.qualified_name(value)
            if qualified in openers:
                out[name] = qualified
    return out


def _facts_in(parsed: ParsedFile, gate: _Gate) -> _FileFacts:
    aliases = ImportAliases.from_tree(parsed.tree)
    rebound = _rebound(parsed.tree, aliases, gate.openers)
    strings = _module_strings(parsed.tree)
    functions = enclosing_functions(parsed.tree)
    openers: list[_Opener] = []
    for node in nodes_of(parsed.tree, ast.Call):
        qualified = rebound[node.func.id] if isinstance(node.func, ast.Name) and node.func.id in rebound else aliases.qualified_name(node.func)
        if qualified not in gate.openers:
            continue
        where, reason = functions.get(id(node), "<module>"), marker_reason(parsed.lines, MARKER, *own_lines(node))
        openers.append(_Opener(node.lineno, qualified, where, reason, tuple(gate.supplied(node, qualified, aliases, strings))))
    return _FileFacts(parsed.rel, _definitions_in(parsed.tree, gate.shared), openers)


def _file_findings(file: _FileFacts, gate: _Gate, definitions: _Definitions, exempt: Mapping[str, str], used: set[str]) -> list[Finding]:
    spread = sorted(gate.shared)[0] if gate.shared else "KEEPALIVES"
    out: list[Finding] = []
    for opener in file.openers:
        supplied = definitions.supplied(opener, file.rel)
        missing = [k for k in gate.required if k not in supplied.keys]
        if not missing and not supplied.problems:
            continue
        entry = next((k for k in (f"{file.rel}::{opener.where}", file.rel) if k in exempt), None)
        if entry is not None:
            used.add(entry)
            continue
        if opener.reason:
            continue
        what = f"{opener.qualified}(...) in {opener.where} " + (
            "cannot be shown to set keepalives: " + "; ".join(supplied.problems) if supplied.problems else f"is missing {', '.join(missing)}"
        )
        if opener.reason == "":
            what += marker_hint(MARKER, opener.reason)
        out.append(Finding(file.rel, opener.line, RULE, f"{what}. Pass **{spread} or the keywords literally"))
    return out


def _collect(
    root: Union[str, Path],
    *,
    openers: Iterable[str],
    kwargs_carriers: Iterable[str],
    required: Iterable[str],
    shared_dict_names: Iterable[str],
    trusted_mappings: Mapping[str, Iterable[str]],
    exempt: Mapping[str, str],
    skip_dir_names: Iterable[str],
    include_tests: bool,
    min_files: int,
    allow_unparsed: bool,
    use_git: Optional[bool],
) -> list[Finding]:
    empty = [key for key, reason in exempt.items() if not str(reason).strip()]
    if empty:
        raise ValueError(f"connection_liveness_kwargs: exempt entries need a reason: {', '.join(sorted(empty))}")
    gate = _Gate(
        openers=frozenset(openers),
        carriers=frozenset(kwargs_carriers),
        required=tuple(required),
        shared=frozenset(shared_dict_names),
        trusted=tuple((name, frozenset(keys)) for name, keys in trusted_mappings.items()),
    )
    files: list[_FileFacts] = []
    skip = skip_set(skip_dir_names, include_tests=include_tests)
    scan: ScanResult = run_check(tree_check(root, lambda parsed: files.append(_facts_in(parsed, gate)), lambda scan: scan, skip=skip, use_git=use_git))
    check_scan(scan, min_files=min_files, allow_unparsed=allow_unparsed)
    definitions = _Definitions(files, gate.required)
    used: set[str] = set()
    findings = [f for file in files for f in _file_findings(file, gate, definitions, exempt, used)]
    stale = sorted(set(exempt) - used)
    findings.extend(
        Finding(key.split("::", 1)[0], 0, RULE, f"exempt entry {key!r} matches no connection opener that would be reported; remove it") for key in stale
    )
    return sorted(findings, key=lambda f: (f.path, f.line))


def find_connections_without_liveness_kwargs(
    root: Union[str, Path],
    *,
    openers: Iterable[str] = DEFAULT_OPENERS,
    kwargs_carriers: Iterable[str] = DEFAULT_KWARGS_CARRIERS,
    required: Iterable[str] = DEFAULT_REQUIRED,
    shared_dict_names: Iterable[str] = DEFAULT_SHARED_DICT_NAMES,
    trusted_mappings: Optional[Mapping[str, Iterable[str]]] = None,
    exempt: Optional[Mapping[str, str]] = None,
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every connection opener under *root* that does not supply the liveness keywords, sorted by path and line.

    Raises ``EmptyScanError`` below *min_files* parsed files and ``UnparsedFilesError`` for a file that cannot be read or
    parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it."""
    return _collect(
        root,
        openers=openers,
        kwargs_carriers=kwargs_carriers,
        required=required,
        shared_dict_names=shared_dict_names,
        trusted_mappings=trusted_mappings or {},
        exempt=exempt or {},
        skip_dir_names=skip_dir_names,
        include_tests=include_tests,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )


def assert_every_connection_has_liveness_kwargs(
    root: Union[str, Path],
    *,
    openers: Iterable[str] = DEFAULT_OPENERS,
    kwargs_carriers: Iterable[str] = DEFAULT_KWARGS_CARRIERS,
    required: Iterable[str] = DEFAULT_REQUIRED,
    shared_dict_names: Iterable[str] = DEFAULT_SHARED_DICT_NAMES,
    trusted_mappings: Optional[Mapping[str, Iterable[str]]] = None,
    exempt: Optional[Mapping[str, str]] = None,
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    grow: Optional[bool] = None,
    use_git: Optional[bool] = None,
    request: Optional[Any] = None,
) -> None:
    """Fail on any opener without the liveness keywords, or with *baseline_path* on any the baseline does not accept."""
    found = find_connections_without_liveness_kwargs(
        root,
        openers=openers,
        kwargs_carriers=kwargs_carriers,
        required=required,
        shared_dict_names=shared_dict_names,
        trusted_mappings=trusted_mappings,
        exempt=exempt,
        skip_dir_names=skip_dir_names,
        include_tests=include_tests,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )
    guidance = "a connection through a silent-drop tunnel hangs for the OS keepalive timer (two hours on Windows); spread KEEPALIVES into the call; accept a call with `# liveness-ok: <reason>`"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="connection_liveness_kwargs", refresh_command="PY_CI_SHARED_REFRESH=connection_liveness_kwargs")
        baseline.enforce(found, refresh=refresh, guidance=guidance, grow=grow, request=request).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} connection-liveness-kwargs finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
