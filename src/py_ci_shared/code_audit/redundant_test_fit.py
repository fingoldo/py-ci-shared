"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations
import logging

import ast
import hashlib
import re
from bisect import bisect_left
from collections import Counter
from .._core.unparse import unparse_stable
from collections.abc import Callable
from pathlib import Path
from typing import Optional, Union

from .._core.assignments import ASSIGNMENTS
from .._core.node_index import nodes_of, parent_of
from .._core.scopes import SCOPE_TYPES, own_nodes_list
from .._core.shared_helpers import argument, assigned, final_name, target_parts
from .._core import ImportAliases
from ._base import _rel, Finding, _arg_names, is_cached, is_test_file, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, walk_nodes

__all__ = ["scan_redundant_test_fit_calls"]

# --- redundant test computation (expensive fit re-run across test functions) -----
#
# A common test-suite authoring pattern: a module-level helper builds a
# deterministic synthetic dataset and/or fits a model (``_build_data(seed)``,
# ``_fit_selector(X, y, seed)``), and several ``test_*`` functions each
# independently call the SAME helper with the SAME literal arguments to derive
# a different assertion from the same underlying result. Since the call is
# deterministic (same function, same args -> same return value), every
# occurrence after the first is pure wasted computation -- confirmed in the
# wild as a 7-14x wall-clock cost on real MRMR biz_value test suites (mlframe,
# 2026-07-16) where a single ~15s-90s model fit was independently re-run by
# 3-10 sibling test functions in the same file for identical inputs.
#
# This scanner only looks at underscore-prefixed, module-level helper
# functions (the standard "_build_x / _fit_x local test helper" naming
# convention) so it never flags calls to third-party/stdlib functions where
# repeated identical calls are normal and cheap (``pd.DataFrame(...)``,
# ``np.zeros(...)``). A helper already decorated with ``@cache``/
# ``@lru_cache`` is skipped -- it has already been fixed.


# Calls a data factory may make while still being a data factory: constructing or mutating a literal
# container costs nothing, so their presence says nothing about expensiveness either way.
_CHEAP_CALLEES = frozenset(
    {
        "dict",
        "list",
        "set",
        "tuple",
        "str",
        "int",
        "float",
        "bool",
        "len",
        "range",
        "sorted",
        "update",
        "append",
        "extend",
        "copy",
        "add",
        "setdefault",
        "get",
        "format",
        "join",
    }
)


#: Fixtures of pytest that every test gets anew: what a helper makes of one belongs to that test.
_NEW_IN_EVERY_TEST = frozenset(
    {"tmp_path", "tmpdir", "monkeypatch", "request", "capsys", "capfd", "capsysbinary", "capfdbinary", "caplog", "recwarn", "mocker"}
)
#: What makes a random generator. Each draw gives something else, so the number of the draw belongs to the value.
_GENERATORS = frozenset({"default_rng", "RandomState", "Random", "Generator"})
#: The length at which the text of a value gives way to its digest.
_LONG_TEXT = 500
_TestFunction = Union[ast.FunctionDef, ast.AsyncFunctionDef]
#: A private helper function. ``_FakeConnection`` is a class: every test wants an object of its own.
_HELPER_NAME = re.compile(r"_+[^\W\dA-Z_]")

logger = logging.getLogger(__name__)


