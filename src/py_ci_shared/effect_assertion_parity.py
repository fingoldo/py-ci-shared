"""Shared check: a side effect the code performs must be one some test actually inspects.

WHERE THIS CAME FROM
--------------------
A mutation sweep of ``realtime_applications`` measured it. Deleting the statement ``cur.execute(...)``
went unnoticed 28 times across 11 files; deleting ``conn.commit()`` went unnoticed 14 times across 6;
deleting ``conn.rollback()`` 7 times across 5. The suite is 3,600 tests and green, and it stayed green
with the database writes removed.

The cause is not laziness. It is that a mock stands in for the database, the code calls it, and the
test then asserts on the RETURN VALUE -- which a mock supplies whether or not the call was made. The
effect is the whole point of those functions, and it is the one thing nothing looks at.

WHAT THIS CHECKS, AND WHAT IT CANNOT
------------------------------------
For every module that performs an effect (a call to ``commit``, ``rollback``, ``execute`` -- the set is
the caller's), at least one of the TESTS THAT IMPORT that module must inspect that effect on a mock:
``.commit.assert_called_once()``, ``.execute.call_args``, ``.rollback.called`` and so on. A module that
no test imports is reported too. An assertion that also holds when the call never came
(``assert_not_called()``, ``not commit.called``, ``call_count == 0``) inspects nothing: it passes with the
effect deleted. A test that runs the module on a real database needs no mock.

It is a proxy, and a cheap one -- an AST walk over both sides, no execution. Mutation testing is what
actually measures whether a test would notice; this answers the far narrower question "does anything
even look?", in seconds rather than hours, which is what makes it usable in a hook.

Three limits, stated rather than papered over:

* **A pass is not proof.** A test can assert ``execute.called`` and check nothing about the SQL it was
  given. That satisfies this check and would still miss a mutated query.
* **A failure is not always a defect.** A module may be exercised end-to-end against a real database
  in an integration test that never touches a mock. Such modules belong in the baseline with a note
  saying so, which is why the ratchet takes descriptions rather than a bare set of names.
* **A double written by hand is not known.** A class of the test with a ``commit`` of its own, which counts
  its calls (``assert conn.commits == 1``), is no mock. Such a module belongs in the baseline as well.

The point is the direction: the list can only shrink, and every entry in it names a real effect that
no test currently inspects.
"""

from __future__ import annotations
from ._core.packed import LateDict
from ._core.outcome import entries_word

import ast
import logging
import os
import re
from collections.abc import Collection, Iterable, Iterator, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, cast

from ._core import DEFAULT_EXCLUDE, ImportAliases, SourceError, iter_files, nodes_of, parse_file, read_source, relative_posix, resolve_relative
from ._core.lockstep import in_step, once_in_step
from ._core.node_index import child_nodes, import_statements
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult, _collection_paused
from ._core.shared_helpers import final_name, is_test_path, text_of, value_behind
from ._core.sql_text import sql_text
from ._core.visit_cache import cache_enabled, remembered_over
from ._effect_helpers import Known, Told, add_to, helpers_of, told_by
from ._effect_inspections import BEFORE_ANY_CALL, DRIVERS, Helpers, SuiteFile, opens_a_database

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_EFFECTS",
    "assert_effects_are_asserted",
    "assert_repo_effects_are_asserted",
    "build_import_map",
    "find_unasserted_effects",
]

#: The effects worth pairing by default: a transaction boundary and a statement execution. Each is a
#: call whose entire purpose is what it does elsewhere, so a return-value assertion cannot see it.
DEFAULT_EFFECTS: tuple[str, ...] = ("commit", "rollback", "execute", "executemany", "execute_values")

#: Import roots that are definitely NOT this project, so an attribute call through them is a real
#: driver effect rather than a call into a sibling module. Deliberately a small allow-list of the
#: database libraries this check is about: anything else is treated as possibly-first-party, which
#: errs toward NOT reporting -- the direction that sends nobody to write a wrong assertion.
_THIRD_PARTY_ROOTS = DRIVERS | {"sqlalchemy", "databases"}


#: Calls whose argument holds a statement execute() runs: ``cur.execute(sql)``, ``session.execute(text(sql))``.
_STATEMENT_CALLS = frozenset({"execute", "executemany", "execute_values", "execute_batch", "exec_driver_sql"})
_STATEMENT_KEYWORDS = ("sql", "statement", "query", "operation")
#: What calls a function that it is handed, so that ``asyncio.to_thread(conn.commit)`` is a commit. Any other function may as well take ``row.commit``, the name
#: of a git commit.
_RUNNERS = frozenset(
    {
        "to_thread",
        "run_in_executor",
        "run_sync",
        "run_in_threadpool",
        "submit",
        "partial",
        "Thread",
        "Timer",
        "register",
        "call_soon",
        "call_soon_threadsafe",
        "call_later",
        "callback",
        "addCleanup",
    }
)
#: SQLAlchemy statement constructors, read for what they build.
_READ_CONSTRUCTS = frozenset({"select"})
_READ_LEADS = frozenset({"SELECT", "SHOW", "VALUES", "TABLE", "DESCRIBE", "DESC"})
_WRITE_WORD = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|UPSERT|TRUNCATE|COPY|CREATE|ALTER|DROP|GRANT|REVOKE)\b")
_ROW_LOCK = re.compile(r"\bFOR\s+(NO\s+KEY\s+)?(UPDATE|SHARE|KEY\s+SHARE)\b")


def _strip_sql_noise(sql: str) -> str:
    """*sql* without comments and quoted literals, upper-cased, so keywords are read and data is not."""
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"'(?:[^']|'')*'", "''", sql)
    return sql.upper()


