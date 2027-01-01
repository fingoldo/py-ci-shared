"""What a test file looks at, for ``effect_assertion_parity``: the effects whose calls it inspects on a mock, and whether it runs a module on a real database.

The mock of ``commit`` is ``conn.commit`` itself and whatever else the test calls it: ``c = conn.commit``, ``with patch("store.commit") as c``, the parameter
that ``@patch`` fills, ``c = mocker.patch(...)``, ``patcher.start()``, a mock of the test's own that it hands in
(``monkeypatch.setattr(store, "commit", c)``). An inspection reads the record of such a mock (``c.assert_called_once()``, ``c.call_args``) or names the call in
the record of its parent (``conn.mock_calls == [call.commit()]``, ``"commit" in [c[0] for c in conn.method_calls]``). A function that inspects does so for each
test that calls it, a fixture for each test that asks for it.

An assertion that also holds when the call never came is no inspection: ``c.assert_not_called()``, ``assert not c.called`` and ``assert c.call_count == 0``
pass with the effect deleted.
"""

from __future__ import annotations

import ast
import functools
import operator
from collections.abc import Collection, Iterable, Iterator, Mapping
from typing import Any, ClassVar, NamedTuple, Optional, Union

from ._core import ImportAliases, nodes_of
from ._core.node_index import parent_of, walk
from ._core.scopes import Scope, iter_scopes
from ._core.shared_helpers import argument, assigned, constant_of, final_name, text_of, value_behind
from ._patch_calls import injects_a_mock, replaced_names

#: What a mock has recorded before the first call: the reads that say something about the call.
BEFORE_ANY_CALL: "Mapping[str, Any]" = {
    "called": False,
    "call_count": 0,
    "call_args": None,
    "call_args_list": [],
    "mock_calls": [],
    "await_count": 0,
    "await_args": None,
    "await_args_list": [],
}
#: The records of a parent, which name each call: ``conn.method_calls`` holds ``call.commit()``, whose first item is ``"commit"``.
_RECORDS_OF_ALL = frozenset({"mock_calls", "method_calls"})
#: ``unittest.mock`` assertions that hold only when the call never came.
_ABSENT = frozenset({"assert_not_called", "assert_not_awaited"})
#: Calls that give back what they are given last: ``self.enterContext(patch(...))``, ``cast(Mock, conn.commit)``.
_HAND_BACK = frozenset({"enter_context", "enter_async_context", "enterContext", "enterAsyncContext", "enterClassContext", "cast"})
_SELF = frozenset({"self", "cls"})

#: The database drivers. Their own ``connect`` or ``create_pool`` opens a real database, and so does an engine.
DRIVERS = frozenset(
    {
        "sqlite3",
        "psycopg2",
        "psycopg",
        "asyncpg",
        "aiosqlite",
        "duckdb",
        "pymysql",
        "MySQLdb",
        "aiomysql",
        "mysql",
        "mariadb",
        "cx_Oracle",
        "oracledb",
        "pyodbc",
    }
)
_CONNECTING_CALLS = frozenset({"connect", "create_pool"})
_ENGINES = frozenset({"create_engine", "create_async_engine"})
#: The calls of which a function that opens a real database has one.
OPENERS = _CONNECTING_CALLS | _ENGINES
#: What runs before each test of a class.
_SET_UPS = frozenset({"setUp", "asyncSetUp", "setUpClass", "setup_method", "setup_class"})

_Function = Union[ast.FunctionDef, ast.AsyncFunctionDef]
#: What a name stands for: an effect, or an expression that has to be read for one.
_Candidate = Union[str, ast.expr]


def _param(name: str) -> str:
    """The sign for whatever a caller hands to the parameter *name*; no effect is spelled like it."""
    return f"<{name}>"


def _is_param(effect: str) -> bool:
    return effect.startswith("<")


def _parameters(function: _Function) -> "list[str]":
    args = function.args
    return [arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)]