def _is_literal_data_factory(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True if this helper only assembles literal data - no computation an author would want shared.

    The pattern this scanner exists for is an EXPENSIVE deterministic call (a model fit, a synthetic-corpus
    build) re-run by sibling tests. A helper that fills in a dict literal and returns it is the opposite:
    microseconds, and re-running it is the POINT. Its return value is a fresh mutable object that each test
    then edits, so the remedy the finding recommends - `@cache`, or one shared fixture - would hand every
    test the same dict and let one test's mutation reach another. Flagging these does not merely add noise;
    acting on the advice introduces a bug, which is why the exemption belongs in the scanner rather than in
    each caller's baseline.
    """
    builds_a_literal_container = False
    for node in nodes_of(func_node, ast.Dict, ast.List, ast.Set, ast.Tuple, ast.Call):
        if isinstance(node, ast.Dict) and node.keys:
            builds_a_literal_container = True
        elif isinstance(node, (ast.List, ast.Set, ast.Tuple)) and node.elts:
            builds_a_literal_container = True
        elif isinstance(node, ast.Call):
            callee = node.func
            name = callee.attr if isinstance(callee, ast.Attribute) else callee.id if isinstance(callee, ast.Name) else None
            if name not in _CHEAP_CALLEES:
                return False
    # Constructing the container inline is what separates a data factory from a helper that merely LOOKS
    # cheap in a fixture: `def _build_data(seed): return seed` has no calls either, and it is exactly the
    # stub an expensive builder is reduced to in a test of this scanner. Requiring a literal keeps the
    # exemption to helpers whose whole output is data written out in the source.
    return builds_a_literal_container


def _iteration_bound_names(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Names bound by a `for` statement or a comprehension inside this function.

    A call whose argument is one of these takes a DIFFERENT value on every iteration, so two functions
    that each loop over their own data produce the same unparsed signature - `_resolves(x)` - while sharing
    no call at all. The check is for a deterministic repeat of ONE call, and its own docstring says "same
    literal args"; a loop variable is the opposite of a literal. Requiring literals outright would be too
    strong, because a module-level constant passed by name IS the same value in both callers and that is a
    genuine duplicate; binding-by-iteration is the precise distinction.
    """
    bound: set[str] = set()
    for node in nodes_of(func_node, ast.For, ast.AsyncFor, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp):
        targets = []
        if isinstance(node, (ast.For, ast.AsyncFor)):
            targets = [node.target]
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            targets = [gen.target for gen in node.generators]
        for target in targets:
            bound |= {n.id for n in nodes_of(target, ast.Name) if isinstance(n, ast.Name)}
    return bound


def _enclosing_test_functions(tree: ast.Module) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Every ``def test_*`` / ``async def test_*`` at module or class level (pytest discovery convention)."""
    return [node for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef) if node.name.startswith("test_")]


class _CannotCompareError(Exception):
    """The call cannot be compared with one of another test: its result depends on more than the text of this test shows in one place."""


def _parametrized(test: "_TestFunction") -> "dict[str, ast.expr]":
    """The arguments that ``@pytest.mark.parametrize`` fills, each with the values it gets."""
    given: dict[str, ast.expr] = {}
    for mark in test.decorator_list:
        names, values = (argument(mark, 0, "argnames"), argument(mark, 1, "argvalues")) if isinstance(mark, ast.Call) else (None, None)
        if names is None or values is None or final_name(getattr(mark, "func", mark)) != "parametrize":
            continue
        listed = [str(item.value) for item in getattr(names, "elts", [names]) if isinstance(item, ast.Constant)]
        given.update({name.strip(): _item(values, place) for place, name in enumerate(",".join(listed).split(","))})
    return given


def _item(value: ast.expr, place: int) -> ast.expr:
    return ast.Subscript(value=value, slice=ast.Constant(place), ctx=ast.Load())


def _changed_names(nodes: "list[ast.AST]") -> "set[str]":
    """The names whose object the test changes: ``X[0] = nan``, ``config.depth = 3``, ``rows.append(row)``, ``shuffle(X)``."""
    changed: set[str] = set()
    for node in nodes:
        if isinstance(node, (ast.Subscript, ast.Attribute)) and not isinstance(node.ctx, ast.Load):
            changed.update(part.id for part in nodes_of(node.value, ast.Name))
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and not (final_name(node.value.func) or "").startswith(("assert", "print")):
            changed.update(part.id for part in nodes_of(node.value, ast.Name))
    return changed


def _fixtures_of_its_class(test: "_TestFunction", tree: ast.Module) -> "dict[str, ast.expr]":
    """The arguments of *test* that a fixture of its own class fills; another class has another fixture of the same name."""
    owner = parent_of(tree, test)
    methods = {stmt.name for stmt in owner.body if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))} if isinstance(owner, ast.ClassDef) else set()
    return {name: ast.Name(f"{getattr(owner, 'name', '')}.{name}", ctx=ast.Load()) for name in methods.intersection(_arg_names(test))}


def _local_values(test: "_TestFunction", nodes: "list[ast.AST]", tree: ast.Module) -> "dict[str, Optional[ast.expr]]":
    """Each name the test binds: its value when the test gives it exactly one and leaves that alone, else ``None``."""
    values: dict[str, Optional[ast.expr]] = {**_fixtures_of_its_class(test, tree), **_parametrized(test)}
    plain: set[int] = {id(part) for node in nodes if isinstance(node, ast.comprehension) for part in walk_nodes(node.target)}  # a scope of its own
    for target, value in (pair for node in nodes if isinstance(node, ASSIGNMENTS) for pair in assigned(node)):
        for place, part in enumerate(target_parts(target)):
            plain.add(id(part))
            if isinstance(part, ast.Name):
                values[part.id] = None if part.id in values else value if part is target else _item(value, place)
    for node in nodes:
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load) and id(node) not in plain:
            values[node.id] = None  # a loop, a ``with``, ``+=``, ``del``
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            values[node.name] = None
    return {**values, **dict.fromkeys(_changed_names(nodes) & values.keys())}


def _copied(node: ast.AST) -> ast.AST:
    """A copy of an expression for its text, with the place that a name stands at: a tenth of the work of ``copy.deepcopy``."""
    made = node.__class__.__new__(node.__class__)
    for field in node._fields:
        value = getattr(node, field, None)
        if isinstance(value, list):
            value = [_copied(item) if isinstance(item, ast.AST) else item for item in value]
        elif isinstance(value, ast.AST) and value._fields:
            value = _copied(value)
        setattr(made, field, value)
    if isinstance(node, ast.Name) and hasattr(node, "lineno"):
        ast.copy_location(made, node)
    return made


class _TestValues(ast.NodeTransformer):
    """Puts what the test assigned to a local name in the place of the name, so that two tests that make the same call make the same text.

    ``_fit(X, y)`` is one computation in two tests when both made ``X`` and ``y`` the same way, whatever they call them. ``seed`` is another
    argument in a test with another ``seed = 7``, and a name whose value is built in several steps stands for nothing that could be compared."""

    def __init__(self, test: "_TestFunction", nodes: "list[ast.AST]", tree: ast.Module) -> None:
        self._values = _local_values(test, nodes, tree)
        self._loads = sorted((node.id, node.lineno, node.col_offset) for node in nodes if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load))
        self._made: dict[str, ast.expr] = {}
        self._open: set[str] = set()

    def spelled(self, node: ast.expr) -> ast.expr:
        """A copy of *node* with the values in place of the names; raises ``_CannotCompareError`` when one cannot be told."""
        return self.visit(_copied(node))  # type: ignore[no-any-return]

    def visit_Name(self, node: ast.Name) -> ast.expr:
        if node.id in _NEW_IN_EVERY_TEST:
            raise _CannotCompareError
        if node.id not in self._values or not isinstance(node.ctx, ast.Load):
            return node
        value = self._values[node.id]
        if value is None:
            raise _CannotCompareError
        if node.id not in self._made:
            if node.id in self._open:  # ``x = f(x)`` with a parameter ``x``
                raise _CannotCompareError
            self._open.add(node.id)
            self._made[node.id] = _shortened(self.spelled(value))
        made = self._made[node.id]
        if isinstance(value, ast.Call) and final_name(value.func) in _GENERATORS:
            draws = bisect_left(self._loads, (node.id, node.lineno, node.col_offset)) - bisect_left(self._loads, (node.id,))
            return _item(made, draws)
        return made


def _shortened(node: ast.expr) -> ast.expr:
    """*node*, or a name made of the digest of its text when that is long: a value built from a value built from a value would grow without end."""
    text = unparse_stable(node)
    return node if len(text) < _LONG_TEXT else ast.Name(f"digest_{hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()}", ctx=ast.Load())


def _call_signature(call: ast.Call, values: _TestValues) -> str | None:
    """The call of a bare local name with every argument spelled out, or None for another call and for one that cannot be compared
    (only an underscore-prefixed ``_helper(...)`` is judged, never ``df.fit()``: those are method calls, not the module-level helper
    pattern this scanner targets)."""
    if not isinstance(call.func, ast.Name) or not call.func.id.startswith("_"):
        return None
    try:
        # ast.unparse is available on every supported Python (requires-python >=3.9). The signature is only ever compared for EQUALITY.
        return unparse_stable(values.spelled(call))
    except _CannotCompareError:
        return None
    except (ValueError, RecursionError) as exc:
        # ast.unparse raises ValueError on a handful of unsupported/exotic node shapes; a
        # pathologically deep expression could hit RecursionError. Neither is a scanner bug --
        # skip just this one call site rather than crash the whole scan.
        logger.debug("_call_signature: call site cannot be unparsed, skipped: %s: %s", type(exc).__name__, exc)
        return None


def _handles_of_a_pass(tree: ast.Module) -> "set[str]":
    """The names that ``_facts = gates.add(collect, ROOT)`` gives at module level: ``SharedPass.add`` runs the check once and its handle keeps the answer.
    The ``add`` of a set gives None, so nobody can call a name that it was assigned to."""
    return {
        target.id
        for stmt in tree.body
        for target, value in assigned(stmt)
        if isinstance(target, ast.Name) and isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "add" and value.args
    }


def _exempt_helper_names(tree: ast.Module) -> "Callable[[str], bool]":
    """A predicate over helper names: some function of the name is cached or only assembles literal data, or it is a handle.

    Judged lazily (a walk of the function's body) and once per name, for a name a test actually calls, instead of for every function of the file."""
    functions_named: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for fn in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        functions_named.setdefault(fn.name, []).append(fn)
    exempt: dict[str, bool] = dict.fromkeys(_handles_of_a_pass(tree), True)

    def is_cached_name(name: str) -> bool:
        if name not in exempt:
            exempt[name] = any(is_cached(fn, ImportAliases.from_tree(tree)) or _is_literal_data_factory(fn) for fn in functions_named.get(name, ()))
        return exempt[name]

    return is_cached_name


def _made_for_their_effect(nodes: "list[ast.AST]") -> "set[int]":
    """The calls that are statements of their own: nobody uses their result, so there is none to share."""
    alone = [node.value for node in nodes if isinstance(node, ast.Expr)]
    return {id(value.value if isinstance(value, ast.Await) else value) for value in alone}


def _tests_that_may_share_a_helper(tests: "list[_TestFunction]") -> "list[_TestFunction]":
    """The tests that hold a call of a private helper which another of them calls too, nested functions included: a cheap look that leaves few of them."""
    helpers = [
        {call.func.id for call in nodes_of(test, ast.Call) if call.func.__class__ is ast.Name and _HELPER_NAME.match(call.func.id)}  # type: ignore[attr-defined]
        for test in tests
    ]
    callers = Counter(name for called in helpers for name in called)
    return [test for test, called in zip(tests, helpers) if any(callers[name] > 1 for name in called)]


def _literal_call_occurrences(tree: ast.Module) -> "dict[str, list[tuple[str, ast.Call]]]":
    """``{call signature: [(test name, call), ...]}`` for the helper calls inside test functions whose arguments are known."""
    test_functions = _enclosing_test_functions(tree)
    if len(test_functions) < 2:
        return {}  # a finding is one call made from two different tests of the file
    asked = _tests_that_may_share_a_helper(test_functions)
    if not asked:
        return {}
    is_cached_name = _exempt_helper_names(tree)
    helper_calls: "list[tuple[_TestFunction, list[ast.AST], list[ast.Call]]]" = []
    callers: "dict[str, set[str]]" = {}  # helper -> the names of the tests that call it
    for test_fn in asked:
        nodes = own_nodes_list(test_fn.body, SCOPE_TYPES)
        calls = [node for node in nodes if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and _HELPER_NAME.match(node.func.id)]
        helper_calls.append((test_fn, nodes, calls))
        for call in calls:
            callers.setdefault(call.func.id, set()).add(test_fn.name)  # type: ignore[attr-defined]  # a bare name, see ``calls``
    shared = {name for name, tests in callers.items() if len(tests) > 1 and not is_cached_name(name)}
    occurrences: dict[str, list[tuple[str, ast.Call]]] = {}
    for test_fn, nodes, every_call in helper_calls:
        calls = [call for call in every_call if call.func.id in shared]  # type: ignore[attr-defined]
        if not calls:
            continue
        loop_bound, for_effect, values = _iteration_bound_names(test_fn), _made_for_their_effect(nodes), _TestValues(test_fn, nodes, tree)
        for call in sorted(calls, key=lambda node: (node.lineno, node.col_offset)):
            if id(call) in for_effect or any(isinstance(part, ast.Name) and part.id in loop_bound for part in walk_nodes(call)):
                continue
            signature = _call_signature(call, values)
            if signature is not None:
                occurrences.setdefault(signature, []).append((test_fn.name, call))
    return occurrences


def _duplicate_call_findings(rel: str, src_lines: list[str], occurrences: "dict[str, list[tuple[str, ast.Call]]]") -> list[Finding]:
    """One Low finding per call signature made from two or more distinct test functions."""
    findings: list[Finding] = []
    for hits in occurrences.values():
        distinct_tests = {name for name, _ in hits}
        if len(distinct_tests) < 2:
            continue
        _last_test, last = hits[-1]
        findings.append(
            Finding(
                check="redundant_test_fit_call",
                severity="Low",
                file=rel,
                line=last.lineno,
                snippet=_line_text(src_lines, last.lineno),
                detail=(
                    f"identical call `{unparse_stable(last)}` made from {len(distinct_tests)} different test "
                    f"functions ({', '.join(sorted(distinct_tests))}) -- deterministic, so every "
                    f"call after the first recomputes the same result. Consider a module-level "
                    f"@cache-decorated wrapper shared across the test functions."
                ),
            )
        )
    return findings


def scan_redundant_test_fit_calls(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find identical ``_helper(same, literal, args)`` calls made from 2+ DIFFERENT ``test_*``
    functions in the same file -- a strong signal that a deterministic, expensive computation
    (synthetic-data build, model fit) is being redundantly recomputed instead of shared via a
    module-level ``@cache``.

    Only underscore-prefixed, module-level (non-method) helper calls are considered; a helper
    already decorated with ``@cache``/``@lru_cache`` is skipped (already fixed). A local name counts as
    what the test assigned to it, so ``_fit(X)`` in two tests is one call only when both made ``X`` the
    same way. Left out are calls that nobody can share: one whose result is dropped, one that makes an
    object of a class (``_FakeConnection()``), one on a fixture that is new in every test (``tmp_path``),
    and one on a value that the test builds in several steps. Files are
    restricted to the pytest test-discovery naming convention (``test_*.py`` / ``*_test.py``) --
    this pattern is meaningless outside test suites.

    Severity: Low (a performance/efficiency signal, not a correctness bug -- the duplicate
    computation is wasteful but produces the SAME deterministic result each time).
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        if not is_test_file(py, root):
            return
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)

        occurrences = _literal_call_occurrences(tree)
        findings.extend(_duplicate_call_findings(rel, src_lines, occurrences))

    each_py_file(root, exclude_dirs, visit)
    return findings