def _sql_is_read(sql: str) -> bool:
    """True when a literal statement only reads. ``WITH ... SELECT`` reads; a CTE that writes, ``SELECT ... INTO``,
    ``EXPLAIN ANALYZE`` and anything not recognised count as writes."""
    text = _strip_sql_noise(sql).lstrip(" \t\r\n(;")
    words = text.split(None, 3)
    if not words or words[0] not in _READ_LEADS | {"WITH", "EXPLAIN"}:
        return False
    if words[0] == "EXPLAIN" and "ANALYZE" in words[1:3]:
        return False  # EXPLAIN ANALYZE runs the statement
    return not _WRITE_WORD.search(_ROW_LOCK.sub(" ", text)) and not re.search(r"\bINTO\b", text)


def _statement_is_read(args: "Sequence[ast.expr]", keywords: "Iterable[ast.keyword]", tree: ast.Module, *, first: int = 0) -> bool:
    """True when the statement among the arguments of an execute-like call only reads: a literal, one behind a name, or a ``select(...)`` construct.

    *first* is its position. Each piece that only the running program knows becomes a neutral placeholder; one before the first word (``f"{verb} FROM t"``)
    makes the statement unknowable, so it counts as a write."""
    given = [keyword.value for keyword in keywords if keyword.arg in _STATEMENT_KEYWORDS]
    arg = args[first] if len(args) > first else next(iter(given), None)
    if arg is None:
        return False
    head = value_behind(arg, tree)
    while isinstance(head, ast.Call) or (isinstance(head, ast.Attribute) and isinstance(head.value, ast.Call)):
        head = head.func if isinstance(head, ast.Call) else head.value  # select(Model).where(...)
    if final_name(head) in _READ_CONSTRUCTS and isinstance(value_behind(arg, tree), ast.Call):
        return True
    return _sql_is_read(sql_text(arg, tree, unknown=" ? "))


class _Parser:
    """Parses through ``_core.parse_file`` (BOM-safe, cached on mtime) and remembers every file it could not parse, so
    the caller reports them instead of treating an unreadable file as one with nothing in it."""

    def __init__(self, repo_root: Optional[Path] = None) -> None:
        self.repo_root = repo_root
        self.unparsed: dict[str, str] = {}

    def __call__(self, path: Path) -> Optional[ast.Module]:
        try:
            return parse_file(path)
        except SourceError as exc:
            rel = relative_posix(path, self.repo_root) if self.repo_root is not None else Path(path).as_posix()
            self.unparsed[rel] = f"{exc.kind} at line {(exc.line if exc.line is not None else 1)}: {exc.message}"
            return None


def _tree(path: Path) -> Optional[ast.Module]:
    try:
        return parse_file(path)
    except SourceError as exc:
        logger.debug("could not parse file, skipped: %s", type(exc).__name__)
        return None


def _import_bases(repo_root: Path, module_path: Path, node: ast.ImportFrom) -> "list[Path]":
    """Where ``<node.module>`` can lie on the disk for an import in *module_path*, without a suffix."""
    parts = node.module.split(".") if node.module else []
    if node.level:
        base = module_path.parent
        for _ in range(node.level - 1):
            base = base.parent
        roots = [base]
    else:
        roots = [repo_root, repo_root / "src"]
        if parts and parts[0] == repo_root.name:
            roots.append(repo_root.parent)
    return [root.joinpath(*parts) for root in roots]


def _binds_a_module(repo_root: Path, module_path: Path, node: ast.ImportFrom, name: str) -> bool:
    """Whether ``from <node.module> import <name>`` in *module_path* names a MODULE FILE of this repository."""
    targets = [base / name for base in _import_bases(repo_root, module_path, node)]
    return any(target.with_suffix(".py").is_file() or (target / "__init__.py").is_file() for target in targets)


def _files_imported_from(repo_root: Path, module_path: Path, node: ast.ImportFrom) -> "list[Path]":
    """The files of this repository that ``from <node.module> import ...`` in *module_path* may read."""
    return [file for base in _import_bases(repo_root, module_path, node) for file in (base.with_suffix(".py"), base / "__init__.py") if file.is_file()]


def _binds_an_own_function(repo_root: Path, module_path: Path, node: ast.ImportFrom, name: str) -> bool:
    """Whether ``from <node.module> import <name>`` in *module_path* names a function that a module of this repository DEFINES. One that the module got from a
    driver is the driver's."""
    trees = [tree for tree in map(_tree, _files_imported_from(repo_root, module_path, node)) if tree is not None]
    return any(isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == name for tree in trees for stmt in tree.body)


def _local_module_names(tree: ast.AST, path: Path, repo_root: Optional[Path]) -> set[str]:
    """Names bound to a first-party MODULE: ``from . import graphql``, ``from pkg import graphql``, ``import pkg.graphql
    as graphql``, ``import helpers``. ``from pkg.db import conn`` binds whatever ``conn`` is -- an object, not a module --
    unless ``pkg/db/conn.py`` exists; without *repo_root* every non-driver ``from`` import is assumed to be a module."""
    names: set[str] = set()
    for node in import_statements(tree):
        if isinstance(node, ast.ImportFrom) and (node.level or (node.module or "").split(".")[0] not in _THIRD_PARTY_ROOTS):
            for alias in node.names:
                if alias.name == "*":
                    continue
                if repo_root is None or _binds_a_module(repo_root, path, node, alias.name):
                    names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in _THIRD_PARTY_ROOTS:
                    continue
                names.add(alias.asname or alias.name.split(".")[0])
    return names