def _function_of(scope: Scope) -> Optional[_Function]:
    return scope.node if isinstance(scope.node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None


def _class_of(scope: Optional[Scope]) -> Optional[ast.ClassDef]:
    while scope is not None and not isinstance(scope.node, ast.ClassDef):
        scope = scope.parent
    return scope.node if scope is not None and isinstance(scope.node, ast.ClassDef) else None


def _root(node: ast.expr) -> Optional[ast.Name]:
    """The name at the start of a chain of attributes and calls: ``db`` for ``db.session().commit``."""
    while isinstance(node, (ast.Attribute, ast.Call)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node if isinstance(node, ast.Name) else None


def _nodes(scope: Scope) -> "Iterator[ast.AST]":
    """The nodes that run in *scope*, those of its lambdas included."""
    for node in scope.nodes:
        yield node
        if isinstance(node, ast.Lambda):
            yield from walk(node.body)


def _bindings(node: ast.AST) -> "Iterator[tuple[ast.expr, ast.expr]]":
    """``(target, value)`` for each thing that *node* binds, also by ``with ... as`` and by a loop over items that are written out."""
    yield from assigned(node)
    if isinstance(node, ast.withitem) and node.optional_vars is not None:
        yield node.optional_vars, node.context_expr
    elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)) and isinstance(node.iter, (ast.Tuple, ast.List)):
        for item in node.iter.elts:
            yield from assigned(ast.Assign(targets=[node.target], value=item))


def fixture_name(function: ast.AST, aliases: ImportAliases) -> Optional[str]:
    """The name under which a test asks for the fixture that *function* defines; ``None`` for a function that is no fixture."""
    for decorator in getattr(function, "decorator_list", ()):
        if aliases.is_called(decorator, "fixture"):
            keywords = decorator.keywords if isinstance(decorator, ast.Call) else []
            given = next((keyword.value for keyword in keywords if keyword.arg == "name"), None)
            return str(given.value) if isinstance(given, ast.Constant) else str(function.name)  # type: ignore[attr-defined]
    return None


