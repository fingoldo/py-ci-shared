"""No test assertion has an environment value or a resolved DSN as an operand, because pytest prints operands.

pytest's assertion rewrite explains a failing ``assert`` by printing the value of every name, call and comparison in
it, and it does so even when the assert carries its own message: ``assert dsn is None, "a DSN was resolved"`` still
prints the DSN under the message. So ``assert "K" not in os.environ`` prints ``repr(os.environ)``, every ``.env`` value
included, and ``assert dsn == FAKE`` prints the real DSN in exactly the failure it exists to catch. A
``self.assertEqual`` (any ``self.assert*``) and a mock's ``.assert_called_with(...)`` print their arguments too.

Real cases: the Upwork dashboard's ``test_an_unset_dsn_is_none`` printed the full production DSN when a ``.env`` was
present (audit 16b.2), and a py-ci-shared meta-test printed every ``.env`` value (fixed in ``import_side_effects`` by
8d47b8f). The safe shape folds the value to a bool BEFORE the assert: ``resolved = dsn is not None`` then
``assert not resolved, "a DSN was resolved"``.

A value is SECRET-SHAPED (tainted) when it is ``os.environ`` itself (or ``environ`` imported from ``os``), a subscript
or method call on it, ``os.getenv(...)``, a call to a resolver named in *resolvers* (default :data:`DEFAULT_RESOLVERS`:
``dsn_or_none``, ``get_dsn``, ``dotenv_values`` and kin) or named like one (:data:`RESOLVER_NAME`: ``_dsn()``), an f-string, ``or``/conditional expression, ``dict(...)``/
``str(...)``/... of a tainted value, or a name bound from one in the same function, an enclosing function or at module
scope. A comparison or a predicate method (``startswith``, ``isdigit``) is a bool, which is what makes the safe shape
safe. A resolver or ``environ`` imported under another name (``from db import get_dsn as _dashboard_dsn``) is the same one.
Not followed: a fixture that returns an environment value (the test only sees a parameter name).

A finding quotes the operand without the text of its literals (``dsn or '<35 characters>'``): a credential written in the test would otherwise reach the log
through this gate. Subscript keys and the name of the variable that is read stay.

Allowlist: a text file of ``relpath::qualname  # reason`` lines. An entry without a reason is a finding, and so is an
entry that no longer matches an offender (stale), so the list only shrinks.
"""

from __future__ import annotations

import ast
import copy
from ._core.unparse import unparse_stable
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Optional

from ._core.scopes import iter_scopes
from ._core.node_index import binop_operands
from ._core import Finding, ImportAliases, ScanResult, child_nodes, nodes_of, parse_text
from ._core import walk as shared_walk
from ._core.gate_contract import check_scan
from ._core.shared_helpers import assigned
from ._core.source import spelled_out
from ._core.call_names import func_name_or_none as _call_name
from ._core import ParsedFile
from ._core.corpus import DEFAULT_EXCLUDE
from ._core.perfile import FileCheck, checked_per_file, listed_check, run_check
from ._core.scan import corpus_pairs

__all__ = [
    "DEFAULT_RESOLVERS",
    "RESOLVER_NAME",
    "RULE",
    "assert_no_secret_assertion_operands",
    "find_secret_assertion_operands",
    "offenders_in_source",
    "load_allowlist",
]

RULE = "secret-assertion-operand"
#: Calls whose result is a DSN or a mapping of secrets. Consumers add their own with ``resolvers=``.
DEFAULT_RESOLVERS = frozenset(
    {
        "dsn_or_none",
        "get_dsn",
        "_get_dsn",
        "resolve_dsn",
        "_resolve_dsn",
        "get_database_url",
        "database_url",
        "dotenv_values",
        "database_jobstracker_url_from_dotenv",
    }
)
#: A call named like a DSN getter (``_dsn``, ``get_dsn``, ``resolve_dsn``, ``dsn_or_none``) is a resolver too; a
#: predicate such as ``dsn_is_configured`` does not match.
RESOLVER_NAME = re.compile(r"_?(get_|resolve_|_resolve_)?(dsn|database_url)(_or_none)?", re.IGNORECASE)
_ENV_GETTERS = frozenset({"getenv", "getenvb"})
_ENVIRONS = frozenset({"environ", "environb"})
#: Methods of a mapping whose first argument is a key, not a value.
_KEYED_METHODS = frozenset({"get", "pop", "setdefault"})
#: An environment variable name whose value is a secret. Not ``PWD`` (the working directory on POSIX) nor ``SESSION``
#: (``SESSIONNAME=Console`` on Windows). A ``*_URL``/``*_URI`` counts here, since the gate cannot see the value.
SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSW(OR)?D|DSN|CREDENTIAL|AUTH|COOKIE|PRIVATE)", re.IGNORECASE)
_URL_NAME = re.compile(r"_UR[LI]$|^DATABASE", re.IGNORECASE)
#: Methods of a str or mapping that return a bool or a count, never the value.
_PREDICATE_METHODS = frozenset({"startswith", "endswith", "__contains__", "count", "find", "rfind", "index", "__len__", "keys"})
#: Builtins that carry their argument's text into their result.
_CARRYING_BUILTINS = frozenset({"dict", "str", "repr", "list", "tuple", "sorted", "set", "frozenset", "format", "ascii", "vars"})