class _LazyLocalModules:
    """:func:`_local_module_names` of a module, computed on the first membership test."""

    def __init__(self, tree: ast.AST, path: Path, repo_root: Optional[Path]) -> None:
        self._args = (tree, path, repo_root)
        self._names: Optional[set[str]] = None

    def __contains__(self, name: object) -> bool:
        if self._names is None:
            self._names = _local_module_names(*self._args)
        return name in self._names


class _Performed:
    """The effects that the calls of one module have."""

    def __init__(self, tree: ast.Module, path: Path, effects: Collection[str], repo_root: Optional[Path], own_files: "Optional[set[Path]]" = None) -> None:
        self.own_files = own_files
        self.tree, self.path, self.effects, self.repo_root = tree, path, frozenset(effects), repo_root
        self.aliases = ImportAliases.from_tree(tree)
        self.defined_here = {node.name for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef) if node.name in effects}
        #: The import statements are resolved against the file system only when an effect call has a bare-name base.
        self.local_modules = _LazyLocalModules(tree, path, repo_root)

    def of(self, call: ast.Call) -> "Iterator[str]":
        """The effect of *call* itself, and those of the methods that it hands to something that will call them."""
        func = value_behind(call.func, self.tree)  # done = conn.commit; done()
        if self._method(func):
            effect = self._of_method(func, call.args, call.keywords)
        else:
            effect = self._of_function(func if isinstance(func, ast.Name) else call.func, call)
        handed = []
        if any(runner in _RUNNERS or "retry" in runner.lower() for runner in self.aliases.called_names(call)):
            handed = [self._of_method(arg, call.args[position:], call.keywords) for position, arg in enumerate(call.args, 1)]
            handed += [self._of_method(keyword.value, (), call.keywords) for keyword in call.keywords]
        yield from filter(None, [effect, *handed])

    def _method(self, func: ast.expr) -> "Optional[tuple[ast.expr, str]]":
        """``(conn, "commit")`` for ``conn.commit`` and for ``getattr(conn, "commit")``."""
        if isinstance(func, ast.Attribute):
            return func.value, func.attr
        if isinstance(func, ast.Call) and self.aliases.is_called(func, "getattr") and len(func.args) > 1:
            return func.args[0], text_of(func.args[1], self.tree) or ""
        return None

    def _of_method(self, func: ast.expr, args: "Sequence[ast.expr]", keywords: "Sequence[ast.keyword]") -> Optional[str]:
        base, name = self._method(func) or (func, "")
        if name not in self.effects or self._is_own(base, name):
            return None
        return None if name in _STATEMENT_CALLS and _statement_is_read(args, keywords, self.tree) else name

    def _of_function(self, func: ast.expr, call: ast.Call) -> Optional[str]:
        """The effect of a bare call, ``execute_values(cur, sql, rows)``, unless this repository defines the function."""
        name = self.aliases.called(func) if isinstance(func, ast.Name) else None
        if name not in self.effects or func.id in self.defined_here or self._imports_own(func.id):  # type: ignore[attr-defined]  # a name: it has an effect's
            return None
        return None if name in _STATEMENT_CALLS and _statement_is_read(call.args, call.keywords, self.tree, first=1 if len(call.args) > 1 else 0) else name

    def _imports_own(self, local: str) -> bool:
        if self.repo_root is None or not self.aliases.is_imported(local):
            return False
        statements = [node for node in import_statements(self.tree) if isinstance(node, ast.ImportFrom)]
        found = [(node, alias.name) for node in statements for alias in node.names if (alias.asname or alias.name) == local]
        if self.own_files is not None:  # the visit of one file: which other files say so is noted, and the call counts until they are read
            self.own_files.update(file for node, _ in found for file in _files_imported_from(self.repo_root, self.path, node))
            return False
        return any(_binds_an_own_function(self.repo_root, self.path, node, name) for node, name in found)

    def _is_own(self, base: ast.expr, name: str) -> bool:
        """Whether ``base.name`` is no driver's: *base* is a module of this repository, or an object of a class of this file that defines the method itself."""
        if isinstance(base, ast.Name) and base.id in ("self", "cls"):
            return any(base in _own_code(cls) for cls in self._classes_with(name))
        if isinstance(base, ast.Call) and self.aliases.is_called(base, "super"):  # super().commit() is the driver's, unless the base class stands in this file
            names = {cls.name for cls in self._classes_with(name)}
            return any(base in _own_code(cls) and any(final_name(parent) in names for parent in cls.bases) for cls in nodes_of(self.tree, ast.ClassDef))
        made_by = value_behind(base, self.tree)
        if isinstance(made_by, ast.Call) and isinstance(made_by.func, ast.Name) and any(cls.name == made_by.func.id for cls in self._classes_with(name)):
            return True
        return isinstance(base, ast.Name) and base.id in self.local_modules

    def _classes_with(self, name: str) -> "list[ast.ClassDef]":
        """The classes of this file that define the method *name* or inherit it from another class of this file."""
        if name not in self.defined_here:
            return []
        classes = nodes_of(self.tree, ast.ClassDef)
        found = [cls for cls in classes if any(isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == name for stmt in cls.body)]
        while True:
            names = {cls.name for cls in found}
            more = [cls for cls in classes if cls not in found and any(final_name(base) in names for base in cls.bases)]
            if not more:
                return found
            found += more


def _own_code(cls: ast.ClassDef) -> "Iterator[ast.AST]":
    """The nodes of *cls* that belong to it and not to a class written inside it."""
    stack: "list[ast.AST]" = list(cls.body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, ast.ClassDef):
            stack.extend(child_nodes(node))