class Mocks:
    """Which effect's mock each expression of one file stands for."""

    def __init__(self, tree: ast.Module, effects: Collection[str], fixtures: "Mapping[str, Collection[str]]") -> None:
        self.tree, self.effects = tree, frozenset(effects)
        self.aliases = ImportAliases.from_tree(tree)
        self.scopes = iter_scopes(tree)
        self._fixtures = fixtures  # those of the conftest files, with the effects whose mock each hands to a test
        self._tables: "dict[int, dict[str, list[_Candidate]]]" = {}
        self._open: "set[int]" = set()

    def stands_for(self, node: Optional[ast.expr], scope: Scope) -> "set[str]":
        """The effects whose mock *node* is where it is read; :func:`_param` for a parameter that a caller may hand one to."""
        if node is None or id(node) in self._open:  # `m = m.start()` has to end
            return set()
        self._open.add(id(node))
        found = self._read(node, scope)
        self._open.discard(id(node))
        return found

    def _effect(self, name: Optional[str]) -> "set[str]":
        return {name} if name is not None and name in self.effects else set()

    def _read(self, node: ast.expr, scope: Scope) -> "set[str]":
        if isinstance(node, ast.Name):
            return self.named(node.id, scope)
        if isinstance(node, ast.Attribute):
            return self._attribute(node, scope)
        if isinstance(node, ast.Subscript):  # mocks["commit"] of patch.multiple
            return self._effect(text_of(node.slice, self.tree))
        return self._given_back(node, scope) if isinstance(node, ast.Call) else set()

    def _attribute(self, node: ast.Attribute, scope: Scope) -> "set[str]":
        inner = node.value
        if node.attr in self.effects:
            return {node.attr}
        if isinstance(inner, ast.Attribute) and inner.attr == "return_value":  # conn.execute.return_value.fetchall is called on what the effect gave back
            return self.stands_for(inner.value, scope)
        return self._on_self(node.attr, scope) if isinstance(inner, ast.Name) and inner.id in _SELF else set()

    def _given_back(self, call: ast.Call, scope: Scope) -> "set[str]":
        called = self.aliases.called(call)
        if called in ("getattr", "spy"):  # getattr(conn, "commit"), mocker.spy(store, "commit")
            return self._effect(text_of(argument(call, 1, "name"), self.tree))
        if called == "start" and isinstance(call.func, ast.Attribute):  # patcher.start()
            return self.stands_for(call.func.value, scope)
        if called in _HAND_BACK and call.args:
            return self.stands_for(call.args[-1], scope)
        replaced = {found.name for found in replaced_names(call, self.tree)}  # mocker.patch(...) gives the mock, patch(...) the patcher that makes it
        return replaced & self.effects

    def named(self, name: str, scope: Scope) -> "set[str]":
        """What the name *name* stands for in *scope*. One spelled like an effect is taken at its word."""
        if name in self.effects:
            return {name}
        at: Optional[Scope] = scope
        while at is not None:
            table = self._table(at) if at is scope or not isinstance(at.node, ast.ClassDef) else {}
            if name in table:
                read = [{found} if isinstance(found, str) else self.stands_for(found, at) for found in table[name]]
                return set().union(*read)
            at = at.parent
        return set()

    def _table(self, scope: Scope) -> "dict[str, list[_Candidate]]":
        """What each name that *scope* binds can stand for."""
        table = self._tables.get(id(scope.node))
        if table is None:
            table = self._tables[id(scope.node)] = {}  # known before it is filled: `def conn(conn)` asks for the fixture that it replaces
            self._fill_parameters(table, scope)
            for node in scope.nodes:
                for name, candidate in self._names_bound(node):
                    table.setdefault(name, []).append(candidate)
        return table

    def _fill_parameters(self, table: "dict[str, list[_Candidate]]", scope: Scope) -> None:
        function = _function_of(scope)
        if function is None:
            return
        for name in _parameters(function):
            table[name] = [_param(name), *sorted(self.from_fixture(name))]
        decorators = [decorator for decorator in reversed(function.decorator_list) if injects_a_mock(decorator, self.tree)]
        if function.name.startswith("test") and scope.parent is not None and isinstance(scope.parent.node, ast.ClassDef):
            decorators += [decorator for decorator in reversed(scope.parent.node.decorator_list) if injects_a_mock(decorator, self.tree)]
        free = [arg.arg for arg in (*function.args.posonlyargs, *function.args.args) if arg.arg not in _SELF]
        table.update({name: [decorator] for name, decorator in zip(free, decorators)})  # the bottom one fills the first parameter, those of the class come last

    def _names_bound(self, node: ast.AST) -> "Iterator[tuple[str, _Candidate]]":
        """``(name, what it stands for)`` for each name that *node* binds, and for each mock with a name that it puts in the place of an effect."""
        for target, value in _bindings(node):
            if isinstance(target, ast.Name):
                yield target.id, value
            elif isinstance(target, ast.Attribute) and target.attr in self.effects and isinstance(value, ast.Name):  # conn.commit = m
                yield value.id, target.attr
        if isinstance(node, ast.Assign):  # conn.commit = m = MagicMock()
            effects = [target.attr for target in node.targets if isinstance(target, ast.Attribute) and target.attr in self.effects]
            yield from ((target.id, effect) for target in node.targets if isinstance(target, ast.Name) for effect in effects)
        elif isinstance(node, ast.Call):
            yield from ((value.id, effect) for effect, value in self._handed_in(node) if isinstance(value, ast.Name) and effect in self.effects)

    def _handed_in(self, call: ast.Call) -> "Iterator[tuple[Optional[str], Optional[ast.expr]]]":
        """``(name, value)`` for what *call* puts under a name: ``setattr(conn, "commit", m)``, ``MagicMock(commit=m)``, ``conn.attach_mock(m, "commit")``."""
        yield from ((replaced.name, replaced.given) for replaced in replaced_names(call, self.tree))
        yield from ((keyword.arg, keyword.value) for keyword in call.keywords)
        if self.aliases.is_called(call, "attach_mock"):
            yield text_of(argument(call, 1, "attribute"), self.tree), argument(call, 0, "mock")

    @functools.cached_property
    def _fixtures_here(self) -> "dict[str, list[Scope]]":
        here: "dict[str, list[Scope]]" = {}
        for scope in self.scopes:
            name = fixture_name(scope.node, self.aliases) if scope.node is not None else None
            if name is not None:
                here.setdefault(name, []).append(scope)
        return here

    def from_fixture(self, name: str) -> "set[str]":
        """The effects whose mock the fixture *name* hands to a test."""
        found = set(self._fixtures.get(name, ()))
        for scope in self._fixtures_here.get(name, ()):
            for node in scope.nodes:
                if isinstance(node, (ast.Yield, ast.Return)):
                    found |= self.stands_for(node.value, scope)
        return {effect for effect in found if not _is_param(effect)}

    @functools.cached_property
    def _kept_on_self(self) -> "dict[str, list[tuple[ast.expr, Scope]]]":
        kept: "dict[str, list[tuple[ast.expr, Scope]]]" = {}
        for scope in self.scopes:
            for node in scope.nodes:
                for target, value in _bindings(node):
                    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id in _SELF:
                        kept.setdefault(target.attr, []).append((value, scope))
        return kept

    def _on_self(self, name: str, scope: Scope) -> "set[str]":
        """What ``self.name`` stands for: as its class sets it, or another class of the file, which may be the base."""
        kept = self._kept_on_self.get(name, [])
        own = [entry for entry in kept if _class_of(entry[1]) is _class_of(scope)]
        return {effect for value, at in own or kept for effect in self.stands_for(value, at)}

    def inspections(self) -> "Iterator[tuple[str, Scope]]":
        """``(effect, scope)`` for each place that looks whether the call of the effect came."""
        for scope in self.scopes:
            nodes = list(_nodes(scope))
            for node in nodes:
                if isinstance(node, ast.Attribute):
                    yield from ((effect, scope) for effect in self._looked_at(node, scope))
            if any(isinstance(node, ast.Attribute) and node.attr in _RECORDS_OF_ALL for node in nodes):
                yield from ((effect, scope) for node in nodes for effect in self._named_in_an_assertion(node, scope))

    def _looked_at(self, node: ast.Attribute, scope: Scope) -> "set[str]":
        if node.attr in self.effects and self._is_mocks_call(node.value):  # call.commit(), to be compared with conn.mock_calls
            found = {node.attr}
        elif node.attr in BEFORE_ANY_CALL or (node.attr.startswith("assert_") and node.attr not in _ABSENT):
            found = self.stands_for(node.value, scope)
        else:
            return set()
        return {effect for effect in found if not _WithoutTheCall(self, scope, node, effect).passes()}

    def _named_in_an_assertion(self, node: ast.AST, scope: Scope) -> "set[str]":
        """The effect that the text *node* names in an assertion, for a test that reads the record of a parent: ``"commit"``, ``"cursor().execute"``."""
        text = node.value if isinstance(node, ast.Constant) else None
        found = self._effect(text.rpartition(".")[2]) if isinstance(text, str) else set()
        return {effect for effect in found if _WithoutTheCall(self, scope, node, effect).fails()}  # type: ignore[arg-type]  # a constant is an expression

    def _is_mocks_call(self, node: ast.expr) -> bool:
        """Whether *node* is the ``call`` of ``unittest.mock``, or a chain that starts with it: ``call``, ``mock.call``, ``call.cursor()``."""
        while isinstance(node, (ast.Attribute, ast.Call)):
            if isinstance(node, ast.Attribute) and node.attr == "call":
                break
            node = node.func if isinstance(node, ast.Call) else node.value
        return (self.aliases.qualified_name(node) or "").endswith(("mock.call", "mocker.call"))


