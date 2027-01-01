"""Shared check: an optional parameter tested for truth rather than for absence.

A parameter annotated ``int | None`` (or ``float | None``, ``str | None``, ``Optional[int]``)
has THREE states its author cares about: absent, zero-ish, and set. Writing ``if limit:``
collapses the first two, and the collapse is silent -- the code reads as though it handles
the default, and it does, by treating a deliberate 0 as "not given".

Two real instances, both from glossum:

* ``mwe_importer.import_file(limit: int | None)`` guarded its read with ``if limit and
  lines_read >= limit``. ``--limit 0`` therefore skipped the guard and read a multi-GB dump
  to EOF -- the opposite of what the caller asked for (2026-09-05 wave, 01-F4).
* ``word_selector`` scored difficulty with ``if sense.frequency_rank:``, so rank 0 -- the
  single most frequent word in the corpus, a legitimate value -- was treated as "unknown"
  and given the neutral 0.5 instead of the near-zero it had earned (2026-08-02 wave).

The check is deliberately limited to NUMERIC and string optionals. A ``list | None`` or a
``dict | None`` tested for truth is usually intentional ("empty or missing, same thing"),
and reporting those would drown the signal.

Usage::

    from py_ci_shared.optional_truthiness import assert_optionals_test_for_none

    def test_no_optional_is_tested_for_truth():
        assert_optionals_test_for_none(files=sorted(PKG.rglob("*.py")), repo_root=REPO)

Optionals carried on ``self`` (``follow_attributes=True``, the default): a class whose ``__init__`` stores a parameter
annotated ``Optional[int|float|Decimal]`` as ``self.<attr>``, or declares a class-level field with that annotation
(dataclass, pydantic), makes ``self.<attr>`` an optional number in every method; a truth test of ``self.<attr>``, of
``getattr(self, "<attr>", ...)`` or of a local bound from either is reported, and so is one hop of forwarding: such a
value passed as ``f(..., name=value)`` (or in ``name``'s position) to a function defined once in the scanned files,
which tests ``name`` for truth. Found by mlframe 1256fff4d (``max_runtime_mins=0`` / ``max_refits=0`` ran RFECV
unbounded: the budget was read as ``max_runtime_mins = self.max_runtime_mins`` and tested ``if max_runtime_mins:``,
and ``max_refits`` was forwarded to helpers that tested it). Precision rules, measured on mlframe: only attribute
names that read as a budget of something consumed (:data:`BOUND_NAMES`); and a method of a class that defines the
attribute itself is judged on that class's annotation alone, while a mixin or a module-level ``def f(self, ...)``
asks the classes nearest its file and needs them all to agree. A validation that rejects 0 in ``__init__`` does not
excuse a site: ``set_params`` bypasses it (the reason 1256fff4d fixed ``max_refits`` although ``__init__`` checks it).
"""

from __future__ import annotations
from ._core.folders import files_there
from ._core.packed import LateDict
from ._core.node_index import nodes_of
from ._core.source import resolve_cached
from ._core.scan import unparsed_listing
from ._core.outcome import entries_word

import ast
from ._core.unparse import unparse_stable
import logging
import functools
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional, Union

from ._core import ImportAliases, ParsedFile, ScanResult, SourceError, parse_file, relative_posix, tree_memo
from ._core.call_names import func_name as _call_name
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scopes import SCOPE_TYPES, body_nodes, scope_nodes, statement_nodes
from ._core.shared_helpers import ASSIGNMENTS, assigned, union_members
from ._core.scan import SourceProblem

__all__ = ["BOUND_NAMES", "assert_optionals_test_for_none", "find_attribute_truthiness_tests", "find_truthiness_tests", "finding_key"]

logger = logging.getLogger(__name__)

# Types where 0 is a value a caller can legitimately mean, distinct from absence.
#
# Numbers only, and the members are matched EXACTLY. `str | None` was included at first and
# produced 159 findings on one repo, nearly all of them `if lang:` -- an empty language code
# is not a meaningful value, so collapsing it with absence is correct there. Substring
# matching also mis-read `dict[str, int] | None` as an optional int. Both were noise around
# a signal worth keeping sharp.
_MEANINGFUL_FALSY = frozenset({"int", "float", "Decimal"})

_FuncLike = Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda]
_LINE = re.compile(r"^(?P<path>.*?):\d+: ")