def _is_environ(node: ast.AST, aliases: ImportAliases) -> bool:
    """``os.environ`` under any name of the module or of the mapping, or a bare ``environ`` wherever it comes from."""
    if isinstance(node, ast.Name) and node.id in _ENVIRONS:
        return True
    module, _, name = (aliases.qualified_name(node) or "").rpartition(".") if isinstance(node, (ast.Name, ast.Attribute)) else ("", "", "")
    return module == "os" and name in _ENVIRONS


#: Whole words of a secret variable name for the assertion gate. A substring match flagged ordinary settings (AUTHOR_NAME,
#: MONKEY_MODE, KEYBOARD_LAYOUT). The redaction in secret_safe_test_output keeps the broad SECRET_NAME: over-matching there is the safe side.
_SECRET_WORDS = frozenset(
    {
        "KEY",
        "KEYS",
        "TOKEN",
        "TOKENS",
        "SECRET",
        "SECRETS",
        "PASSWORD",
        "PASSWORDS",
        "PASSWD",
        "DSN",
        "DSNS",
        "CREDENTIAL",
        "CREDENTIALS",
        "AUTH",
        "AUTHORIZATION",
        "AUTHENTICATION",
        "COOKIE",
        "COOKIES",
        "PRIVATE",
    }
)


def _secret_name(name: str) -> bool:
    return any(word in _SECRET_WORDS for word in name.upper().split("_")) or bool(_URL_NAME.search(name))


def _binding_strings(node: ast.AST) -> "list[tuple[ast.AST, Optional[list[str]]]]":
    """``(target, strings)`` for each name binding of *node*: a plain ``x = "A"`` holds ["A"], ``for x in ("A", "B")`` holds both,
    any other binding holds None (unknown)."""
    if isinstance(node, (ast.For, ast.AsyncFor)):
        it = node.iter
        ok = isinstance(it, (ast.Tuple, ast.List)) and bool(it.elts) and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in it.elts)
        return [(node.target, [e.value for e in it.elts] if ok else None)]  # type: ignore[attr-defined]
    if isinstance(node, ast.AugAssign):
        return [(node.target, None)]
    return [(target, [value.value] if isinstance(value, ast.Constant) and isinstance(value.value, str) else None) for target, value in assigned(node)]


def _literal_bindings(nodes: "Iterable[ast.AST]") -> "dict[str, list[str]]":
    """Names whose every binding in the scope is a str constant or a loop over str constants, with all the strings they can hold."""
    held: "dict[str, list[str]]" = {}
    spoiled: "set[str]" = set()
    for node in nodes:
        for target, values in _binding_strings(node):
            if isinstance(target, ast.Name) and values is not None:
                held.setdefault(target.id, []).extend(values)
            else:
                spoiled.update(n.id for n in nodes_of(target, ast.Name))
    return {name: vals for name, vals in held.items() if name not in spoiled}


def _is_method_of_environ(node: ast.Call, methods: "frozenset[str]", aliases: ImportAliases) -> bool:
    return isinstance(node.func, ast.Attribute) and node.func.attr in methods and _is_environ(node.func.value, aliases)