def _spelled_in_code(tree: ast.Module) -> "set[str]":
    """The names by which a call of the file can reach a function: a comment or a docstring that says ``commit`` has none."""
    spelled = {node.attr for node in nodes_of(tree, ast.Attribute)} | {node.id for node in nodes_of(tree, ast.Name)}
    spelled.update(alias.name.rpartition(".")[2] for node in import_statements(tree) for alias in node.names)
    spelled.update(node.value for node in nodes_of(tree, ast.Constant) if isinstance(node.value, str))
    return spelled


def _performs(
    path: Path, effects: Sequence[str], *, repo_root: Optional[Path] = None, tree: Optional[ast.Module] = None, own_files: "Optional[set[Path]]" = None
) -> set[str]:
    """Effects this module performs, as method calls: ``conn.commit()``, ``cur.execute(sql)``.

    ``execute`` is also an ordinary word. A module that DEFINES ``def execute(...)`` -- a GraphQL
    client wrapper, a command runner, a rules engine -- is not touching a database when it calls its
    own function, and neither is a caller reaching it as ``graphql.execute(...)``. Reporting those
    sends the reader to write an assertion about a driver that is not there, which is the same
    "fix that does not apply" failure this module already avoids for ``hash()`` and dict keys.

    So a name the file defines itself is not an effect (also ``self.execute(...)`` in a class that defines the method, and
    ``Client().execute(...)`` for a class of the file), and neither is a function that another module of the repository
    defines, nor an attribute call whose base is a first-party module the file imports (see :func:`_local_module_names`). Everything else is unchanged:
    ``cur.execute(...)`` on a parameter or an attribute is still an effect, and so is a bare ``execute_values(...)``
    imported from psycopg2 under any name, and so is ``conn.commit()`` on an object imported from a first-party module. A method that is handed to
    something that calls it (``asyncio.to_thread(conn.commit)``) is an effect as well.

    A read is not an effect: an execute-like call whose statement is a SQL literal that only reads (``SELECT``,
    ``WITH ... SELECT``, ``SHOW``) or a ``select(...)`` construct is skipped. A statement built at run time (an
    f-string that starts with a variable, a parameter) cannot be read, so it still counts.

    With *own_files* no other file is read: a function imported from this repository counts as an effect, and the files that may define it are put there.
    """
    if tree is None:
        tree = _tree(path)
        if tree is None:
            return set()
    if _spelled_in_code(tree).isdisjoint(effects):
        return set()
    performed = _Performed(tree, path, effects, repo_root, own_files)
    return {effect for node in nodes_of(tree, ast.Call) for effect in performed.of(node)}


def _owns_its_connection(tree: ast.Module) -> bool:
    """True when the MODULE opens its own database rather than being handed one.

    This is a structural fact about the code, and it decides what evidence is even possible. A
    module that takes `conn` as a parameter can be handed a mock, and a test that does not assert on
    that mock is the case this whole check exists for. A module that calls
    `sqlite3.connect(db_path or DB_PATH)` itself offers no such seam: a test either patches the
    driver -- and is then mocking, which is visible -- or runs the real thing against a temp file.

    So for a self-connecting module, "no test inspects a mock" does not mean "nothing checks the
    effect". It usually means the tests read the rows back through the module's own reader, which is
    better evidence and is invisible here. Measured on autopsia: `loinc_ru` installs into a temp
    SQLite and asserts through `display_ru()`, the production read path, and was still reported.

    The escape hatch stays honest: a test that REPLACES the driver, or the driver's connect, is mocking after all
    (`SuiteFile.replaces_the_driver`), and does not credit the module.
    """
    aliases = ImportAliases.from_tree(tree)
    return any(opens_a_database(call, aliases) for call in nodes_of(tree, ast.Call))


def _spells(path: Path, words: "Iterable[str]") -> bool:
    """Whether the file's text holds one of *words*, a necessary condition for a name in its tree that spares the look at the tree."""
    try:
        text = read_source(path)
    except SourceError as exc:
        logger.debug("could not read source for a prefilter: %s", type(exc).__name__)
        return True  # unreadable here: let the tree decide, as before
    return any(word in text for word in words)


def _pytest_collects(path: Path, tree: Optional[ast.Module] = None) -> bool:
    """Whether pytest collects *path*: ``test_*.py``, and ``*_test.py`` when it holds a test. Programs carry the second name too (``bench/floor_test.py``)."""
    if path.name.startswith("test_") or not path.name.endswith("_test.py"):
        return path.name.startswith("test_")
    tree = tree if tree is not None else _tree(path)
    return tree is None or any(node.name.startswith("test") for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef))


#: An inspection is an attribute named ``assert_*`` or one of the records of a mock.
_LOOKS = ("assert_", *BEFORE_ANY_CALL)


def _helpers(repo_root: Path, effects: Sequence[str], parse: _Parser) -> Helpers:
    """What the modules that are no tests look at for the tests that call them, and which of their functions open a real database.

    A suite that grows past a handful of effect tests extracts its session doubles and its statement
    accessors into a shared module -- `duplicate_function_body` and every reviewer ask for exactly
    that. The extraction moves `session.execute.await_args_list` out of the test file, and matching
    only the test's own attribute chains then reports the module as uninspected: the check would
    punish the refactor it should reward, and the punishment arrives a week later when someone
    "fixes" the report by inlining the helper back.

    So the helpers are resolved: a test that CALLS one inspects whatever it inspects. Scoped
    to the repository's own files, so an unrelated third-party function of the same name cannot
    silently satisfy the check. A `db_session` may be defined in the root conftest and used three packages down, so every conftest is read.

    The test files are parsed here too: build_import_map drops a test it cannot parse
    without a word (no imports, no edge), so a broken test would vanish from the map instead of failing.
    """
    files: "list[tuple[Path, str, bool]]" = []
    for path in _py_files(repo_root):
        tree = parse(path)
        if tree is None or _pytest_collects(path, tree):
            continue
        rel = relative_posix(path, repo_root)
        # an inspection is an attribute named assert_* or one of the records: a module whose text has neither has no helper (3,974 of mlframe's 3,983)
        if is_test_path(rel) or _spells(path, _LOOKS):
            files.append((path, rel, is_test_path(rel)))
    return _looked_through(files, effects, parse)