def _optional_of_meaningful_falsy(annotation: ast.AST | None, aliases: ImportAliases) -> bool:
    """True for ``int | None``, ``Optional[float]``, ``Union[Decimal, None]``, ``Annotated[int | None, ...]``."""
    if annotation is None:
        return False
    members = [m.strip().split(".")[-1] for m in union_members(annotation, aliases)]
    return "None" in members and any(m in _MEANINGFUL_FALSY for m in members)


def _all_params(fn: _FuncLike) -> "list[ast.arg]":
    args = fn.args
    extra = [a for a in (args.vararg, args.kwarg) if a is not None]
    return list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs) + extra


def _optional_params(fn: "ast.FunctionDef | ast.AsyncFunctionDef", aliases: ImportAliases) -> set[str]:
    return {a.arg for a in _all_params(fn) if _optional_of_meaningful_falsy(a.annotation, aliases)}


_TESTING = (ast.If, ast.While, ast.IfExp, ast.Assert, ast.BoolOp, ast.comprehension, ast.UnaryOp)


def _testing_nodes(fn: _FuncLike) -> "list[ast.AST]":
    """The nodes of *fn*'s body that read an operand for truth (what :func:`_tests_in` knows)."""
    return tree_memo(fn, "optional_truthiness.testing", lambda: [node for node in body_nodes(fn) if isinstance(node, _TESTING)])


_DEFINITIONS = frozenset(SCOPE_TYPES)


def _nested(fn: ast.AST) -> "list[_FuncLike]":
    """Functions and lambdas defined directly inside *fn* (through any non-function nesting, classes included); found once per function (do not mutate)."""

    def build() -> "list[_FuncLike]":
        out: "list[_FuncLike]" = []
        for node in [node for node in scope_nodes(fn) if node.__class__ in _DEFINITIONS]:
            if isinstance(node, ast.ClassDef):
                out.extend(_nested(node))
            else:
                out.append(node)  # type: ignore[arg-type]
        return out

    return tree_memo(fn, "optional_truthiness.nested", build)


def _truth_tested(expr: ast.AST) -> Iterator[ast.AST]:
    """Operands *expr* reads for truth: itself, through ``not`` and ``and``/``or``."""
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        yield from _truth_tested(expr.operand)
    elif isinstance(expr, ast.BoolOp):
        for value in expr.values:
            yield from _truth_tested(value)
    else:
        yield expr


def _tests_in(node: ast.AST) -> "list[ast.AST]":
    if isinstance(node, (ast.If, ast.While, ast.IfExp, ast.Assert)):
        return [node.test]
    if isinstance(node, ast.BoolOp):
        return list(node.values)
    if isinstance(node, ast.comprehension):
        return list(node.ifs)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return [node.operand]
    return []


_COMPARE_AT_ZERO = {
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
}


def _number(node: ast.AST) -> "float | None":
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        inner = _number(node.operand)
        return None if inner is None else (-inner if isinstance(node.op, ast.USub) else inner)
    return None


def _holds_at_zero(compare: ast.AST, name: str) -> "bool | None":
    """What ``name <op> constant`` (or ``constant <op> name``) evaluates to when *name* is 0; None for any other shape."""
    if not (isinstance(compare, ast.Compare) and len(compare.ops) == 1 and type(compare.ops[0]) in _COMPARE_AT_ZERO):
        return None
    left, right, op = compare.left, compare.comparators[0], _COMPARE_AT_ZERO[type(compare.ops[0])]
    if isinstance(left, ast.Name) and left.id == name and _number(right) is not None:
        return bool(op(0.0, _number(right)))
    if isinstance(right, ast.Name) and right.id == name and _number(left) is not None:
        return bool(op(_number(left), 0.0))
    return None


def _zero_handled(fn: _FuncLike) -> "set[int]":
    """Truth tests whose collapse of 0 with None is spelled out by a sibling comparison: in ``not x or x <= 0`` 0 takes
    the same branch the comparison sends it to, and so it does in ``x and x > 0``. Returns the ids of those ``x`` nodes."""
    out: set[int] = set()
    for node in _testing_nodes(fn):
        if not isinstance(node, ast.BoolOp):
            continue
        is_or = isinstance(node.op, ast.Or)
        for value in node.values:
            negated = isinstance(value, ast.UnaryOp) and isinstance(value.op, ast.Not)
            target = value.operand if isinstance(value, ast.UnaryOp) and negated else value
            if not isinstance(target, ast.Name) or negated != is_or:
                continue
            # `not x or ...` treats 0 as True; `x and ...` treats 0 as False. A sibling comparison that agrees at 0 says so.
            if any(_holds_at_zero(other, target.id) is is_or for other in node.values if other is not value):
                out.add(id(target))
    return out