#: The value of an expression that only the running test knows.
_UNKNOWN: Any = object()
_COMPARISONS: "Mapping[type[ast.cmpop], Any]" = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda item, items: item in items,
    ast.NotIn: lambda item, items: item not in items,
}
#: The comparison that each two-sided assertion of ``unittest`` makes.
_ASSERT_COMPARES: "Mapping[str, type[ast.cmpop]]" = {
    "assertEqual": ast.Eq,
    "assertEquals": ast.Eq,
    "assertListEqual": ast.Eq,
    "assertCountEqual": ast.Eq,
    "assertSequenceEqual": ast.Eq,
    "assertNotEqual": ast.NotEq,
    "assertIs": ast.Is,
    "assertIsNot": ast.IsNot,
    "assertIn": ast.In,
    "assertNotIn": ast.NotIn,
    "assertLess": ast.Lt,
    "assertLessEqual": ast.LtE,
    "assertGreater": ast.Gt,
    "assertGreaterEqual": ast.GtE,
}
_ASSERT_IS_NONE = {"assertIsNone": True, "assertIsNotNone": False}
_ASSERT_TRUTH = {"assertTrue": True, "assertFalse": False}
#: Functions of one argument that a test puts around a record: ``len(m.call_args_list)``, ``any("DELETE" in str(c) for c in m.mock_calls)``.
_BUILTINS: "Mapping[str, Any]" = {function.__name__: function for function in (len, bool, list, tuple, set, sorted, any, all, sum, str)}