def _looked_through(files: "Sequence[tuple[Path, str, bool]]", effects: Sequence[str], parse: _Parser) -> Helpers:
    helpers = Helpers()
    known = -1
    while known != helpers.facts():  # a conftest.py may call a helper of a file that comes after it
        known = helpers.facts()
        for path, rel, beside_tests in files:
            tree = parse(path)
            if tree is not None:
                helpers.look(tree, rel, effects, beside_tests=beside_tests)
    return helpers


def _py_files(root: Path) -> "list[Path]":
    """Every ``.py`` under *root*, with skipped directories never entered (``_core.iter_files``: git's listing inside a
    work tree, a pruned walk outside one).

    ``.claude`` earns its place in ``DEFAULT_EXCLUDE`` the hard way. Claude Code puts agent worktrees under ``.claude/worktrees/``, and a
    worktree is a FULL SECOND CHECKOUT of the repository. On mlframe, five of them made 56,500 of the tree's 62,765 ``.py`` files copies: the
    scan walked the repository six times over, took more than the 900s test timeout, and read as a hang rather than as a directory that should
    never have been entered. ``.tox`` and ``site-packages`` are the same mistake wearing different names.
    """
    return iter_files(root, ("*.py",), exclude=DEFAULT_EXCLUDE)


_ImportRecord = tuple[int, Optional[str], tuple[str, ...]]


def _import_records(path: Path) -> list[_ImportRecord]:
    tree = _tree(path)
    return [] if tree is None else _records_in(tree)


def _records_in(tree: ast.Module) -> list[_ImportRecord]:
    """``(level, module, names)`` per import statement; ``ast.Import`` gives level 0, module None."""
    records: list[_ImportRecord] = []
    for node in import_statements(tree):  # statement blocks only: a graph of imports does not need the whole per-type node index of every module
        if isinstance(node, ast.Import):
            records.append((0, None, tuple(alias.name for alias in node.names)))
        elif isinstance(node, ast.ImportFrom):
            records.append((node.level, node.module, tuple(alias.name for alias in node.names if alias.name != "*")))
    return records


def _names_from_records(records: Sequence[_ImportRecord], package: Optional[str] = None) -> set[str]:
    """Every dotted name the import statements bring in, in both forms.

    `from pipeline import replay` names a MODULE when the submodule exists, so `pipeline.replay` is
    emitted alongside `pipeline` and the caller resolves both against the real file set. A relative import
    (`from . import writer`) is resolved against *package*, the importing module's package; without it, it is skipped.
    """
    names: set[str] = set()
    for level, module, imported in records:
        if module is None and level == 0:
            names.update(imported)
            continue
        base = resolve_relative(module, level, package) if level else module
        if not base:
            continue
        names.add(base)
        names.update(f"{base}.{name}" for name in imported)
    return names


def _detect_layout(repo_root: Path, package_name: str, src_dir: str) -> tuple[str, str]:
    """``(package_name, src_dir)`` with whatever the caller left empty detected from the tree."""
    # A repository that IS a package -- `dashboard/__init__.py` at its root, tests importing
    # `from dashboard import data` -- maps its files as bare `data.py` while every test names
    # `dashboard.data`, so almost nothing matches. Measured on one: 2 modules resolved out of 250
    # files, and the check reported it clean. Same silent-empty-map failure as the src layout below,
    # through a different door.
    if not package_name and (repo_root / "__init__.py").is_file():
        package_name = repo_root.name
    if not src_dir and (repo_root / "src").is_dir():
        packages = [d for d in (repo_root / "src").iterdir() if d.is_dir() and (d / "__init__.py").is_file() and not d.name.startswith((".", "_"))]
        if packages:
            src_dir = "src"
        if len(packages) == 1:
            package_name = package_name or packages[0].name
    return package_name, src_dir


def _dotted_module_name(rel: str) -> str:
    """The dotted name of a ``.py`` file at *rel* below the repository."""
    parts = rel[: -len(".py")].split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _modules_by_name(sources: Mapping[Path, str], package_name: str, src_dir: str) -> dict[str, Path]:
    by_module: dict[str, Path] = {}
    for path, rel in sources.items():
        flat = _dotted_module_name(rel)
        by_module[flat] = path
        if package_name:
            by_module[f"{package_name}.{flat}" if flat else package_name] = path
        if src_dir and flat.startswith(f"{src_dir}."):
            by_module[flat[len(src_dir) + 1 :]] = path
    return by_module


class _ImportMap(dict[str, list[str]]):
    """``{module: [tests that import it]}``, and beside it the modules that no test reaches: a plain dict of the same edges says nothing about them."""

    unreached: "tuple[str, ...]" = ()