def _message(rel: str, line: int, name: str) -> str:
    return (
        f"{rel}:{line}: `{name}` is an optional number tested for "
        f"TRUTH; 0 is a value a caller can mean, and this reads it as absent. Use "
        f"`{name} is not None`."
    )


def _scan_function(fn: _FuncLike, inherited: "frozenset[str]", rel: str, out: "list[str]", aliases: ImportAliases) -> None:
    own = {a.arg for a in _all_params(fn)}
    optional = (set(inherited) - own) | (_optional_params(fn, aliases) if not isinstance(fn, ast.Lambda) else set())
    seen: set[int] = _zero_handled(fn) if optional else set()
    if optional:
        for node in _testing_nodes(fn):
            for tested in _tests_in(node):
                for expr in _truth_tested(tested):
                    if isinstance(expr, ast.Name) and expr.id in optional and id(expr) not in seen:
                        seen.add(id(expr))
                        out.append(_message(rel, expr.lineno, expr.id))
    for inner in _nested(fn):
        _scan_function(inner, frozenset(optional), rel, out, aliases)


def _rel_of(path: Path, repo_root: Optional[Path]) -> str:
    return relative_posix(path, repo_root) if repo_root is not None else path.name


def _truthiness_of(tree: ast.Module, rel: str) -> list[str]:
    """What :func:`find_truthiness_tests` reports for the file of *tree*."""
    out: list[str] = []
    aliases = ImportAliases.from_tree(tree)
    for node in tree.body:
        for fn in [node] if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else _nested(node):
            _scan_function(fn, frozenset(), rel, out, aliases)
    return sorted(out)


def _unparsed_problem(path: Path, rel: str) -> str:
    """The finding for a path that the pass could not be given (no such file): what reading it says."""
    try:
        parse_file(path)
    except SourceError as exc:
        logger.debug("could not parse file, reported as a problem: %s", type(exc).__name__)
        return f"{rel}:{(exc.line if exc.line is not None else 1)}: {exc.kind}: {exc.message}"
    raise AssertionError(f"{path} appeared while the check was running")


def _files_check(paths: "list[Path]", of_file: "Callable[[ParsedFile], Any]", report: "Callable[[list[Any]], Any]") -> FileCheck:
    """A check over exactly *paths*: ``report`` gets, for each of them in the order given (repeats too), what *of_file* said, or the
    :class:`~py_ci_shared._core.source.SourceProblem` of a file that cannot be parsed, or None for one that is no file."""
    got: "LateDict[Path, Any]" = LateDict()

    def visit(parsed: ParsedFile) -> None:
        got[resolve_cached(parsed.path)] = of_file(parsed)

    def finish(scan: ScanResult) -> Any:
        got.update({resolve_cached(problem.path): problem for problem in scan.unparsed})
        return report([got.get(resolve_cached(path)) for path in paths])

    return FileCheck(files_there(paths), visit, finish, min_files=0)


def _findings_of(path: Path, rel: str, got: Any) -> list[str]:
    if got is None:
        return [_unparsed_problem(path, rel)]
    if isinstance(got, SourceProblem):
        return [f"{rel}:{(got.line if got.line is not None else 1)}: {got.kind}: {got.message}"]
    return list(got)


def _find_check(path: Path, *, repo_root: Optional[Path] = None) -> FileCheck:
    rel = _rel_of(path, repo_root)
    return _files_check([path], lambda parsed: _truthiness_of(parsed.tree, rel), lambda got: _findings_of(path, rel, got[0]))


@checked_per_file(_find_check)
def find_truthiness_tests(path: Path, *, repo_root: Optional[Path] = None) -> list[str]:
    """Report ``if param:`` / ``not param`` / ``param and ...`` (in ``if``, ``while``, ``assert``, a conditional
    expression or a comprehension filter) where *param* is an optional number.

    Paths are relative to *repo_root* when given (the file name otherwise, as before). A file that cannot be read
    or parsed is reported as ``<path>:<line>: unparsable: ...`` rather than skipped. Identical findings are all kept.
    """
    return run_check(_find_check(path, repo_root=repo_root))