class _WithoutTheCall:
    """Works out one assertion as if the call of *effect* had never come. *node* is what the assertion reads, ``conn.commit.called``, or what names the call in
    it: ``call.commit``, ``"commit"``."""

    def __init__(self, mocks: Mocks, scope: Scope, node: ast.expr, effect: str) -> None:
        self.mocks, self.scope, self.node, self.effect = mocks, scope, node, effect
        self.above: "list[ast.AST]" = []  # the node and what stands around it, up to the statement
        at: Optional[ast.AST] = node
        while at is not None and not isinstance(at, ast.stmt):
            self.above.append(at)
            at = parent_of(mocks.tree, at)
        self.statement = at
        #: ``call.commit(...)`` or ``"commit"``, when the assertion names the call instead of reading the mock.
        self.named: Optional[ast.AST] = node if isinstance(node, ast.Constant) else None
        if isinstance(node, ast.Attribute) and node.attr in mocks.effects:
            self.named = node
            for around in self.above[1:]:
                if not (isinstance(around, ast.Attribute) or (isinstance(around, ast.Call) and around.func is self.named)):
                    break
                self.named = around

    def passes(self) -> bool:
        """Whether the assertion passes all the same, so that nothing would notice. What is no assertion may lead to one, and counts as looking."""
        if isinstance(self.statement, ast.Assert):  # what stands in its message checks nothing
            return self.above[-1] is self.statement.msg or self._truth(self.statement.test) is True
        if isinstance(self.statement, ast.Expr) and self.statement.value is self.node:  # `conn.commit.called` on a line of its own
            return True
        return any(self._unittest(around) is True for around in self.above if isinstance(around, ast.Call))

    def fails(self) -> bool:
        """Whether it is an assertion, and one that does not hold without the call."""
        if isinstance(self.statement, ast.Assert):
            return self.above[-1] is not self.statement.msg and self._truth(self.statement.test) is False
        return any(self._unittest(around) is False for around in self.above if isinstance(around, ast.Call))

    def _unittest(self, call: ast.Call) -> Any:
        """What ``self.assertEqual(conn.commit.call_count, 0)`` comes to; unknown for a call that is no such assertion."""
        name = final_name(call.func) or ""
        if name in _ASSERT_COMPARES and len(call.args) > 1:
            return self._compared(_ASSERT_COMPARES[name](), call.args[0], call.args[1])
        if name in _ASSERT_TRUTH and call.args:
            truth = self._truth(call.args[0])
            return truth if truth is _UNKNOWN else truth is _ASSERT_TRUTH[name]
        if name in _ASSERT_IS_NONE and call.args:
            value = self._value(call.args[0])
            return value if value is _UNKNOWN else (value is None) is _ASSERT_IS_NONE[name]
        return _UNKNOWN

    def _truth(self, node: ast.expr) -> Any:
        value = self._value(node)
        return value if value is _UNKNOWN else bool(value)

    def _value(self, node: ast.expr) -> Any:
        """What *node* evaluates to without the call."""
        reader = self._READERS.get(type(node))
        if reader is not None:
            return reader(self, node)
        constant = constant_of(node, self.mocks.tree)
        return _UNKNOWN if constant is None else constant.value

    def _both(self, node: ast.BoolOp) -> Any:
        """``and`` and ``or``. An operand that does not ask about this call was as the passing test needs it, so it does not decide."""
        asked = [self._truth(value) for value in node.values if any(value is around for around in self.above)]
        decisive = isinstance(node.op, ast.Or)
        if not asked or decisive in [value for value in asked if value is not _UNKNOWN]:
            return decisive if asked else _UNKNOWN
        return _UNKNOWN if any(value is _UNKNOWN for value in asked) else not decisive

    def _unary(self, node: ast.UnaryOp) -> Any:
        truth = self._truth(node.operand) if isinstance(node.op, ast.Not) else _UNKNOWN
        return truth if truth is _UNKNOWN else not truth

    def _comparison(self, node: ast.Compare) -> Any:
        return self._compared(node.ops[0], node.left, node.comparators[0]) if len(node.ops) == 1 else _UNKNOWN

    def _compared(self, op: ast.cmpop, left: ast.expr, right: ast.expr) -> Any:
        if self._holds_the_call(left) or self._holds_the_call(right):  # the record on the other side does not
            return isinstance(op, (ast.NotEq, ast.NotIn, ast.IsNot))
        return self._applied(_COMPARISONS[type(op)], left, right)

    def _applied(self, function: Any, *nodes: ast.expr) -> Any:
        values = [self._value(node) for node in nodes]
        if any(value is _UNKNOWN for value in values):
            return _UNKNOWN
        try:
            return function(*values)
        except TypeError:  # best-effort: `None > 0` and `len(None)` stop the test as well, so the assertion does need the call
            return _UNKNOWN

    def _holds_the_call(self, node: ast.expr) -> bool:
        """Whether *node* is the ``call.commit()`` that the assertion names, or a list with it."""
        if self.named is None:
            return False
        return node is self.named or (isinstance(node, (ast.List, ast.Tuple, ast.Set)) and any(self._holds_the_call(item) for item in node.elts))

    def _called(self, node: ast.Call) -> Any:
        name = final_name(node.func) or ""
        if name == "count" and any(self._holds_the_call(arg) for arg in node.args):  # conn.mock_calls.count(call.commit())
            return 0
        if name in _BUILTINS and isinstance(node.func, ast.Name) and len(node.args) == 1 and not node.keywords:
            return self._applied(_BUILTINS[name], node.args[0])
        return _UNKNOWN

    def _record(self, node: ast.Attribute) -> Any:
        known = node.attr in BEFORE_ANY_CALL and self.effect in self.mocks.stands_for(node.value, self.scope)
        return BEFORE_ANY_CALL[node.attr] if known else _UNKNOWN

    def _items(self, node: "Union[ast.List, ast.Tuple]") -> Any:
        values = [self._value(item) for item in node.elts]
        return _UNKNOWN if any(value is _UNKNOWN for value in values) else values if isinstance(node, ast.List) else tuple(values)

    def _drawn(self, node: "Union[ast.ListComp, ast.SetComp, ast.GeneratorExp]") -> Any:
        """A comprehension over a record without a call draws nothing from it."""
        source = self._value(node.generators[0].iter)
        return _UNKNOWN if source is _UNKNOWN or source != [] else []

    _READERS: ClassVar[Mapping[type[ast.expr], Any]] = {
        ast.BoolOp: _both,
        ast.UnaryOp: _unary,
        ast.Compare: _comparison,
        ast.Call: _called,
        ast.Attribute: _record,
        ast.List: _items,
        ast.Tuple: _items,
        ast.ListComp: _drawn,
        ast.SetComp: _drawn,
        ast.GeneratorExp: _drawn,
    }