def build_import_map(repo_root: Path, *, package_name: str = "", src_dir: str = "") -> dict[str, list[str]]:
    """``{module path: [test paths importing it]}``, both relative to *repo_root*.

    Import edges rather than measured coverage, and deliberately so. Coverage attributes an executed
    line to the test that was running, but a module's top level runs during COLLECTION, so a test that
    imports a module and reads its constants executes none of its lines and would not appear. For
    "does any test even look at this module", the import edge is the honest relation.

    The modules that no test reaches are no entries. They stand in the attribute ``unreached`` of the result, and :func:`find_unasserted_effects` judges them
    as well; ``dict(build_import_map(root))``, or a dict built from some of the entries, leaves them out.

    One level of transitivity through the project's own modules, so a test importing ``pipeline`` is
    credited with ``pipeline/replay.py`` as well; relative imports inside the package count as edges.
    *package_name* covers repositories whose tests import themselves as a package (``from dashboard import data``);
    *src_dir* covers a src layout, where the file at ``src/pkg/x.py`` is imported as ``pkg.x``.

    Both are DETECTED when not given, because forgetting them is silent and total. A src-layout repo
    passed ``build_import_map(root)`` and got an empty map: no module resolved, so no module could be
    reported, so the check passed having examined nothing. That is the failure mode the check itself
    exists to prevent, and it was reported as a clean result on a repository with seven real
    findings. Detection makes the default correct; an explicit argument still wins. A src directory holding several
    packages maps every one of them.
    """
    seen = _seen_in_a_pass(repo_root, DEFAULT_EFFECTS)
    with _collection_paused():  # every module a test reaches is parsed and kept: the collector would only walk the trees just built (as scan_python and the code audit do)
        return _import_map(repo_root, package_name, src_dir, seen)


def _root_package(repo_root: Path, package_name: str) -> "tuple[str, ...]":
    """What the dotted names of all files begin with: the name of the package when *repo_root* is one itself."""
    return (package_name,) if (repo_root / "__init__.py").is_file() else ()


def _package_of_test(test: Path, repo_root: Path, root_package: "tuple[str, ...]") -> str:
    """The package of a test file, which its relative imports start from: ``pkg.tests`` for ``pkg/tests/test_store.py``."""
    return ".".join([*root_package, *test.parent.relative_to(repo_root).parts])


def _import_map(repo_root: Path, package_name: str, src_dir: str, seen: "Optional[_Seen]" = None) -> _ImportMap:
    """*seen* is what a walk over the repository already read from its files; without it they are read here, as far as a test reaches them."""
    package_name, src_dir = _detect_layout(repo_root, package_name, src_dir)
    files = _py_files(repo_root) if seen is None else seen.files
    # the text of each file below the repository, once: ``relative_to`` takes 40 us, and every file is asked for its place several times
    rels = {path: relative_posix(path, repo_root) for path in files}
    sources = [path for path, rel in rels.items() if "tests" not in rel.split("/")]
    tests = [p for p in files if (_pytest_collects(p) if seen is None else p in seen.collected)]
    by_module = _modules_by_name({path: rels[path] for path in sources}, package_name, src_dir)

    records: "MutableMapping[Path, list[_ImportRecord]]" = {} if seen is None else seen.records

    def records_of(path: Path) -> list[_ImportRecord]:
        if path not in records:
            records[path] = _import_records(path)
        return records[path]

    def package_of(name: str, path: Path) -> str:
        return name if path.stem == "__init__" else name.rpartition(".")[0]

    own_edges: dict[str, set[str]] = {}

    def own_edges_of(name: str) -> set[str]:
        """The modules *name* imports, computed (and its file parsed) the first time a test reaches it, not for every module of the tree."""
        found = own_edges.get(name)
        if found is None:
            path = by_module[name]
            found = own_edges[name] = {i for i in _names_from_records(records_of(path), package_of(name, path)) if i in by_module}
        return found

    hits: dict[str, set[str]] = {}
    root_package = _root_package(repo_root, package_name)
    place_of = {name: rels[path] for name, path in by_module.items()}
    for test in tests:
        package = ".".join([*root_package, *rels[test].split("/")[:-1]])
        reached = {i for i in _names_from_records(records_of(test), package) if i in by_module}
        reached |= {n for m in list(reached) for n in own_edges_of(m)}
        test_rel = rels[test]
        for name in reached:
            hits.setdefault(place_of[name], set()).add(test_rel)
    import_map = _ImportMap({source: sorted(found) for source, found in sorted(hits.items())})
    collected = set(tests)
    import_map.unreached = tuple(rels[p] for p in sources if p not in collected and rels[p] not in hits and _is_production(rels[p]))
    return import_map


def _is_production(rel: str) -> bool:
    """Whether a file that pytest does not collect is code of the repository: not a ``conftest.py``, and not a helper below ``test/``."""
    return rel.endswith("_test.py") or not is_test_path(rel)