# --- optionals carried on ``self`` and forwarded one hop (``follow_attributes``) --------------------------------------

BOUND_NAMES = re.compile(
    r"(?:^|_)(?:budget|timeout|deadline)(?:_|$)"
    r"|(?:^|_)(?:max|min|limit)_(?:\w+_)?(?:runtime|time|mins|minutes|secs|seconds|hours|refits|iters|iterations|evals|trials"
    r"|rounds|epochs|steps|retries|attempts|calls|requests|tokens)(?:_|$)",
    re.IGNORECASE,
)
"""Attribute names that read as a budget of something consumed (time, iterations, calls, tokens), where 0 means "stop
now". A size cap (``max_nfeatures``, ``max_train_size``, ``max_categorical_cardinality``) is left out: there 0 asks for
an empty result, and the project often defines it as "disabled" (``x is not None and x != 0``). So is a known total
(``total_iterations``). Measured on mlframe master: with every ``Optional`` number on ``self`` the attribute pass
reported 9 sites, 3 of them real zero-budget bugs; with this pattern it reports exactly those 3."""


@dataclass(eq=False)  # one per class of the corpus
class _ClassModel:
    owned: "set[str]" = field(default_factory=set)  # attrs the class assigns or declares
    verdict: "dict[str, bool]" = field(default_factory=dict)  # attr -> optional number?


@dataclass
class _AttrModel:
    """What the corpus says about each ``self.<attr>`` across classes, and the functions that a value can be forwarded to."""

    typed: "dict[str, list[tuple[str, bool]]]" = field(default_factory=dict)  # attr -> (rel, verdict) per typed definition
    funcs: "dict[str, list[_Def]]" = field(default_factory=dict)  # def name -> the module-level functions and methods of that name

    def qualifies(self, attr: str, cls: "Optional[_ClassModel]", rel: str, bound: "re.Pattern[str]") -> bool:
        """A class that defines *attr* answers for its own methods. A mixin method or a module-level ``def f(self)``
        asks the classes nearest to its file (same directory, then each parent), and only when all of those agree."""
        if not bound.search(attr):
            return False
        if cls is not None and attr in cls.owned:
            return cls.verdict.get(attr, False)
        defs = self.typed.get(attr, [])
        parts = rel.split("/")[:-1]
        for depth in range(len(parts), -1, -1):
            prefix = "/".join(parts[:depth])
            near = [ok for where, ok in defs if not prefix or where.startswith(prefix + "/")]
            if near:
                return all(near)
        return False


def _self_name(fn: _FuncLike, in_class: bool) -> "Optional[str]":
    """The instance parameter: the first positional of a method, or of a module-level ``def f(self, ...)``."""
    if isinstance(fn, ast.Lambda):
        return None
    positional = list(fn.args.posonlyargs) + list(fn.args.args)
    if not positional:
        return None
    decorators = {unparse_stable(d).split(".")[-1] for d in fn.decorator_list}
    if in_class and not decorators & {"staticmethod", "classmethod"}:
        return positional[0].arg
    return "self" if positional[0].arg == "self" else None


def _self_assignments(fn: "ast.FunctionDef | ast.AsyncFunctionDef", me: "Optional[str]") -> "Iterator[tuple[str, Optional[ast.AST], Optional[ast.AST]]]":
    """``(attr, annotation, value)`` for every ``<me>.attr = ...``, ``<me>.attr: T = ...`` and ``<me>.attr: T`` in *fn*, unpacking
    (``<me>.a, <me>.b = a, b``) included."""
    for node in nodes_of(fn, *ASSIGNMENTS):
        annotation = node.annotation if isinstance(node, ast.AnnAssign) else None
        pairs: "list[tuple[ast.AST, Optional[ast.AST]]]" = [(node.target, node.value)] if isinstance(node, ast.AnnAssign) else [*assigned(node)]
        for target, value in pairs:
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == me:
                yield target.attr, annotation, value


def _init_verdict(
    annotation: "Optional[ast.AST]", value: "Optional[ast.AST]", params: "dict[str, Optional[ast.expr]]", aliases: ImportAliases
) -> "Optional[bool]":
    """Whether an ``__init__`` assignment types the attribute as an optional number; None when it does not type it."""
    if annotation is not None:
        return _optional_of_meaningful_falsy(annotation, aliases)
    if isinstance(value, ast.Name) and value.id in params:
        return _optional_of_meaningful_falsy(params[value.id], aliases)
    return None