class Helper(NamedTuple):
    """A function that a test can call, and what it looks at: effects, and :func:`_param` for the mock that it is given."""

    parameters: "tuple[str, ...]"
    effects: "set[str]"
    #: It stands in a ``conftest.py`` or below ``tests/``.
    beside_tests: bool


class Helpers:
    """What the modules beside the tests look at for them: ``conftest.py`` and helper modules."""

    def __init__(self) -> None:
        self.functions: "dict[str, dict[str, Helper]]" = {}  # by name, then by file
        #: Per fixture the effects that it inspects around a test, and those whose mock it hands to one.
        self.inspecting: "dict[str, set[str]]" = {}
        self.mocks: "dict[str, set[str]]" = {}
        #: The functions and fixtures that open a real database.
        self.databases: "set[str]" = set()

    def facts(self) -> int:
        """How much is known. It only grows: as long as it does, a helper of one file may be waiting for one of a file that was read later."""
        by_file = [helper.effects for helpers in self.functions.values() for helper in helpers.values()]
        return sum(map(len, (self.databases, *by_file, *self.inspecting.values(), *self.mocks.values())))

    def look(self, tree: ast.Module, file: str, effects: Collection[str], *, beside_tests: bool) -> None:
        """Take in what the functions of *file* look at and which mocks its fixtures hand out; of a file beside the tests also what opens a real database."""
        if beside_tests:
            self.databases |= database_functions(tree, self.databases)
        mocks = Mocks(tree, effects, self.mocks)
        looking = _Looking(mocks, self, beside_tests=beside_tests)
        for name, helper in looking.functions.items():
            if helper.effects:
                self.functions.setdefault(name, {})[file] = helper
        for scope in mocks.scopes:
            fixture = fixture_name(scope.node, mocks.aliases) if scope.node is not None else None
            if fixture is not None and scope.node is not None:
                self.inspecting.setdefault(fixture, set()).update(looking.functions[scope.node.name].effects & mocks.effects)
                self.mocks.setdefault(fixture, set()).update(mocks.from_fixture(fixture))