def _module_dotted_names(module: str, repo_root: Path) -> set[str]:
    """The dotted names a test may import *module* (a repo-relative path) by: flat, src-stripped, package-prefixed."""
    parts = list(Path(module).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    names = {".".join(parts)} if parts else set()
    if len(parts) > 1 and parts[0] == "src":
        names.add(".".join(parts[1:]))
    names.add(".".join([repo_root.name, *parts]))
    return {n for n in names if n}


def _run_for_real_by_a_test(module_tree: ast.Module, module_names: Collection[str], suites: "Iterable[SuiteFile]") -> bool:
    """True when the module opens its own connection and an importing test runs it without replacing the driver.

    A module that opens its own connection offers no seam to hand a mock through, so a test
    either replaces the driver -- visibly -- or runs the real thing. One importing test that
    does neither, and actually CALLS into the module, is running it, and the assertion it makes will be
    about the ROWS, through the module's own reader. See `_owns_its_connection`.
    """
    return _owns_its_connection(module_tree) and any(suite.runs_for_real(module_names) for suite in suites)


def find_unasserted_effects(
    repo_root: Path,
    import_map: Mapping[str, Sequence[str]],
    *,
    effects: Sequence[str] = DEFAULT_EFFECTS,
    allow_unparsed: bool = False,
) -> dict[str, str]:
    """``{"<module>::<effect>": description}`` for effects no importing test inspects. An unparsable file is reported
    as ``<rel>::<unparsable>`` unless *allow_unparsed*, which leaves it out.

    *import_map* is ``{module path: [test paths that import it]}``, both relative to *repo_root*. The
    importing tests are the right population rather than all tests: a suite-wide "somebody somewhere
    asserts on commit" would be satisfied by one unrelated test and would gate nothing. The modules that no test imports are judged with it when the map is the
    one that :func:`build_import_map` returned. A module, test or conftest under
    *repo_root* that cannot be parsed is reported as ``"<path>::<unparsable>"``, whether or not the map names it:
    nothing about it can be vouched for. A module of the map that does not exist below *repo_root* is reported as ``"<path>::<missing>"``.
    """
    seen = _seen_in_a_pass(repo_root, effects)
    with _collection_paused():  # the modules and tests are parsed once and kept (a cached tree is acyclic): the collector would only walk the trees just built
        return _unasserted_effects(repo_root, import_map, effects, allow_unparsed, seen)


def _suite_reader(repo_root: Path, effects: Sequence[str], parse: _Parser, known: Optional[Known] = None) -> "Callable[[str], Optional[SuiteFile]]":
    """Reads the test file at a repo-relative path, once; ``None`` for one that is not there or cannot be parsed."""
    helpers = _helpers(repo_root, effects, parse) if known is None else add_to(Helpers(), known)
    suites: "dict[str, Optional[SuiteFile]]" = {}
    root_package = _root_package(repo_root, repo_root.name)

    def suite_of(test: str) -> Optional[SuiteFile]:
        if test not in suites:
            path = repo_root / test
            tree = parse(path) if path.is_file() else None
            suites[test] = None if tree is None else SuiteFile(tree, effects, helpers, _package_of_test(path, repo_root, root_package) or None)
        return suites[test]

    return suite_of


def _unasserted_effects(
    repo_root: Path, import_map: Mapping[str, Sequence[str]], effects: Sequence[str], allow_unparsed: bool, seen: "Optional[_Seen]" = None
) -> dict[str, str]:
    unreached = getattr(import_map, "unreached", ())
    if seen is None:
        modules: "dict[str, Sequence[str]]" = {**{module: () for module in unreached if _spells(repo_root / module, effects)}, **import_map}
        return _problems(repo_root, tuple(sorted(modules.items())), effects, allow_unparsed)
    # the walk judged every module: only those with an effect, and the tests that import them, are read again, and that only when one of them has changed
    there = {relative_posix(path, repo_root): path for path in seen.files}
    modules = {module: () for module in unreached if module in seen.effectful}
    modules.update((module, tuple(tests)) for module, tests in import_map.items() if module in seen.effectful or module not in there)
    judged, wanted, broken = tuple(sorted(modules.items())), tuple(effects), tuple(sorted(seen.unparsed.items()))
    helpers = helpers_of(seen.helper_files, wanted, repo_root) if judged else Known()
    read = dict.fromkeys(there[rel] for module, tests in judged for rel in (module, *tests) if rel in there)
    read.update(dict.fromkeys(file for module, files in seen.own_files if module in modules for file in files))
    return remembered_over(list(read), lambda: _problems(repo_root, judged, wanted, allow_unparsed, helpers, broken), repo_root)


def _problems(
    repo_root: Path,
    modules: "Sequence[tuple[str, Sequence[str]]]",
    effects: Sequence[str],
    allow_unparsed: bool,
    helpers: Optional[Known] = None,
    unparsed: "Iterable[tuple[str, str]]" = (),
) -> dict[str, str]:
    """What is wrong with *modules*, each with the tests that import it. *helpers* and *unparsed* are what a walk over the repository found."""
    parse = _Parser(repo_root)
    parse.unparsed.update(unparsed)
    suite_of = _suite_reader(repo_root, effects, parse, helpers)
    problems: dict[str, str] = {}

    for module, tests in modules:
        module_path = repo_root / module
        if not module_path.is_file():
            problems[f"{module}::<missing>"] = f"{module} is in the import map and is no file below {repo_root}, so nothing about it was checked"
            continue
        module_tree = parse(module_path)
        performed = _performs(module_path, effects, repo_root=repo_root, tree=module_tree) if module_tree is not None else set()
        if module_tree is None or not performed:
            continue
        module_names = _module_dotted_names(module, repo_root)
        suites = [suite for suite in map(suite_of, tests) if suite is not None]
        if _run_for_real_by_a_test(module_tree, module_names, suites):
            continue
        for effect in sorted(performed):
            if not any(effect in suite.inspected or suite.runs_on_a_database(module_names) for suite in suites):
                problems[f"{module}::{effect}"] = f"{module} calls `{effect}(...)` and {_nobody_looks(tests)}, so deleting it would not fail a single one"
    for rel, why in sorted(parse.unparsed.items()):
        if allow_unparsed:
            break
        problems[f"{rel}::<unparsable>"] = f"{rel} could not be parsed ({why}), so its effects and inspections are unknown"
    return problems


def _nobody_looks(tests: Sequence[str]) -> str:
    return f"none of its {len(tests)} importing test(s) ever inspects that call" if tests else "no test imports it"


def assert_effects_are_asserted(
    repo_root: Path,
    import_map: Mapping[str, Sequence[str]],
    accepted: Iterable[str] = (),
    *,
    effects: Sequence[str] = DEFAULT_EFFECTS,
    min_modules: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on an unasserted effect that is not already accepted. Ratchet, not a gate.

    *accepted* is the baseline: what was already true when the check was wired. Existing debt does not
    block a commit, a NEW unasserted effect does, and the set can only shrink: an accepted entry that is no longer
    found fails until it is removed. An *import_map* with fewer than *min_modules* modules fails too -- an empty map
    means nothing was examined, not that everything is inspected.
    """
    _check_floor(import_map, min_modules)
    _fail_on_new(find_unasserted_effects(repo_root, import_map, effects=effects, allow_unparsed=allow_unparsed), accepted)


def _check_floor(import_map: Mapping[str, Sequence[str]], min_modules: int) -> None:
    import pytest

    if len(import_map) < min_modules:
        pytest.fail(
            f"the import map holds {len(import_map)} module(s), expected at least {min_modules}; check the repo root and layout passed to build_import_map"
        )


def _fail_on_new(found: Mapping[str, str], accepted: Iterable[str]) -> None:
    import pytest

    accepted = set(accepted)
    new = {key: why for key, why in found.items() if key not in accepted}
    stale = sorted(accepted - set(found))
    messages: list[str] = []
    if new:
        messages.append(
            f"{len(new)} effect(s) performed but inspected by no importing test:\n  " + "\n  ".join(f"{key}: {why}" for key, why in sorted(new.items()))
        )
    if stale:
        messages.append(f"{len(stale)} accepted {entries_word(len(stale))} no longer found -- remove them so the list keeps shrinking:\n  " + "\n  ".join(stale))
    if messages:
        pytest.fail("\n".join(messages))


@dataclass
class _Seen:
    """What one walk over a repository keeps of its files for :func:`assert_repo_effects_are_asserted`: no tree and no source."""

    files: "list[Path]" = field(default_factory=list)
    collected: "set[Path]" = field(default_factory=set)
    records: "MutableMapping[Path, list[_ImportRecord]]" = field(default_factory=LateDict)
    #: The modules, relative to the repository, that perform an effect, or call a function of its name that they import from the repository.
    effectful: "set[str]" = field(default_factory=set)
    #: Such a module and the files that may define the function.
    own_files: "list[tuple[str, tuple[Path, ...]]]" = field(default_factory=list)
    helper_files: "list[Told]" = field(default_factory=list)
    unparsed: "dict[str, str]" = field(default_factory=dict)


def _repo_check(
    repo_root: Path,
    accepted: Iterable[str] = (),
    *,
    package_name: str = "",
    src_dir: str = "",
    effects: Sequence[str] = DEFAULT_EFFECTS,
    min_modules: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    repo_root = Path(repo_root)

    def judge(seen: _Seen) -> int:
        import_map = _import_map(repo_root, package_name, src_dir, seen)
        _check_floor(import_map, min_modules)
        _fail_on_new(_unasserted_effects(repo_root, import_map, effects, allow_unparsed, seen), accepted)
        return len(import_map)

    return _look_check(repo_root, effects).then(judge)


def _seen_in_a_pass(repo_root: Path, effects: Sequence[str]) -> "Optional[_Seen]":
    """What the files of the repository say, which are remembered for the next run. None where they are not, for a call by itself: that reads only what a test reaches."""
    if not (in_step() or cache_enabled()):
        return None
    effects = tuple(effects)
    return once_in_step(("effect_assertion_parity.seen", os.fspath(repo_root), effects), lambda: cast(_Seen, run_check(_look_check(Path(repo_root), effects))))


def _look_check(repo_root: Path, effects: Sequence[str]) -> FileCheck:
    files = _py_files(repo_root)
    seen = _Seen()  # it gets the list at the end: a visit that holds the names of all files is another one as soon as there is a new file
    effects = tuple(effects)

    def visit(parsed: ParsedFile) -> None:
        path, tree, rel = parsed.path, parsed.tree, relative_posix(parsed.path, repo_root)
        seen.records[path] = _records_in(tree)
        if _pytest_collects(path, tree):
            seen.collected.add(path)
        elif is_test_path(rel) or any(word in parsed.source for word in _LOOKS):
            seen.helper_files.append(told_by(path, rel, tree, parsed.words, effects, beside_tests=is_test_path(rel)))
        own_files: "set[Path]" = set()
        if not parsed.words.isdisjoint(effects) and _performs(path, effects, repo_root=repo_root, tree=tree, own_files=own_files):
            seen.effectful.add(rel)
            if own_files:
                seen.own_files.append((rel, tuple(sorted(own_files))))

    def finish(scan: ScanResult) -> _Seen:
        for bad in scan.unparsed:
            path = Path(bad.path)
            seen.records[path] = []
            seen.unparsed[relative_posix(path, repo_root)] = f"{bad.kind} at line {bad.line or 1}: {bad.message}"
            if _pytest_collects(path):
                seen.collected.add(path)
        seen.files = files
        position = {path: number for number, path in enumerate(files)}
        seen.helper_files.sort(key=lambda helper: position[helper.path])  # the listing order, whatever order the walk took
        return seen

    return FileCheck(files, visit, finish, rel_root=repo_root, min_files=0)


@checked_per_file(_repo_check, weight=4)
def assert_repo_effects_are_asserted(
    repo_root: Path,
    accepted: Iterable[str] = (),
    *,
    package_name: str = "",
    src_dir: str = "",
    effects: Sequence[str] = DEFAULT_EFFECTS,
    min_modules: int = 1,
    allow_unparsed: bool = False,
) -> int:
    """:func:`build_import_map` and :func:`assert_effects_are_asserted` in one walk that keeps no tree; returns the number of modules in the map.

    Beside the walk only the modules that perform an effect, the tests that import them and the helpers of the suite are read again.
    """
    return run_check(
        _repo_check(repo_root, accepted, package_name=package_name, src_dir=src_dir, effects=effects, min_modules=min_modules, allow_unparsed=allow_unparsed)
    )