def _model_class(cls: ast.ClassDef, aliases: ImportAliases, typed_attrs: "list[tuple[str, bool]]") -> _ClassModel:
    model = _ClassModel()

    def typed(attr: str, ok: bool) -> None:
        model.owned.add(attr)
        typed_attrs.append((attr, ok))
        model.verdict[attr] = model.verdict.get(attr, False) or ok

    for stmt in cls.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            typed(stmt.target.id, _optional_of_meaningful_falsy(stmt.annotation, aliases))
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        params = {a.arg: a.annotation for a in _all_params(stmt)}
        for attr, annotation, value in _self_assignments(stmt, _self_name(stmt, True)):
            model.owned.add(attr)
            ok = _init_verdict(annotation, value, params, aliases) if stmt.name == "__init__" else None
            if ok is not None:
                typed(attr, ok)
    return model


#: The attributes that an expression can be carrying, oldest first: the last one that qualifies, once every class is known, is the one it carries.
_Carried = tuple[str, ...]


@dataclass
class _Scope:
    cls: "Optional[ast.ClassDef]"
    selves: "frozenset[str]"
    carried: "dict[str, _Carried]"  # local name -> what it was bound from


class _Follow(NamedTuple):
    """A call that may hand a carried value on."""

    called: str
    on_attribute: bool  # ``x.f(...)``
    keywords: "list[tuple[str, _Carried]]"
    positional: "list[_Carried]"  # () for a starred argument too


@dataclass
class _Site:
    """What one function of a class, or of the module, may report."""

    cls: "Optional[_ClassModel]"
    tests: "list[tuple[int, str, _Carried, bool]]"  # (line, expression, what it carries, it is a local name)
    calls: "list[_Follow]"


class _Def(NamedTuple):
    """A function that a value can be forwarded into."""

    rel: str
    positional: "list[str]"
    optional: "dict[str, bool]"  # parameter -> annotated as an optional number
    tested: "dict[str, list[int]]"  # parameter -> the lines where it is tested for truth, nested functions included


class _FileModel(NamedTuple):
    rel: str
    typed: "list[tuple[str, bool]]"
    defs: "list[tuple[str, _Def]]"
    sites: "list[_Site]"


def _carried_by(expr: ast.AST, scope: _Scope, bound: "re.Pattern[str]") -> _Carried:
    """The attributes *expr* reads when it is a number carried on self: ``self.x``, ``getattr(self, "x", ...)``
    or a local bound from either."""
    if isinstance(expr, ast.Name):
        return scope.carried.get(expr.id, ())
    attr: Optional[str] = None
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and expr.value.id in scope.selves:
        attr = expr.attr
    elif isinstance(expr, ast.Call) and _call_name(expr.func) == "getattr" and isinstance(expr.func, ast.Name) and len(expr.args) >= 2:
        owner, name = expr.args[0], expr.args[1]
        if isinstance(owner, ast.Name) and owner.id in scope.selves and isinstance(name, ast.Constant) and isinstance(name.value, str):
            attr = name.value
    return (attr,) if attr is not None and bound.search(attr) else ()


def _truth_tests_of(fn: _FuncLike, match: "Callable[[ast.AST], Optional[str]]") -> "Iterator[tuple[ast.AST, str]]":
    skipped = _zero_handled(fn)
    for node in _testing_nodes(fn):
        for tested in _tests_in(node):
            for expr in _truth_tested(tested):
                attr = match(expr)
                if attr is not None and id(expr) not in skipped:
                    skipped.add(id(expr))
                    yield expr, attr


def _tested_params(fn: _FuncLike) -> "dict[str, list[int]]":
    """For each name that *fn*, or a function nested in it that does not rebind it, tests for truth: the lines of the tests."""
    out: "dict[str, list[int]]" = {}
    for expr, name in _truth_tests_of(fn, lambda e: e.id if isinstance(e, ast.Name) else None):
        out.setdefault(name, []).append(getattr(expr, "lineno", 1))
    for inner in _nested(fn):
        rebound = {a.arg for a in _all_params(inner)}
        for name, lines in _tested_params(inner).items():
            if name not in rebound:
                out.setdefault(name, []).extend(lines)
    return out


