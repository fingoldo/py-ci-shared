"""Which imports run when a Python file is loaded, for the gates that compare them with the packages an environment has.

An import can stand behind a guard: ``try``/``except ImportError``, an availability flag, ``find_spec``, a test of the Python version or the platform,
``TYPE_CHECKING``, ``importorskip``. Whether it runs is then a question about an environment, so :func:`read_module` reads a file once and each import
answers :attr:`ModuleImport.when` for any :class:`Env`:

* ``RUNS``: the file does not load there without the package;
* ``COVERED``: a failure of the import is handled, or nobody can tell whether it runs;
* ``DEAD``: the import does not run there.

Read is what runs on load: the module level with its ``if``, ``try``, ``with``, loops, ``match`` and class bodies, ``import_module`` and ``__import__`` with
a literal name, and in a file that pytest loads the session hooks and ``pytest_plugins``. A flag can be set in the file, by a function of the file, or in
another file of the repository.

Not read: a function that the module calls while it loads, and what ``from x import *`` brings in.
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import functools
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional, Union

from ._core import walk as shared_walk
from ._core.ast_try import TRY_NODES
from ._core.markers import has_marker, own_lines
from ._core.shared_helpers import assigned_names
from ._core.source import text_lines
from ._ci_markers import Version
from ._core.vocabulary import BROAD_EXCEPTIONS, IMPORT_ERRORS

DEAD, COVERED, RUNS = 0, 1, 2
_SAME, _OTHER = (ast.Is, ast.Eq), (ast.IsNot, ast.NotEq)
ALLOW = "optional-import-ok"

Level = Callable[["Env"], int]

_CATCHES_A_FAILED_IMPORT = IMPORT_ERRORS | BROAD_EXCEPTIONS
#: pytest hooks that run on every session before or during collection: an import inside one fails the whole run.
SESSION_HOOKS = frozenset(
    {
        "pytest_addhooks",
        "pytest_addoption",
        "pytest_cmdline_main",
        "pytest_cmdline_parse",
        "pytest_cmdline_preparse",
        "pytest_collect_directory",
        "pytest_collect_file",
        "pytest_collection",
        "pytest_collection_finish",
        "pytest_collection_modifyitems",
        "pytest_configure",
        "pytest_ignore_collect",
        "pytest_load_initial_conftests",
        "pytest_plugin_registered",
        "pytest_pycollect_makemodule",
        "pytest_report_header",
        "pytest_sessionstart",
    }
)
#: Plugins that pytest brings itself: ``pytest_plugins = ["pytester"]`` loads ``_pytest.pytester``.
_OWN_PLUGINS = frozenset(
    (
        "assertion cacheprovider capture debugging doctest faulthandler fixtures freeze_support helpconfig junitxml legacypath logging main mark monkeypatch"
        " nose pastebin pytester pytester_assertions python python_path recwarn reports runner setuponly setupplan skipping stepwise subtests terminal terminalprogress"
        " threadexception tmpdir unittest unraisableexception warnings"
    ).split()
)
#: The names by which a conftest leaves files out, paths by the first one and patterns by the second.
LEAVES_OUT = ("collect_ignore", "collect_ignore_glob")
#: Texts without which a file neither imports by a call nor replaces a module.
_BY_CALL = ("importorskip", "import_module", "__import__", "sys.modules")


def plugin_module(name: str) -> str:
    """The module that pytest imports for a plugin that ``-p`` or ``pytest_plugins`` names."""
    return f"_pytest.{name}" if name in _OWN_PLUGINS else name


def always(_: "Env") -> int:
    return RUNS


class ModuleImport(NamedTuple):
    """One import that runs on load: ``from ..a import b, c`` is ``(line, "a", 2, ("b", "c"))``."""

    line: int
    module: str
    level: int = 0
    names: tuple[str, ...] = ()
    when: Level = always
    marked: bool = False  # the statement carries ``# optional-import-ok: <reason>``


def _nobody_knows(_path: Path, _imp: ModuleImport) -> Optional[bool]:
    return None


@dataclass(frozen=True)
class Env:
    """What is known about the interpreter that loads a file."""

    python: Version = None
    system: Optional[str] = None  # as ``sys.platform`` has it: "linux", "win32", "darwin"
    #: Can this import, written in this file, be served there? None when nobody can tell.
    has: Callable[[Path, ModuleImport], Optional[bool]] = _nobody_knows
    main: bool = False  # the file is the one that is started
    #: False when the question is not one environment but whether the code has a guard for anybody: a handler that ends with an install hint is one then.
    exact: bool = True


# ---------------------------------------------------------------------------------------------------------------------------------------------
# conditions
# ---------------------------------------------------------------------------------------------------------------------------------------------


class Condition:
    """A condition in the code: the level of the branch that runs when it holds, and of the one that runs when it fails."""

    def holds(self, env: Env) -> int:
        raise NotImplementedError

    def fails(self, env: Env) -> int:
        raise NotImplementedError

    def asks(self) -> bool:
        """Is it about a package being there?"""
        return False


class _Fixed(Condition):
    """A condition that is worth the same everywhere."""

    def __init__(self, holds: int, fails: int, asks: bool = False) -> None:
        self._levels = (holds, fails)
        self._asks = asks

    def holds(self, _: Env) -> int:
        return self._levels[0]

    def fails(self, _: Env) -> int:
        return self._levels[1]

    def asks(self) -> bool:
        return self._asks


TRUE = _Fixed(RUNS, DEAD)
FALSE = _Fixed(DEAD, RUNS)
EITHER = _Fixed(RUNS, RUNS)  # only the running program knows, so both branches have to load
UNCLEAR = _Fixed(COVERED, COVERED, asks=True)  # a value that a package decides, nobody can tell how
_PROBES = _Fixed(COVERED, RUNS, asks=True)  # an expression that holds a probe: its branch is written for the package


class _Known(Condition):
    """A condition that the interpreter decides: its version, its platform, whether the file is the one that is started."""

    def __init__(self, truth: Callable[[Env], Optional[bool]]) -> None:
        self._truth = truth

    def holds(self, env: Env) -> int:
        return DEAD if self._truth(env) is False else RUNS

    def fails(self, env: Env) -> int:
        return DEAD if self._truth(env) is True else RUNS


class _There(Condition):
    """Every import of *wanted* that runs at all succeeds."""

    def __init__(self, path: Path, wanted: Sequence[ModuleImport]) -> None:
        self._path = path
        self._wanted = tuple(wanted)

    def _truth(self, env: Env) -> Optional[bool]:
        answers = [env.has(self._path, imp) for imp in self._wanted if imp.when(env) != DEAD]
        return False if False in answers else None if None in answers else True

    def holds(self, env: Env) -> int:
        return {True: RUNS, None: COVERED, False: DEAD}[self._truth(env)]

    def fails(self, env: Env) -> int:
        return {True: DEAD, None: COVERED, False: RUNS}[self._truth(env)]

    def asks(self) -> bool:
        return True


class _Not(Condition):
    def __init__(self, inner: Condition) -> None:
        self._inner = inner

    def holds(self, env: Env) -> int:
        return self._inner.fails(env)

    def fails(self, env: Env) -> int:
        return self._inner.holds(env)

    def asks(self) -> bool:
        return self._inner.asks()


class _All(Condition):
    def __init__(self, parts: Sequence[Condition]) -> None:
        self._parts = tuple(parts)

    def holds(self, env: Env) -> int:
        return min(part.holds(env) for part in self._parts)

    def fails(self, env: Env) -> int:
        return max(part.fails(env) for part in self._parts)

    def asks(self) -> bool:
        return any(part.asks() for part in self._parts)


def _any_of(parts: Sequence[Condition]) -> Condition:
    return _Not(_All([_Not(part) for part in parts]))


class _Chosen(Condition):
    """The truth of a value that is *then* where *test* holds, and *other* where it fails."""

    def __init__(self, test: Condition, then: Condition, other: Condition) -> None:
        self._parts = (test, then, other)

    def holds(self, env: Env) -> int:
        test, then, other = self._parts
        return max(min(test.holds(env), then.holds(env)), min(test.fails(env), other.holds(env)))

    def fails(self, env: Env) -> int:
        test, then, other = self._parts
        return max(min(test.holds(env), then.fails(env)), min(test.fails(env), other.fails(env)))

    def asks(self) -> bool:
        return any(part.asks() for part in self._parts)


class _Returned(Condition):
    """The truth of what a function returns: *returns* holds each ``return`` with the level it runs at."""

    def __init__(self, returns: Sequence[tuple[Level, Condition]]) -> None:
        self._returns = tuple(returns)

    def holds(self, env: Env) -> int:
        return max((min(level(env), value.holds(env)) for level, value in self._returns), default=COVERED)

    def fails(self, env: Env) -> int:
        return max((min(level(env), value.fails(env)) for level, value in self._returns), default=COVERED)

    def asks(self) -> bool:
        return True


class _Later(Condition):
    """A condition that is worked out when a question depends on it, because that may take reading another file: *otherwise* when nothing is found."""

    def __init__(self, find: Callable[[], Optional[Condition]], otherwise: Condition) -> None:
        self.find = find
        self.otherwise = otherwise
        self._found: Optional[Condition] = None

    def _test(self) -> Condition:
        if self._found is None:
            self._found = self.otherwise  # for a circle
            self._found = self.find() or self.otherwise
        return self._found

    def holds(self, env: Env) -> int:
        return self._test().holds(env)

    def fails(self, env: Env) -> int:
        return self._test().fails(env)

    def asks(self) -> bool:
        return self._test().asks()


def _least(*levels: Level) -> Level:
    return lambda env: min(level(env) for level in levels)


def _at_most_covered(level: Level) -> Level:
    return lambda env: min(level(env), COVERED)


def _covered_for_anybody(level: Level) -> Level:
    """A handler that ends with an install hint is a guard for a reader of the code, and no help for the job that dies in it."""
    return lambda env: level(env) if env.exact else min(level(env), COVERED)


def _quiet_end(_: Env) -> int:
    """What follows a skip, a ``return`` or ``sys.exit(0)`` does not run."""
    return DEAD


def _loud_end(_: Env) -> int:
    """What follows a ``raise`` or ``sys.exit("...")`` does not run, and the program has failed."""
    return DEAD


_ENDS = (_quiet_end, _loud_end)


def _rest(level: Level, kept: Level, end: Level) -> Level:
    """The level of what follows a branch that ended with *end*, where *kept* is the level of the way around that branch.

    After a loud end only what the interpreter decides takes the rest away: a file that stops because a package is missing does need the package."""
    if end is _quiet_end:
        return lambda env: min(level(env), kept(env)) if env.exact else level(env)
    return lambda env: DEAD if kept(dataclasses.replace(env, has=_nobody_knows)) == DEAD else level(env)


# ---------------------------------------------------------------------------------------------------------------------------------------------
# values that the interpreter decides
# ---------------------------------------------------------------------------------------------------------------------------------------------


class _Undecided(Exception):  # noqa: N818 - no error: the value is not known before the program runs
    """The value is not known in this environment."""


class _Running(tuple):  # type: ignore[type-arg]
    """``sys.version_info`` as far as it is known, the major and the minor number; the whole of it has five parts."""


Value = Callable[[Env], Any]
_OS_NAMES = {"win32": "nt", "linux": "posix", "darwin": "posix"}
_SYSTEM_NAMES = {"win32": "Windows", "linux": "Linux", "darwin": "Darwin"}


def _python(env: Env) -> _Running:
    if env.python is None:
        raise _Undecided
    return _Running(env.python)


def _of_system(names: Optional[dict[str, str]]) -> Value:
    def value(env: Env) -> str:
        if env.system is None or (names is not None and env.system not in names):
            raise _Undecided
        return env.system if names is None else names[env.system]

    return value


_NAMED_VALUES: dict[str, Value] = {
    "sys.version_info": _python,
    "sys.version_info.major": lambda env: _python(env)[0],
    "sys.version_info.minor": lambda env: _python(env)[1],
    "sys.platform": _of_system(None),
    "os.name": _of_system(_OS_NAMES),
    "platform.system()": _of_system(_SYSTEM_NAMES),
}
_VERSION_PROBE_METHODS = frozenset({"lower", "upper", "startswith", "endswith"})
_ORDERS: dict[type, Callable[[Any, Any], bool]] = {
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}


_TURNED: dict[type, type] = {ast.Lt: ast.Gt, ast.LtE: ast.GtE, ast.Gt: ast.Lt, ast.GtE: ast.LtE}


def _compared(left: Any, op: type, right: Any) -> bool:
    """``left op right`` for two known values."""
    if isinstance(right, _Running):
        left, op, right = right, _TURNED.get(op, op), left
    try:
        if isinstance(left, _Running) and isinstance(right, tuple) and left[: len(right)] == right[:2]:
            return _same_so_far(op, right[2:])
        return _ORDERS[op](left, right)
    except (KeyError, TypeError):
        raise _Undecided from None


def _same_so_far(op: type, micro: "tuple[Any, ...]") -> bool:
    """``sys.version_info op bound`` when the bound begins with the known version: the running one is longer, so it is greater unless *micro* tells."""
    if any(micro) or (micro and op not in (ast.GtE, ast.Lt)):
        raise _Undecided
    return op in (ast.Gt, ast.GtE, ast.NotEq)


# ---------------------------------------------------------------------------------------------------------------------------------------------
# the reader
# ---------------------------------------------------------------------------------------------------------------------------------------------

#: The reader of the module that ``(file, level, dotted name)`` names in the repository, or None.
Foreign = Callable[[Path, int, str], "Optional[ModuleReader]"]


def _no_other_file(_path: Path, _level: int, _module: str) -> "Optional[ModuleReader]":
    return None


class _Bound(NamedTuple):
    """What a name of the module holds besides being true or false."""

    origin: str = ""  # what it was imported from, ".a.b" for a relative import
    value: Optional[Value] = None  # a constant, the version or the platform
    texts: tuple[str, ...] = ()  # the strings it can be
    catches: bool = False  # an exception class, or a tuple of them, that a missing package raises


class ModuleReader:
    """Reads the statements of one file in order, keeping what each name of the module is worth as a condition."""

    def __init__(self, path: Path, source: str, foreign: Foreign = _no_other_file, *, pytest_file: bool = False) -> None:
        self.path = path
        self.imports: list[ModuleImport] = []
        self.stubs: set[str] = set()  # top-level names that the file puts into sys.modules by itself
        self.left_out: list[tuple[str, Optional[list[str]], Level]] = []  # what a conftest puts into each of LEAVES_OUT, None: a computed value
        self.names: dict[str, Condition] = {}
        self.functions: dict[str, Union[ast.FunctionDef, ast.AsyncFunctionDef]] = {}
        self._foreign = foreign
        self.end: Level = always  # whether what follows the last statement runs: not in a file that a skip ends
        self._pytest_file = pytest_file
        self._lines = text_lines(source)
        self._calls = any(text in source for text in _BY_CALL)
        self._bound: dict[str, _Bound] = {}
        self._vouched: set[str] = set()  # names that importorskip or a stub answers for from here on
        self._open: list[list[ModuleImport]] = []  # what the ``try`` bodies around the present statement import
        self._handled: list[Callable[[Level], Level]] = []  # what the handler of each of them makes of a failing import
        self._unknown: Condition = EITHER
        self._returns: list[tuple[Level, Condition]] = []
        self._depth = 0

    # -- statements ---------------------------------------------------------------------------------------------------------------------------

    def block(self, body: Sequence[ast.stmt], level: Level) -> Level:
        """Read *body*, which runs at *level*. The result is the level of what follows it, one of ``_ENDS`` when nothing does."""
        for node in body:
            level = self._statement(node, level)
        return level

    def _statement(self, node: ast.stmt, level: Level) -> Level:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            self._import(node, level)
        elif isinstance(node, ast.If):
            return self._if(node, level)
        elif isinstance(node, TRY_NODES):
            return self._try(node, level)  # type: ignore[arg-type]
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            return self._with(node, level)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            self._definition(node, level)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            return self._loop(node, level)
        elif type(node).__name__ == "Match":  # Python 3.10
            for case in node.cases:  # type: ignore[attr-defined]
                self._aside(case.body, level)
        else:
            return self._simple(node, level)
        return level

    def _import(self, node: Union[ast.Import, ast.ImportFrom], level: Level) -> None:
        marked = has_marker(self._lines, ALLOW, *own_lines(node))
        if isinstance(node, ast.Import):
            for alias in node.names:
                self._record(ModuleImport(node.lineno, alias.name, 0, (), level, marked))
                top = alias.name.split(".")[0]
                self._bind(alias.asname or top, TRUE, alias.name if alias.asname else top)
            return
        self._record(ModuleImport(node.lineno, node.module or "", node.level, tuple(a.name for a in node.names), level, marked))
        base = "." * node.level + (f"{node.module}." if node.module else "")
        for alias in node.names:
            if alias.name != "*":
                # a flag of another file of the repository, else an object, which is true
                self._bind(alias.asname or alias.name, _Later(functools.partial(_flag_elsewhere, self.path, self._foreign, base + alias.name), TRUE), base + alias.name)

    def _record(self, imp: ModuleImport) -> None:
        when = imp.when
        for handled in reversed(self._handled):
            when = handled(when)
        if not imp.level and imp.module.split(".")[0] in self._vouched:
            when = _at_most_covered(when)
        imp = imp._replace(when=when)
        self.imports.append(imp)
        if self._open:
            self._open[-1].append(imp)

    def _bind(self, name: str, test: Condition, origin: str = "", value: Optional[ast.expr] = None) -> None:
        bound = _Bound(origin) if value is None else _Bound("", self._value(value), tuple(self.texts(value)), self._catches(value))
        self.names[name] = test
        self._bound[name] = bound

    @contextlib.contextmanager
    def _scope(self) -> Iterator[None]:
        """What is bound inside a class or a function stays there."""
        kept = (self.names, self._bound)
        self.names, self._bound = dict(self.names), dict(self._bound)
        try:
            yield
        finally:
            self.names, self._bound = kept

    def _if(self, node: ast.If, level: Level) -> Level:
        test = self.test(node.test)
        inside, beside = _least(level, test.holds), _least(level, test.fails)
        before = dict(self.names)
        then = self.block(node.body, inside)
        done, self.names = self.names, before
        other = self.block(node.orelse, beside)
        if other in _ENDS and then not in _ENDS:
            self.names = done
        elif then not in _ENDS:
            self.names = _merged(test, done, self.names)
        if then is inside and other is beside:
            return level
        if then in _ENDS:
            return then if other in _ENDS else _rest(level, beside, then)
        return _rest(level, inside, other) if other in _ENDS else lambda env: max(then(env), other(env))

    def _try(self, node: ast.Try, level: Level) -> Level:
        missing = next((handler for handler in node.handlers if self._catches(handler.type)), None)
        if missing is None:
            after = self.block(node.body, level)
        else:
            after = self._guarded(node, missing, level)
        for handler in node.handlers:
            if handler is not missing:
                self._aside(handler.body, level)
        if missing is None:
            after = self.block(node.orelse, after)
        self.block(node.finalbody, level)
        return after

    def _guarded(self, node: ast.Try, missing: ast.ExceptHandler, level: Level) -> Level:
        """A ``try`` whose handler *missing* gets the ImportError of a missing package."""
        end = self._end(missing.body[-1])
        before = dict(self.names)
        there = self._attempt(node.body, level, _covered_for_anybody if end is _loud_end else _at_most_covered)
        self.block(node.orelse, _least(level, there.holds))
        done, self.names = self.names, before
        unknown, self._unknown = self._unknown, UNCLEAR
        if missing.name:
            self.names[missing.name] = TRUE
        self.block(missing.body, _least(level, there.fails))
        self._unknown = unknown
        self.names = done if end is not None else _merged(UNCLEAR if there is EITHER else there, done, self.names)
        return _rest(level, _least(level, there.holds), end) if end is _quiet_end else level

    def _attempt(self, body: Sequence[ast.stmt], level: Level, handled: Callable[[Level], Level]) -> Condition:
        """Read a body whose ImportError is handled: the test that all of its imports succeed, ``EITHER`` when it imports nothing."""
        self._open.append([])
        self._handled.append(handled)
        unknown, self._unknown = self._unknown, UNCLEAR
        self.block(body, level)
        self._unknown = unknown
        self._handled.pop()
        wanted = self._open.pop()
        return _There(self.path, wanted) if wanted else EITHER

    def _aside(self, body: Sequence[ast.stmt], level: Level) -> None:
        """Read a body that may run or not."""
        before = dict(self.names)
        self.block(body, level)
        self.names = _merged(EITHER, self.names, before)

    def _with(self, node: Union[ast.With, ast.AsyncWith], level: Level) -> Level:
        if not any(self._suppresses(item.context_expr) for item in node.items):
            return self.block(node.body, level)
        before = dict(self.names)
        there = self._attempt(node.body, level, _at_most_covered)
        self.names = _merged(UNCLEAR if there is EITHER else there, self.names, before)
        return level

    def _loop(self, node: Union[ast.For, ast.AsyncFor, ast.While], level: Level) -> Level:
        after = level
        if isinstance(node, ast.While):
            self._aside(node.body, _least(level, self.test(node.test).holds))
        elif isinstance(node.target, ast.Name) and self.texts(node.iter):
            self._bind(node.target.id, TRUE, value=node.iter)  # ``for name in ("a", "b"): importorskip(name)`` asks for both
            after = self.block(node.body, level)
        else:
            self._aside(node.body, level)
        self._aside(node.orelse, level)
        return after

    def _definition(self, node: Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef], level: Level) -> None:
        if isinstance(node, ast.ClassDef) or (self._pytest_file and node.name in SESSION_HOOKS):
            with self._scope():
                self.block(node.body, level)
        self._bind(node.name, TRUE)
        if not isinstance(node, ast.ClassDef):
            self.functions[node.name] = node

    def _simple(self, node: ast.stmt, level: Level) -> Level:
        if isinstance(node, ast.Return):
            reached = _least(level, *(_There(self.path, tuple(wanted)).holds for wanted in self._open))
            self._returns.append((reached, self.test(node.value) if node.value is not None else FALSE))
        end = self._end(node)
        if end is not None:
            return end
        for name, value in assigned_names(node):
            test = self.test(value)
            if isinstance(test, _Later) and test.otherwise is EITHER:
                test = _Later(test.find, self._unknown)
            self._bind(name, self._unknown if test is EITHER else test, value=value)
        if self._pytest_file:
            self._for_pytest(node, level)
        return self._by_call(node, level) if self._calls else level

    def _for_pytest(self, node: ast.stmt, level: Level) -> None:
        """``pytest_plugins`` and what a conftest leaves out: ``name = [...]``, ``name += [...]``, ``name.append(...)``."""
        given = list(assigned_names(node))
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            given = [(node.target.id, node.value)]
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            name, _, method = self.origin(node.value.func).partition(".")
            given = [(name, value) for value in node.value.args] if method in ("append", "extend") else []
        for name, value in given:
            if name == "pytest_plugins":
                for plugin in filter(None, ",".join(_texts_in(value)).split(",")):
                    self._record(ModuleImport(node.lineno, plugin_module(plugin), 0, (), level))
            elif name in LEAVES_OUT:
                texts = self.texts(value)
                empty = isinstance(value, (ast.List, ast.Tuple, ast.Set)) and not value.elts
                self.left_out.append((name, texts if texts or empty else None, level))

    def _by_call(self, node: ast.stmt, level: Level) -> Level:
        """``importorskip("x")``, ``import_module("x")`` and ``sys.modules["x"] = stub`` in a simple statement."""
        for target in node.targets if isinstance(node, ast.Assign) else []:
            if isinstance(target, ast.Subscript) and self.origin(target.value) == "sys.modules":
                self._stub(target.slice)
        for call in (sub for sub in shared_walk(node) if isinstance(sub, ast.Call) and sub.args):
            origin = self.origin(call.func)
            name = origin.rpartition(".")[2]
            if name == "importorskip":
                level = self._skips_without(call, level)
            elif name in ("import_module", "__import__"):
                for text in self.texts(call.args[0]):
                    dots = len(text) - len(text.lstrip("."))
                    self._record(ModuleImport(node.lineno, text[dots:], dots, (), level))
            elif origin == "sys.modules.setdefault":
                self._stub(call.args[0])
        return level

    def _stub(self, name: ast.expr) -> None:
        tops = {text.split(".")[0] for text in self.texts(name)}
        self.stubs |= tops
        self._vouched |= tops

    def _skips_without(self, call: ast.Call, level: Level) -> Level:
        """The level behind ``importorskip("x")``: the file ends there without the package."""
        names = self.texts(call.args[0])
        if not names:
            return level
        there = _There(self.path, [ModuleImport(call.lineno, name) for name in names])
        self._vouched |= {name.split(".")[0] for name in names}
        return _rest(level, _least(level, there.holds), _quiet_end)

    # -- where a file ends ----------------------------------------------------------------------------------------------------------------------

    def _end(self, node: ast.stmt) -> Optional[Level]:
        """``_quiet_end`` or ``_loud_end`` for a statement behind which nothing runs, else None."""
        if isinstance(node, ast.Return):
            return _quiet_end
        if isinstance(node, ast.Raise):
            raised = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            origin = self.origin(raised) if raised is not None else ""
            if origin.rpartition(".")[2] == "SystemExit":
                return self._exit(node.exc)
            return _quiet_end if origin.endswith(("SkipTest", "skip.Exception")) else _loud_end
        if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
            return None
        origin = self.origin(node.value.func)
        if origin in ("pytest.skip", "skip"):
            return _quiet_end
        if origin in ("pytest.exit", "pytest.fail"):
            return _loud_end
        return self._exit(node.value) if origin in ("sys.exit", "exit", "quit", "os._exit") else None

    def _exit(self, call: Optional[ast.expr]) -> Level:
        """A text or a number other than 0 is a failure; a computed exit code is not read as one."""
        code = call.args[0] if isinstance(call, ast.Call) and call.args else None
        if isinstance(code, ast.Constant):
            return _loud_end if code.value else _quiet_end
        return _loud_end if isinstance(code, (ast.JoinedStr, ast.BinOp)) else _quiet_end

    def _catches(self, caught: Optional[ast.expr]) -> bool:
        """Does ``except caught:`` get the error of a missing package?"""
        if caught is None:
            return True
        parts = caught.elts if isinstance(caught, ast.Tuple) else [caught]
        return any(self.origin(part).rpartition(".")[2] in _CATCHES_A_FAILED_IMPORT or self._held(part).catches for part in parts)

    def _suppresses(self, node: ast.expr) -> bool:
        return isinstance(node, ast.Call) and self.origin(node.func).rpartition(".")[2] == "suppress" and any(self._catches(arg) for arg in node.args)

    # -- expressions ----------------------------------------------------------------------------------------------------------------------------

    def _held(self, node: ast.expr) -> _Bound:
        return self._bound.get(node.id, _Bound()) if isinstance(node, ast.Name) else _Bound()

    def origin(self, node: Optional[ast.expr]) -> str:
        """The dotted name behind *node*, imports followed: ``s`` after ``from contextlib import suppress as s`` is ``contextlib.suppress``."""
        if isinstance(node, ast.Name):
            return self._held(node).origin or node.id
        if isinstance(node, ast.Attribute):
            base = self.origin(node.value)
            return f"{base}.{node.attr}" if base else ""
        return ""

    def texts(self, node: ast.expr) -> list[str]:
        """The strings that *node* can be: a literal, a name that holds one, or each element of a list that a loop runs over."""
        return list(self._held(node).texts) if isinstance(node, ast.Name) else _texts_in(node)

    def test(self, node: ast.expr) -> Condition:
        """*node* as a condition; ``EITHER`` when only the running program knows."""
        if isinstance(node, ast.Constant):
            return TRUE if node.value else FALSE
        if isinstance(node, ast.BoolOp):
            parts = [self.test(value) for value in node.values]
            return _All(parts) if isinstance(node.op, ast.And) else _any_of(parts)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return _Not(self.test(node.operand))
        if isinstance(node, ast.NamedExpr):
            self._bind(node.target.id, self.test(node.value), value=node.value)
            return self.names[node.target.id]
        if isinstance(node, ast.IfExp):
            return _Chosen(self.test(node.test), self.test(node.body), self.test(node.orelse))
        if isinstance(node, (ast.Name, ast.Attribute)):
            return self._named(node)
        found = self._comparison(node) if isinstance(node, ast.Compare) else self._call(node) if isinstance(node, ast.Call) else None
        if found is not None or not isinstance(node, (ast.Compare, ast.Call, ast.Subscript, ast.BinOp)):
            return found or EITHER
        mentioned = self._mentioned(node)
        answer = self._answer(node) if isinstance(node, ast.Call) else None
        return mentioned if answer is None else _Later(answer, mentioned)

    def _named(self, node: Union[ast.Name, ast.Attribute]) -> Condition:
        origin = self.origin(node)
        if origin.rpartition(".")[2] == "TYPE_CHECKING":
            return FALSE
        if isinstance(node, ast.Name):
            return self.names.get(node.id, EITHER)
        return _Later(functools.partial(_flag_elsewhere, self.path, self._foreign, origin), EITHER) if self._is_imported(node) else EITHER

    def _comparison(self, node: ast.Compare) -> Optional[Condition]:
        parts = [self._compared(left, op, right) for left, op, right in zip([node.left, *node.comparators], node.ops, node.comparators)]
        known = [part for part in parts if part is not None]
        return _All(known) if len(known) == len(parts) else None

    def _compared(self, left: ast.expr, op: ast.cmpop, right: ast.expr) -> Optional[Condition]:
        if isinstance(right, ast.Constant) and (right.value is None or isinstance(right.value, bool)) and isinstance(op, (*_SAME, *_OTHER)):
            truth = self.test(left)
            return truth if bool(right.value) == isinstance(op, _SAME) else _Not(truth)
        if isinstance(op, (ast.In, ast.NotIn)) and self.origin(right) == "sys.modules":
            return _PROBES if isinstance(op, ast.In) else _Not(_PROBES)
        if {self.origin(left), self.origin(right)} & {"__name__"} and "__main__" in _texts_in(left) + _texts_in(right):
            return _Known(lambda env: env.main) if isinstance(op, ast.Eq) else _Known(lambda env: not env.main)
        one, two, kind = self._value(left), self._value(right), type(op)
        if one is None or two is None:
            return None
        return _Known(_decided(lambda env: _compared(one(env), kind, two(env))))

    def _value(self, node: ast.expr) -> Optional[Value]:
        """*node* as a value that a constant or the interpreter gives, else None."""
        if isinstance(node, ast.Constant):
            constant = node.value
            return lambda env: constant
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            parts = [self._value(element) for element in node.elts]
            known = [part for part in parts if part is not None]
            return (lambda env: tuple(part(env) for part in known)) if len(known) == len(parts) else None
        if isinstance(node, ast.Subscript):
            return self._version_part(node)
        if isinstance(node, ast.Call):
            return self._called_value(node)
        return self._held(node).value or _NAMED_VALUES.get(self.origin(node))

    def _version_part(self, node: ast.Subscript) -> Optional[Value]:
        """``sys.version_info[0]`` and ``sys.version_info[:2]``."""
        if self.origin(node.value) != "sys.version_info":
            return None
        at = node.slice.value if isinstance(node.slice, ast.Constant) else None
        if isinstance(at, int) and at in (0, 1):
            return lambda env: _python(env)[at]
        upper = node.slice.upper if isinstance(node.slice, ast.Slice) else None
        end = upper.value if isinstance(upper, ast.Constant) else None
        if isinstance(end, int) and end in (1, 2):
            return lambda env: tuple(_python(env))[:end]
        return _python

    def _called_value(self, node: ast.Call) -> Optional[Value]:
        """``platform.system()`` and ``sys.platform.startswith("win")``."""
        named = _NAMED_VALUES.get(f"{self.origin(node.func)}()")
        if named is not None or not isinstance(node.func, ast.Attribute) or node.func.attr not in _VERSION_PROBE_METHODS:
            return named
        method = node.func.attr
        base, args = self._value(node.func.value), [self._value(arg) for arg in node.args]
        known = [arg for arg in args if arg is not None]
        if base is None or len(known) != len(args):
            return None
        return lambda env: getattr(base(env), method)(*(arg(env) for arg in known))

    def _call(self, node: ast.Call) -> Optional[Condition]:
        value = self._value(node)
        if value is not None:
            return _Known(_decided(value))
        origin = self.origin(node.func)
        name = origin.rpartition(".")[2]
        if name == "find_spec":
            names = self.texts(node.args[0]) if node.args else []
            return _There(self.path, [ModuleImport(node.lineno, text) for text in names]) if names else _PROBES
        if name == "bool" and node.args:
            return self.test(node.args[0])
        if origin in ("all", "any") and node.args:
            parts = self._each(node.args[0])
            return None if parts is None else _All(parts) if name == "all" else _any_of(parts)
        return None

    def _each(self, node: ast.expr) -> Optional[list[Condition]]:
        """The tests in ``[HAS_A, HAS_B]`` and in ``find_spec(name) for name in ("a", "b")``."""
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return [self.test(element) for element in node.elts]
        if not isinstance(node, (ast.GeneratorExp, ast.ListComp)) or len(node.generators) != 1 or not isinstance(node.generators[0].target, ast.Name):
            return None
        loop = node.generators[0]
        parts = []
        with self._scope():
            for text in self.texts(loop.iter):
                self._bound[node.generators[0].target.id] = _Bound(texts=(text,))
                parts.append(self.test(node.elt))
        return parts or None

    def _is_imported(self, node: ast.expr) -> bool:
        """Is *node* a name that an import brings in, or something behind one?"""
        while isinstance(node, ast.Attribute):
            node = node.value
        return isinstance(node, ast.Name) and bool(self._held(node).origin)

    def _answer(self, call: ast.Call) -> "Optional[Callable[[], Optional[Condition]]]":
        """A way to learn what the function that is called returns, when it can be one of the repository."""
        origin = self.origin(call.func)
        local = isinstance(call.func, ast.Name) and not self._held(call.func).origin
        if self._depth > 3 or not origin or not (local or self._is_imported(call.func)):
            return None
        args = [self.texts(value) for value in call.args]
        named = {keyword.arg: self.texts(keyword.value) for keyword in call.keywords if keyword.arg}

        path, foreign, depth, here = self.path, self._foreign, self._depth + 1, self if local else None  # the reader only where the answer is in its file

        def answer() -> Optional[Condition]:
            reader, name = (here, origin) if local else _elsewhere(path, foreign, origin)
            function = reader.functions.get(name) if reader is not None else None
            if reader is None or function is None:
                return None
            params = [arg.arg for arg in (*function.args.posonlyargs, *function.args.args)]
            return reader.result_of(function, {**dict(zip(params, args)), **named}, depth)

        return answer

    def result_of(self, function: "Union[ast.FunctionDef, ast.AsyncFunctionDef]", arguments: "dict[str, list[str]]", depth: int) -> Optional[Condition]:
        """The truth of what *function* returns for *arguments*; None when no package decides it."""
        inner = ModuleReader(self.path, "", self._foreign)
        inner._calls, inner._depth = True, depth
        inner.names, inner.functions = dict(self.names), self.functions
        inner._bound = {**self._bound, **{name: _Bound(texts=tuple(texts)) for name, texts in arguments.items()}}
        end = inner.block(function.body, always)
        returns = [*inner._returns, *([] if end in _ENDS else [(end, FALSE)])]
        return _Returned(returns) if inner.imports or any(value.asks() for _, value in returns) else None

    def _mentioned(self, node: ast.expr) -> Condition:
        """An expression that holds a flag or a probe somewhere is written for the package; any other one tells nothing."""
        held = []
        for sub in shared_walk(node):
            if isinstance(sub, ast.Name) and sub.id == "TYPE_CHECKING":
                return _PROBES
            if isinstance(sub, ast.Call) and self.origin(sub.func).rpartition(".")[2] == "find_spec":
                return _PROBES
            test = self.names.get(sub.id, EITHER) if isinstance(sub, ast.Name) else EITHER
            if test is UNCLEAR or not isinstance(test, _Fixed):
                held.append(test)
        return _Later(lambda: _PROBES if any(test.asks() for test in held) else None, EITHER) if held else EITHER


def _elsewhere(path: Path, foreign: Foreign, origin: str) -> "tuple[Optional[ModuleReader], str]":
    """The reader of the file of the repository that defines the dotted name *origin* of *path*, and the last part of that name."""
    dots = len(origin) - len(origin.lstrip("."))
    module, _, name = origin[dots:].rpartition(".")
    return foreign(path, dots, module) if module or dots else None, name


def _flag_elsewhere(path: Path, foreign: Foreign, origin: str) -> Optional[Condition]:
    """What a flag of another file is worth. No method: a reader keeps such a question for each name that its file imports, and one that led back to the reader
    would keep it, and the syntax tree of each function in the file, until the garbage collector comes."""
    reader, name = _elsewhere(path, foreign, origin)
    return reader.names.get(name) if reader is not None else None


def _merged(test: Condition, done: dict[str, Condition], other: dict[str, Condition]) -> dict[str, Condition]:
    """What each name is worth after two ways: *done* where *test* holds, *other* where it fails. A name that a way does not set is false there."""
    out = dict(other)
    for name in {*done, *other}:
        one, two = done.get(name, FALSE), other.get(name, FALSE)
        out[name] = one if one is two else _Chosen(test, one, two)
    return out


def _decided(value: Value) -> Callable[[Env], Optional[bool]]:
    def truth(env: Env) -> Optional[bool]:
        try:
            return bool(value(env))
        except (_Undecided, TypeError, AttributeError, IndexError):  # best-effort: None says undecided
            return None

    return truth


def _texts_in(node: ast.expr) -> list[str]:
    """The strings of a literal: ``"a"``, ``["a", "b"]``, ``("a",) + ("b",)``."""
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) and node.value else []
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [text for element in node.elts for text in _texts_in(element)]
    return [*_texts_in(node.left), *_texts_in(node.right)] if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) else []


def read_module(path: Path, source: str, tree: ast.Module, foreign: Foreign = _no_other_file, *, pytest_file: bool = False) -> ModuleReader:
    """Read a file as it loads. *pytest_file* adds the session hooks and ``pytest_plugins`` of a conftest or a test file."""
    reader = ModuleReader(path, source, foreign, pytest_file=pytest_file)
    reader.end = reader.block(tree.body, always)
    return reader


def running(imports: Sequence[ModuleImport], env: Env) -> Iterator[ModuleImport]:
    """Those of *imports* that the file does not load without in *env*."""
    return (imp for imp in imports if imp.when(env) == RUNS)