def _harmless_env_read(node: ast.AST, literals: "dict[str, list[str]]", aliases: ImportAliases) -> bool:
    """``os.environ["HOME"]``, ``os.getenv("HOME")`` or ``os.environ.get("HOME")``: one variable, named by a literal that does not look secret.

    pytest prints only the value of such a read (checked on pytest 8: the operand is the VALUE, never the environment), so
    a non-secret name is harmless. A secret-shaped name, or a read whose name is not a literal, stays tainted."""
    if isinstance(node, ast.Subscript) and _is_environ(node.value, aliases):
        key: ast.AST = node.slice
    elif isinstance(node, ast.Call) and node.args and (aliases.is_called(node, _ENV_GETTERS) or _is_method_of_environ(node, frozenset({"get"}), aliases)):
        key = node.args[0]
    else:
        return False
    if isinstance(key, ast.Name) and key.id in literals:
        return not any(_secret_name(v) for v in literals[key.id])
    return isinstance(key, ast.Constant) and isinstance(key.value, str) and not _secret_name(key.value)


class _Taint:
    def __init__(self, names: "set[str]", resolvers: "frozenset[str]", aliases: ImportAliases, literals: "Optional[dict[str, list[str]]]" = None) -> None:
        self.names = names
        self.resolvers = resolvers
        self.aliases = aliases
        self.literals = literals or {}

    def is_tainted(self, node: ast.AST) -> bool:
        if _is_environ(node, self.aliases):
            return True
        if _harmless_env_read(node, self.literals, self.aliases):
            return False
        if isinstance(node, ast.Name):
            return node.id in self.names
        if isinstance(node, ast.Subscript):
            return self.is_tainted(node.value)
        if isinstance(node, ast.Call):
            return self._call_tainted(node)
        if isinstance(node, ast.BinOp):
            # A chain of operators is flattened with a loop: a long ``+`` expression must not reach the recursion limit.
            return any(self.is_tainted(part) for part in binop_operands(node, (ast.operator,)))
        return any(self.is_tainted(part) for part in self._carried_parts(node))

    def _carried_parts(self, node: ast.AST) -> list[ast.AST]:
        """The sub-expressions whose value an expression can carry through to its own value."""
        if isinstance(node, ast.JoinedStr):
            return [v.value for v in node.values if isinstance(v, ast.FormattedValue)]
        if isinstance(node, (ast.FormattedValue, ast.NamedExpr, ast.Starred)):
            return [node.value]
        if isinstance(node, ast.IfExp):
            return [node.body, node.orelse]
        if isinstance(node, ast.BoolOp):  # `a or b` evaluates to one of its operands, not to a bool
            return list(node.values)
        if isinstance(node, ast.BinOp):  # "prefix" + dsn, "%s" % dsn
            return [node.left, node.right]
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return list(node.elts)
        return []

    def _is_resolver(self, name: Optional[str]) -> bool:
        return name is not None and (name in self.resolvers or name in _ENV_GETTERS or bool(RESOLVER_NAME.fullmatch(name)))

    def _call_tainted(self, node: ast.Call) -> bool:
        name = _call_name(node.func)
        if self._is_resolver(name) or any(map(self._is_resolver, self.aliases.called_names(node))):
            return True
        if isinstance(node.func, ast.Name) and name in _CARRYING_BUILTINS:
            return any(self.is_tainted(a) for a in node.args)
        if isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in _PREDICATE_METHODS or attr.startswith("is"):
                return False
            if attr == "format" and any(self.is_tainted(a) for a in [*node.args, *(k.value for k in node.keywords)]):
                return True
            return self.is_tainted(node.func.value)
        return False

    def first_tainted(self, node: ast.AST) -> Optional[ast.AST]:
        """The first secret-shaped sub-expression pytest would print, or None."""
        queue = [node]
        while queue:
            sub = queue.pop(0)
            if self.is_tainted(sub):
                return sub
            if not _harmless_env_read(sub, self.literals, self.aliases):  # its ``os.environ`` operand is evaluated, never printed
                queue.extend(child_nodes(sub))
        return None


def _targets(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, (ast.Tuple, ast.List)):
        return [n for elt in node.elts for n in _targets(elt)]
    if isinstance(node, ast.Starred):
        return _targets(node.value)
    return []


def _bindings(node: ast.AST) -> "list[tuple[ast.AST, ast.AST]]":
    """``(target, value)`` pairs *node* binds: assignments, walrus, ``for``/comprehension targets, ``with ... as``."""
    if isinstance(node, ast.AugAssign):
        return [(node.target, node.value)]
    if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
        return [(node.target, node.iter)]
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return [(item.optional_vars, item.context_expr) for item in node.items if item.optional_vars is not None]
    return list(assigned(node))