def _add_truth_tests(fn: _FuncLike, scope: _Scope, bound: "re.Pattern[str]", site: _Site) -> None:
    skipped = _zero_handled(fn)
    for node in _testing_nodes(fn):
        for tested in _tests_in(node):
            for expr in _truth_tested(tested):
                carried = _carried_by(expr, scope, bound)
                if carried and id(expr) not in skipped:
                    skipped.add(id(expr))
                    site.tests.append((getattr(expr, "lineno", 1), unparse_stable(expr), carried, isinstance(expr, ast.Name)))


def _add_calls(nodes: "list[ast.AST]", scope: _Scope, aliases: ImportAliases, bound: "re.Pattern[str]", site: _Site) -> None:
    for node in nodes:
        if isinstance(node, ast.Call) and (node.keywords or node.args):
            keywords = [(kw.arg, carried) for kw in node.keywords if kw.arg and (carried := _carried_by(kw.value, scope, bound))]
            positional = [() if isinstance(arg, ast.Starred) else _carried_by(arg, scope, bound) for arg in node.args]
            if keywords or any(positional):
                site.calls.append(_Follow(aliases.called(node) or "", isinstance(node.func, ast.Attribute), keywords, positional))


def _collect_sites(fn: _FuncLike, scope: _Scope, model: "Optional[_ClassModel]", aliases: ImportAliases, bound: "re.Pattern[str]", out: "list[_Site]") -> None:
    params = {a.arg for a in _all_params(fn)}
    selves = set(scope.selves) - params
    me = _self_name(fn, scope.cls is not None and any(fn is s for s in scope.cls.body))
    if me is not None:
        selves.add(me)
    scope = _Scope(scope.cls, frozenset(selves), {k: v for k, v in scope.carried.items() if k not in params})
    nodes = list(statement_nodes(fn))
    if scope.carried or any(_carried_by(n, scope, bound) for n in nodes if isinstance(n, (ast.Attribute, ast.Call))):
        for node in nodes:
            for target, value in assigned(node):
                carried = _carried_by(value, scope, bound)
                if carried and isinstance(target, ast.Name):
                    scope.carried[target.id] = scope.carried.get(target.id, ()) + carried
        site = _Site(model, [], [])
        _add_truth_tests(fn, scope, bound, site)
        _add_calls(nodes, scope, aliases, bound, site)
        if site.tests or site.calls:
            out.append(site)
    for inner in _nested(fn):
        _collect_sites(inner, scope, model, aliases, bound, out)


@functools.lru_cache(maxsize=65_536)
def _is_bound(word: str, bound: "re.Pattern[str]") -> bool:
    return bound.search(word) is not None


#: For each pattern the words that it does not match. Files share most of their words, and leaving out the known ones is one step in C.
_MOST_UNBOUND = 65_536
_UNBOUND: "dict[re.Pattern[str], set[str]]" = {}


def _names_a_bound(words: "frozenset[str]", bound: "re.Pattern[str]") -> bool:
    """Whether one of *words* is a bound identifier."""
    unbound = _UNBOUND.setdefault(bound, set())
    if len(unbound) > _MOST_UNBOUND:
        unbound.clear()
    for word in words - unbound:
        if bound.search(word) is not None:
            return True
        unbound.add(word)
    return False


def _def_facts(fn: "ast.FunctionDef | ast.AsyncFunctionDef", rel: str, aliases: ImportAliases) -> _Def:
    return _Def(
        rel,
        [a.arg for a in list(fn.args.posonlyargs) + list(fn.args.args)],
        {a.arg: _optional_of_meaningful_falsy(a.annotation, aliases) for a in _all_params(fn)},
        _tested_params(fn),
    )