class _Looking:
    """What each function of one file looks at, by itself and through the functions that it calls."""

    def __init__(self, mocks: Mocks, known: Helpers, *, beside_tests: bool = True) -> None:
        self.mocks, self.known = mocks, known
        self.found: "set[str]" = set()  # in the whole file
        self.functions: "dict[str, Helper]" = {}
        for function in [found for found in map(_function_of, mocks.scopes) if found is not None]:
            names = tuple(name for name in _parameters(function) if name not in _SELF)
            self.functions.setdefault(function.name, Helper(names, set(), beside_tests))
        for effect, scope in mocks.inspections():
            self._note({effect}, scope)
        calls = [(node, scope) for scope in mocks.scopes for node in _nodes(scope) if isinstance(node, ast.Call)]
        while any([self._note(self._through(call, scope), scope) for call, scope in calls]):  # a list: every call is asked in each round
            pass

    def _note(self, effects: "set[str]", scope: Scope) -> bool:
        """Put *effects* down for the functions around *scope*; whether one of them did not have them all."""
        new = False
        self.found |= effects & self.mocks.effects
        at: Optional[Scope] = scope
        while at is not None and effects:
            function = _function_of(at)
            if function is not None:
                helper = self.functions[function.name]
                more = {effect for effect in effects if not _is_param(effect) or effect[1:-1] in helper.parameters} - helper.effects
                helper.effects.update(more)
                new = new or bool(more)
            at = at.parent
        return new

    def _through(self, call: ast.Call, scope: Scope) -> "set[str]":
        """What the function that *call* calls looks at for it."""
        found: "set[str]" = set()
        for helper in self._helpers(call, scope):
            for effect in helper.effects:
                name = effect[1:-1]
                handed = argument(call, helper.parameters.index(name), name) if _is_param(effect) else None
                found |= self.mocks.stands_for(handed, scope) if _is_param(effect) else {effect}
        return found

    def _helpers(self, call: ast.Call, scope: Scope) -> "Iterable[Helper]":
        func = call.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in self.functions:
            return (self.functions[name],)
        if isinstance(func, ast.Name):
            return self.known.functions.get(self.mocks.aliases.called(func) or "", {}).values() if self.mocks.aliases.is_imported(func.id) else ()
        return [helper for helper in self.known.functions.get(name, {}).values() if self._reaches(call, scope, helper)]

    def _reaches(self, call: ast.Call, scope: Scope, helper: Helper) -> bool:
        """Whether ``x.check(...)`` can be the *helper* called ``check``: *x* is imported, made by an imported class, a fixture, or a test whose base is."""
        root, aliases = _root(call.func), self.mocks.aliases
        if root is None or aliases.is_imported(root.id):
            return root is not None
        if root.id in _SELF:
            inside = _class_of(scope)
            return any(aliases.is_imported(base.id) for base in map(_root, inside.bases if inside is not None else ()) if base is not None)
        if _param(root.id) in self.mocks.named(root.id, scope):
            return helper.beside_tests
        made_by = _root(value_behind(root, self.mocks.tree))
        return made_by is not None and aliases.is_imported(made_by.id)


def opens_a_database(call: ast.Call, aliases: ImportAliases) -> bool:
    """``sqlite3.connect(path)``, also renamed, imported by its name, or through the module that imported the driver (``store.sqlite3.connect``)."""
    *owner, last = (aliases.qualified_name(call.func) or "").split(".")
    return last in _CONNECTING_CALLS and not DRIVERS.isdisjoint(owner)


def _calls(node: ast.AST) -> "Iterator[ast.Call]":
    return (inner for inner in nodes_of(node, ast.Call))


def _asks_for(function: _Function) -> "set[str]":
    """The fixtures that *function* asks for, as parameters and through ``usefixtures``."""
    marks = [call for decorator in function.decorator_list for call in _calls(decorator) if final_name(call.func) == "usefixtures"]
    return {*_parameters(function), *(str(arg.value) for call in marks for arg in call.args if isinstance(arg, ast.Constant))}


def _on_a_database(function: _Function, aliases: ImportAliases, databases: "set[str]") -> bool:
    """Whether *function* opens a real database, or takes or calls one of *databases*, which do."""
    if not _asks_for(function).isdisjoint(databases):
        return True
    calls = list(_calls(function))
    if any(opens_a_database(call, aliases) or aliases.is_called(call, _ENGINES) for call in calls):
        return True
    return any(not databases.isdisjoint(aliases.defined_names(call)) for call in calls)


def database_functions(tree: ast.Module, known: "Collection[str]" = ()) -> "set[str]":
    """The functions and fixtures of *tree* that open a real database, by themselves or through another one; *known* holds those of other files."""
    aliases = ImportAliases.from_tree(tree)
    functions = [(fixture_name(node, aliases) or node.name, node) for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef)]
    found: "set[str]" = set()
    while True:
        more = {name for name, function in functions if name not in found and _on_a_database(function, aliases, {*known, *found})}
        if not more:
            return found
        found |= more