def _scope_taint(own: "list[ast.AST]", inherited: "set[str]", resolvers: "frozenset[str]", aliases: ImportAliases) -> "set[str]":
    """Names bound from a tainted value in a scope (*own*: its own nodes), to a fixed point (``b = a.strip()`` after ``a = getenv(..)``)."""
    names = set(inherited)
    bindings = [pair for node in own for pair in _bindings(node)]  # collected once: every round of the fixed point used to walk the scope again
    while True:
        taint = _Taint(names, resolvers, aliases)
        grown = set(names)
        for target, value in bindings:
            if taint.is_tainted(value):
                grown.update(_targets(target))
        if grown == names:
            return names
        names = grown


def _printed_operands(node: ast.AST) -> list[ast.expr]:
    """The expressions pytest (or unittest/mock) prints when *node* fails, or [] when *node* is not an assertion."""
    if isinstance(node, ast.Assert):
        return [node.test] + ([node.msg] if node.msg is not None else [])
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr.startswith("assert"):
        if node.func.attr in ("assertRaises", "assertRaisesRegex", "assertWarns", "assertWarnsRegex", "assertLogs", "assertNoLogs"):
            return []
        return [*node.args, *(k.value for k in node.keywords)]
    return []


_SOURCE_WORDS = ("environ", "getenv", "dsn", "database_url")


def _can_taint(source: str, resolvers: "frozenset[str]") -> bool:
    """Whether *source* spells any origin of a tainted value: ``environ``, ``getenv``, a DSN-shaped resolver name or a named resolver.

    Every taint starts at one of those names (``_is_environ``, ``_ENV_GETTERS``, ``RESOLVER_NAME``, *resolvers*), so a module
    without them has no offender and need not be parsed or walked."""
    text = spelled_out(source)
    lowered = text.lower()
    return any(word in lowered for word in _SOURCE_WORDS) or any(name in text for name in resolvers)


def _keys_in(node: ast.AST) -> "list[ast.AST]":
    """The parts of *node* that name a value rather than being one: a subscript key, the first argument of ``getenv``, ``get``, ``pop``, ``setdefault``."""
    if isinstance(node, ast.Subscript):
        return [node.slice]
    if isinstance(node, ast.Call) and _call_name(node.func) in _ENV_GETTERS | _KEYED_METHODS:
        return node.args[:1]  # type: ignore[return-value]  # a list of expressions
    return []


def _shown(operand: ast.AST) -> str:
    """*operand* as source, the text of its literals withheld (a credential in the test must not reach the log through this gate)."""
    shown = copy.deepcopy(operand)
    keys = {id(key) for node in shared_walk(shown) for key in _keys_in(node)}
    for node in nodes_of(shown, ast.Constant):
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)) and node.value and id(node) not in keys:
            text = f"<{len(node.value)} characters>"
            node.value = text if isinstance(node.value, str) else text.encode()
    return unparse_stable(shown)


def offenders_in_source(source: str, path: str = "<string>", *, resolvers: Iterable[str] = DEFAULT_RESOLVERS) -> list[tuple[str, int, str]]:
    """``(qualname, line, offending expression)`` for each assertion in *source* that would print a secret-shaped value.

    The expression comes without the text of its literals (see the module doc)."""
    resolver_set = frozenset(resolvers)
    if not _can_taint(source, resolver_set):
        return []
    tree = parse_text(source, filename=path)
    aliases = ImportAliases.from_tree(tree)
    found: list[tuple[str, int, str]] = []

    own_of = {
        id(scope.node if scope.node is not None else tree): scope.nodes for scope in iter_scopes(tree)
    }  # the shared per-tree index: each scope's own nodes, collected once

    def visit(scope: ast.AST, qual: str, inherited: "set[str]") -> None:
        own = own_of[id(scope)]
        names = _scope_taint(own, inherited, resolver_set, aliases)
        taint = _Taint(names, resolver_set, aliases, _literal_bindings(own))
        for node in own:
            for expr in _printed_operands(node):
                hit = taint.first_tainted(expr)
                if hit is not None:
                    found.append((qual or "<module>", getattr(node, "lineno", 0), _shown(hit)))
                    break
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(node, f"{qual}.{node.name}" if qual else node.name, names)
            elif isinstance(node, ast.ClassDef):
                # A class body is not an enclosing scope for its methods' names, but module names still reach them.
                visit(node, f"{qual}.{node.name}" if qual else node.name, inherited)

    visit(tree, "", set())
    return sorted(set(found), key=lambda f: (f[1], f[0]))