def _file_model(rel: str, words: "frozenset[str]", tree: ast.Module, bound: "re.Pattern[str]") -> _FileModel:
    """What the attribute pass keeps of one file. Only a file whose text names a bound identifier can define or read one, so the others give their functions
    alone and are never walked (on mlframe that is most of them, and the difference between seconds and minutes)."""
    aliases = ImportAliases.from_tree(tree)
    found = _FileModel(rel, [], [], [])
    for node in tree.body:
        members = node.body if isinstance(node, ast.ClassDef) else [node]
        for fn in members:
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.defs.append((fn.name, _def_facts(fn, rel, aliases)))
    if not _names_a_bound(words, bound):
        return found
    classes = {id(node): _model_class(node, aliases, found.typed) for node in nodes_of(tree, ast.ClassDef)}
    if "getattr" not in words and not any(_is_bound(node.attr, bound) for node in nodes_of(tree, ast.Attribute) if isinstance(node, ast.Attribute)):
        return found  # nothing is read off an object under a bound name, so no function carries one
    stack: list[tuple[ast.AST, Optional[ast.ClassDef]]] = [(n, None) for n in tree.body]
    while stack:
        item, cls = stack.pop()
        if isinstance(item, ast.ClassDef):
            stack.extend((n, item) for n in item.body)
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _collect_sites(item, _Scope(cls, frozenset(), {}), None if cls is None else classes[id(cls)], aliases, bound, found.sites)
    return found


def _follow_call(call: _Follow, rel: str, model: _AttrModel, carried: "Callable[[_Carried], Optional[str]]", out: "set[tuple[str, int, str, str]]") -> None:
    """One hop: ``f(..., name=<carried value>)`` (or the value in ``name``'s position) into the one function of that name,
    which tests ``name`` for truth."""
    targets = model.funcs.get(call.called, [])
    if len(targets) != 1:
        return  # unknown or ambiguous callee: no guess
    callee = targets[0]
    positional = callee.positional
    if call.on_attribute and positional and positional[0] in ("self", "cls"):
        positional = positional[1:]
    for param, value in [*call.keywords, *zip(positional, call.positional)]:
        attr = carried(value)
        if attr is None or param not in callee.optional or callee.optional[param]:
            continue  # an annotated optional parameter is already the per-function check's finding
        for line in callee.tested.get(param, []):
            out.add((callee.rel, line, param, f"(passed `self.{attr}` from {rel})"))


def _attribute_findings(files: "list[_FileModel]", bound: "re.Pattern[str]") -> "list[tuple[str, int, str, str]]":
    model = _AttrModel()
    for file in files:
        for attr, ok in file.typed:
            model.typed.setdefault(attr, []).append((file.rel, ok))
        for name, fn in file.defs:
            model.funcs.setdefault(name, []).append(fn)
    out: set[tuple[str, int, str, str]] = set()
    for file in files:
        for site in file.sites:

            def carried(candidates: _Carried) -> Optional[str]:
                return next((attr for attr in reversed(candidates) if model.qualifies(attr, site.cls, file.rel, bound)), None)  # noqa: B023 -- called at once

            for line, text, candidates, is_name in site.tests:
                source = carried(candidates)
                if source is not None:
                    out.add((file.rel, line, text, f"(bound from `self.{source}`)" if is_name else ""))
            for call in site.calls:
                _follow_call(call, file.rel, model, carried, out)
    return sorted(out)


def _attribute_messages(files: "list[_FileModel]", bound: "re.Pattern[str]") -> list[str]:
    return sorted(
        f"{rel}:{line}: `{expr}` {why}{' ' if why else ''}is an optional number tested for TRUTH; 0 is a value a caller can mean, and this "
        f"reads it as absent. Use `{expr} is not None`."
        for rel, line, expr, why in _attribute_findings(files, bound)
    )


def _attribute_check(files: Iterable[Path], *, repo_root: Path, bound_names: "Union[str, re.Pattern[str]]" = BOUND_NAMES) -> FileCheck:
    paths = list(files)
    pattern = re.compile(bound_names) if isinstance(bound_names, str) else bound_names
    models: "dict[Path, _FileModel]" = {}

    def visit(parsed: ParsedFile) -> None:
        models[resolve_cached(parsed.path)] = _file_model(relative_posix(parsed.path, repo_root), parsed.words, parsed.tree, pattern)

    def finish(_scan: ScanResult) -> list[str]:
        return _attribute_messages([models[key] for key in (resolve_cached(path) for path in paths) if key in models], pattern)

    return FileCheck(files_there(paths), visit, finish, min_files=0)


@checked_per_file(_attribute_check)
def find_attribute_truthiness_tests(files: Iterable[Path], *, repo_root: Path, bound_names: "Union[str, re.Pattern[str]]" = BOUND_NAMES) -> list[str]:
    """Truth tests of optional numbers carried on ``self`` and forwarded one hop (see the module doc), in the same
    ``path:line: message`` form as :func:`find_truthiness_tests`. Unparsable files are left to that function, which
    reports them; *bound_names* is the attribute-name pattern (default :data:`BOUND_NAMES`)."""
    return run_check(_attribute_check(files, repo_root=repo_root, bound_names=bound_names))