class SuiteFile:
    """One test file. *package* is its own, which its relative imports start from."""

    def __init__(self, tree: ast.Module, effects: Collection[str], helpers: Helpers, package: Optional[str] = None) -> None:
        self.tree, self.effects, self.helpers = tree, effects, helpers
        self.aliases = ImportAliases.from_tree(tree, package=package)

    @functools.cached_property
    def inspected(self) -> "set[str]":
        """The effects whose call this file inspects."""
        found = _Looking(Mocks(self.tree, self.effects, self.helpers.mocks), self.helpers).found
        asked = [name for function in nodes_of(self.tree, ast.FunctionDef, ast.AsyncFunctionDef) for name in _asks_for(function)]
        return found.union(*(self.helpers.inspecting.get(name, ()) for name in asked))

    def calls_into(self, module_names: Collection[str], node: Optional[ast.AST] = None) -> bool:
        """Whether *node*, or else the file, calls something of the module: ``store.save(...)``, ``save(...)`` after ``from pkg.store import save``."""
        targets = {self.aliases.qualified_name(call) or "" for call in _calls(node or self.tree)}
        return any(target == name or target.startswith(f"{name}.") for target in targets for name in module_names)

    @functools.cached_property
    def _tests_on_a_database(self) -> "list[_Function]":
        databases = {*self.helpers.databases, *database_functions(self.tree, self.helpers.databases)}
        found = []
        for scope in iter_scopes(self.tree):
            function = _function_of(scope)
            if function is None or not function.name.startswith("test"):
                continue
            inside = _class_of(scope)
            methods = [node for node in (inside.body if inside is not None else ()) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
            before = [method for method in methods if method.name in _SET_UPS]
            if any(_on_a_database(node, self.aliases, databases) for node in (function, *before)):
                found.append(function)
        return found

    def runs_on_a_database(self, module_names: Collection[str]) -> bool:
        """Whether ONE test both has a real database and calls into the module.

        A file-wide answer credited every module that the file imports whenever any fixture in it opened SQLite, including a module whose test only reads a
        constant."""
        return any(self.calls_into(module_names, function) for function in self._tests_on_a_database)

    def _replaced(self, root: ast.AST) -> "set[str]":
        """The dotted names that the code under *root* puts something else in the place of. A function that keeps the real opener (``real = sqlite3.connect``)
        stands a spy or a redirection in its place, not a mock."""
        found: "set[str]" = set()
        keeps = any(
            isinstance(node, ast.Assign) and isinstance(node.value, ast.Attribute) and node.value.attr in _CONNECTING_CALLS for node in walk(root)
        ) and root is not self.tree
        for node in nodes_of(root, ast.Attribute, ast.Call):
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):  # sqlite3.connect = fake
                found.add(self.aliases.qualified_name(node) or "")
            elif isinstance(node, ast.Call):
                for replaced in replaced_names(node, self.tree):
                    owner = replaced.owner if isinstance(replaced.owner, str) else self.aliases.qualified_name(replaced.owner)
                    found.add(f"{owner}.{replaced.name}")
        if keeps:
            found = {dotted for dotted in found if dotted.rpartition(".")[2] not in _CONNECTING_CALLS}
        return found | self._replaced_modules(root)

    def _replaced_modules(self, root: ast.AST) -> "set[str]":
        """The drivers that a statement about ``sys.modules`` names: ``monkeypatch.setitem(sys.modules, "psycopg2", fake)``."""
        about = [node for node in nodes_of(root, ast.Attribute) if isinstance(node, ast.Attribute) and self.aliases.qualified_name(node) == "sys.modules"]
        around = [parent for node in about for parent in (parent_of(self.tree, node),) if parent is not None]
        strings = {inner.value for node in around for inner in nodes_of(node, ast.Constant) if isinstance(inner, ast.Constant) and isinstance(inner.value, str)}
        return strings & DRIVERS

    def replaces_the_driver(self, module_names: Collection[str], roots: "Optional[Iterable[ast.AST]]" = None) -> bool:
        """Whether the code under *roots* (the whole file without them) mocks the database away: it replaces a driver, the driver's ``connect``, or the
        ``connect`` that the module imported from it."""
        for root in (self.tree,) if roots is None else roots:
            for dotted in self._replaced(root):
                owner, _, name = dotted.rpartition(".")
                if name in DRIVERS or (name in _CONNECTING_CALLS and (owner in module_names or not DRIVERS.isdisjoint(owner.split(".")))):
                    return True
        return False

    def runs_for_real(self, module_names: Collection[str]) -> bool:
        """Whether ONE test calls into the module and neither it, its fixtures nor its class replaces the driver. Where no test function calls the module
        directly, the file as a whole is asked."""
        functions = {}
        for scope in iter_scopes(self.tree):
            function = _function_of(scope)
            if function is not None:
                functions[function] = _class_of(scope)
        fixtures = {function.name: function for function in functions if any("fixture" in ast.dump(d) for d in function.decorator_list)}
        autouse = [function for function in fixtures.values() if any("autouse" in ast.dump(d) for d in function.decorator_list)]
        top = [node for node in self.tree.body if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        tests = [function for function in functions if function.name.startswith("test") and self.calls_into(module_names, function)]
        if not tests:
            return self.calls_into(module_names) and not self.replaces_the_driver(module_names)
        for function in tests:
            inside = functions[function]
            around: "list[ast.AST]" = [function, *top, *autouse, *(fixtures[name] for name in _parameters(function) if name in fixtures)]
            if inside is not None:
                around += [*inside.decorator_list, *(n for n in inside.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in _SET_UPS)]
            if not self.replaces_the_driver(module_names, around):
                return True
        return False