def load_allowlist(path: Path) -> "tuple[dict[str, str], list[str]]":
    """``({key: reason}, problems)`` from ``relpath::qualname  # reason`` lines; a missing file is an empty list."""
    entries: dict[str, str] = {}
    problems: list[str] = []
    if not path.exists():
        return entries, problems
    for number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, reason = line.partition("#")
        if not sep or not reason.strip():
            problems.append(f"{path.name}:{number}: allowlist entry {key.strip()!r} has no reason (`relpath::qualname  # why`)")
            continue
        entries[key.strip()] = reason.strip()
    return entries, problems


def _listed(
    test_files: Iterable[Path], root: Optional[Path], resolvers: "frozenset[str]", finish: "Callable[[list[Finding], ScanResult], Any]", min_files: int = 1
) -> FileCheck:
    """The check over *test_files* (files or directories) whose *finish* gets the findings in the order the files are listed in."""
    rel_root = None if root is None else Path(root)
    files = [
        path
        for path, _ in corpus_pairs(
            [Path(p) for p in test_files],
            rel_root=rel_root,
            patterns=("*.py",),
            exclude=DEFAULT_EXCLUDE,
            include_untracked=True,
            use_git=None,
            include_stubs=False,
        )[0]
    ]

    def of_file(parsed: ParsedFile) -> list[Finding]:
        return [
            Finding(parsed.rel, line, RULE, f"{qual}: `{expr}`", key=f"{parsed.rel}::{qual}")
            for qual, line, expr in offenders_in_source(parsed.source, parsed.rel, resolvers=resolvers)
        ]

    return listed_check(files, of_file, finish, min_files=min_files, rel_root=rel_root)


def _find_check(
    test_files: Iterable[Path], *, root: Optional[Path] = None, resolvers: Iterable[str] = DEFAULT_RESOLVERS, allow_unparsed: bool = True
) -> FileCheck:
    def finish(found: "list[Finding]", scan: ScanResult) -> "list[Finding]":
        return found if allow_unparsed else [*scan.unparsed_findings(), *found]

    return _listed(test_files, root, frozenset(resolvers) | DEFAULT_RESOLVERS, finish)


@checked_per_file(_find_check)
def find_secret_assertion_operands(
    test_files: Iterable[Path], *, root: Optional[Path] = None, resolvers: Iterable[str] = DEFAULT_RESOLVERS, allow_unparsed: bool = True
) -> list[Finding]:
    """Every assertion in *test_files* (files or directories) that would print an environment value or a DSN."""
    return run_check(_find_check(test_files, root=root, resolvers=resolvers, allow_unparsed=allow_unparsed))


def _assert_check(
    test_files: Iterable[Path],
    *,
    root: Optional[Path] = None,
    resolvers: Iterable[str] = (),
    allowlist_path: Optional[Path] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    def report(found: "list[Finding]", scan: ScanResult) -> None:
        check_scan(scan, min_files=min_files, allow_unparsed=allow_unparsed)
        allowed, problems = load_allowlist(Path(allowlist_path)) if allowlist_path is not None else ({}, [])
        offenders = [f for f in found if f.key not in allowed]
        live = {f.key for f in found}
        stale = [f"allowlist entry {key!r} matches no offender any more; delete it" for key in sorted(allowed) if key not in live]
        lines = [f.render() for f in offenders] + problems + stale
        if lines:
            raise AssertionError(
                f"{len(offenders)} assertion(s) would print an environment value or a DSN when they fail (pytest prints every "
                "operand, even under a custom message). Fold the value to a bool first: `resolved = dsn is not None` then "
                "`assert not resolved, 'a DSN was resolved'`:\n  " + "\n  ".join(lines)
            )

    return _listed(test_files, root, frozenset(resolvers) | DEFAULT_RESOLVERS, report, min_files)


@checked_per_file(_assert_check)
def assert_no_secret_assertion_operands(
    test_files: Iterable[Path],
    *,
    root: Optional[Path] = None,
    resolvers: Iterable[str] = (),
    allowlist_path: Optional[Path] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on an assertion whose printed operand is an environment value or a DSN.

    *test_files*: files or directories (test trees). *resolvers*: extra function names whose result is a secret, on top
    of :data:`DEFAULT_RESOLVERS`. *allowlist_path*: ``relpath::qualname  # reason`` entries (relpath relative to *root*);
    an entry without a reason or matching no offender fails too.
    """
    run_check(_assert_check(test_files, root=root, resolvers=resolvers, allowlist_path=allowlist_path, min_files=min_files, allow_unparsed=allow_unparsed))