def finding_key(finding: str) -> str:
    """A finding without its line number, so an edit above it does not invalidate a baseline entry."""
    return _LINE.sub(lambda m: f"{m.group('path')}: ", finding, count=1)


def _against_baseline(findings: "list[str]", unparsed: "list[str]", baseline: Iterable[str], allow_unparsed: bool) -> "list[str]":
    """What the gate has to say: the unread files, the findings the baseline does not cover, and its entries no longer found."""
    budget = Counter(finding_key(b) for b in baseline)
    problems: list[str] = []
    new: list[str] = []
    for finding in findings:
        if finding in unparsed:
            continue
        key = finding_key(finding)
        if budget[key] > 0:
            budget[key] -= 1
        else:
            new.append(finding)
    stale = sorted(budget.elements())
    if unparsed and not allow_unparsed:
        problems.append(unparsed_listing(unparsed, newline="\n  "))
    if new:
        problems.append(f"{len(new)} optional(s) tested for truth rather than for None:\n  " + "\n  ".join(new))
    if stale:
        problems.append(f"{len(stale)} baseline {entries_word(len(stale))} no longer found -- remove them:\n  " + "\n  ".join(stale))
    return problems


def _assert_check(
    *,
    files: Iterable[Path],
    repo_root: Path,
    baseline: Iterable[str] = (),
    min_subjects: int = 1,
    follow_attributes: bool = True,
    bound_names: "Union[str, re.Pattern[str]]" = BOUND_NAMES,
    allow_unparsed: bool = False,
) -> FileCheck:
    import pytest

    paths = list(files)
    pattern = re.compile(bound_names) if isinstance(bound_names, str) else bound_names

    def of_file(parsed: ParsedFile) -> "tuple[list[str], Optional[_FileModel]]":
        model = _file_model(relative_posix(parsed.path, repo_root), parsed.words, parsed.tree, pattern) if follow_attributes else None
        return _truthiness_of(parsed.tree, _rel_of(parsed.path, repo_root)), model

    def report(got: "list[Any]") -> None:
        findings: list[str] = []
        for path, one in zip(paths, got):
            findings.extend(_findings_of(path, _rel_of(path, repo_root), one[0] if isinstance(one, tuple) else one))
        if follow_attributes:
            findings += _attribute_messages([one[1] for one in got if isinstance(one, tuple)], pattern)
        unparsed = [f for f in findings if ": unparsable: " in f or ": unreadable: " in f]
        parsed = len(paths) - len({f.split(":", 1)[0] for f in unparsed})
        if parsed < min_subjects:
            pytest.fail(f"only {parsed} file(s) scanned -- expected at least {min_subjects}; the scan lost its subject")

        problems = _against_baseline(findings, unparsed, baseline, allow_unparsed)
        if problems:
            pytest.fail("\n".join(problems))

    return _files_check(paths, of_file, report)


@checked_per_file(_assert_check)
def assert_optionals_test_for_none(
    *,
    files: Iterable[Path],
    repo_root: Path,
    baseline: Iterable[str] = (),
    min_subjects: int = 1,
    follow_attributes: bool = True,
    bound_names: "Union[str, re.Pattern[str]]" = BOUND_NAMES,
    allow_unparsed: bool = False,
) -> None:
    """Fail on a new optional-number parameter tested for truth, on a baseline entry nothing matches, or on an
    unparsable file unless *allow_unparsed*.

    ``baseline`` takes already-reviewed findings verbatim (with or without the line number: entries are compared
    without it, as a multiset, with paths relative to *repo_root*), so the check can be adopted on a tree that has
    some, without either failing every commit or hiding the backlog. ``follow_attributes`` adds the findings of
    :func:`find_attribute_truthiness_tests` (optionals carried on ``self`` and forwarded one hop).
    """
    run_check(
        _assert_check(
            files=files,
            repo_root=repo_root,
            baseline=baseline,
            min_subjects=min_subjects,
            follow_attributes=follow_attributes,
            bound_names=bound_names,
            allow_unparsed=allow_unparsed,
        )
    )
