"""A function that takes its own seed but seeds a callee with an int literal: the caller's seed never arrives.

``def split(X, y, random_state=None): return train_test_split(X, y, random_state=42)`` accepts the knob, documents it,
and discards it: every call is the same split, whatever the caller passed, so a seed sweep (the standard way to measure
variance across runs) measures nothing, a "different seed" ensemble member is a clone of the first, and the confidence
interval built from those runs is exactly zero wide. The reverse bug, an unseeded callee, is caught by the failure
being visible; this one is silent because every run is perfectly reproducible, just not with the caller's seed.

Reported, inside a function that has its OWN ``random_state``/``seed``/``rng`` parameter (seed keywords: random_state, seed, random_seed, rng, rand_state, seed_value; a local name assigned once to an int counts as a literal) (an enclosing function's
parameter counts for a nested function):

* a call with a ``random_state=<int literal>`` or ``seed=<int literal>`` keyword;
* ``np.random.default_rng(<int>)``, ``np.random.RandomState(<int>)``, ``np.random.seed(<int>)``, ``random.seed(<int>)``,
  ``torch.manual_seed(<int>)`` (aliases and ``from numpy.random import default_rng`` included);
* either of them with a parameter that the function itself has replaced before (``random_state = 42`` as a statement of its own, not
  under an ``if``, and the only assignment to that name).

A literal that only applies when the caller supplied no seed is not reported: ``if rng is None: rng = default_rng(0)``,
``rng or default_rng(0)`` and ``default_rng(0) if seed is None else default_rng(seed)`` all keep the caller's seed.
A function without such a parameter may hard-code a seed (that is a decision, not a dropped argument), so nothing is
reported there. ``tests/`` and ``_benchmarks/`` paths are skipped by default (``exclude``): a test pins its own seed
on purpose. Known false-positive shape: a deliberately fixed seed for an unrelated purpose inside a seeded function (a
fixed validation split next to a caller-seeded model); write ``# seed-ok: <reason>`` on the statement.

Usage in a consumer's meta test::

    from py_ci_shared.hardcoded_seed_in_library import assert_hardcoded_seed_in_library

    def test_no_hardcoded_seed_in_library():
        assert_hardcoded_seed_in_library("src")
"""

from __future__ import annotations

import ast
from ._core.assignments import ASSIGNMENTS
from ._core.unparse import unparse_stable
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Optional, Union

from ._core import Baseline, Finding, ImportAliases, child_nodes, nodes_of
from ._core.node_index import block_children, postorder_fold
from ._core.markers import has_marker, own_lines
from ._core.source import spelled_out
from ._core.shared_helpers import assigned, assigned_names, true_when_none
from ._core.vocabulary import SEED_KEYWORDS
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile
from ._core.scan import ScanResult
from ._core.scopes import scope_nodes
from typing import Any

__all__ = ["DEFAULT_EXCLUDE_FRAGMENTS", "RULE", "assert_hardcoded_seed_in_library", "find_hardcoded_seed_in_library"]

RULE = "hardcoded-seed-in-library"
SUPPRESSION = "# seed-ok:"
DEFAULT_EXCLUDE_FRAGMENTS = ("tests/", "_benchmarks/")

_SEED_PARAM_RE = re.compile(r"(?:^|_)(?:seed|random_state|random_generator|generator|rng|rs)s?(?:$|_)")
_SEED_WORD = re.compile(r"(?:\b|_)(?:seed|random_state|random_generator|generator|rng|rs)s?(?:\b|_)")  # the parameter regex above, read off the text
_SEED_KEYWORDS = SEED_KEYWORDS | {"rng", "rand_state", "seed_value"}
_SEEDERS = frozenset(
    {
        "numpy.random.default_rng",
        "numpy.random.RandomState",
        "numpy.random.seed",
        "numpy.random.SeedSequence",
        "numpy.random.PCG64",
        "numpy.random.PCG64DXSM",
        "numpy.random.MT19937",
        "numpy.random.Philox",
        "numpy.random.SFC64",
        "random.seed",
        "random.Random",
        "torch.manual_seed",
        "torch.random.manual_seed",
        "torch.cuda.manual_seed",
        "torch.cuda.manual_seed_all",
        "tensorflow.random.set_seed",
        "tensorflow.set_random_seed",
        "keras.utils.set_random_seed",
        "tensorflow.keras.utils.set_random_seed",
        "transformers.set_seed",
        "pytorch_lightning.seed_everything",
        "lightning.seed_everything",
        "lightning.pytorch.seed_everything",
    }
)
_SEED_METHODS = frozenset({"manual_seed"})
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _int_children(current: ast.AST) -> "list[ast.AST]":
    """The sub-expressions whose int values :func:`_int_combine` folds into *current*."""
    if isinstance(current, ast.BinOp) and type(current.op) in _FOLDED_OPS:
        return [current.left, current.right]
    if isinstance(current, ast.UnaryOp) and isinstance(current.op, (ast.USub, ast.UAdd)):
        return [current.operand]
    if isinstance(current, ast.Call) and _numpy_integer_scalar(current) and len(current.args) == 1:
        return [current.args[0]]
    return []


def _int_leaf(current: ast.AST, consts: "dict[str, int]") -> Optional[int]:
    """The int a literal or a module-constant name stands for, None for anything else."""
    if isinstance(current, ast.Constant):
        return current.value if isinstance(current.value, int) and not isinstance(current.value, bool) else None
    if isinstance(current, ast.Name):
        return consts.get(current.id)
    return None


def _int_binop(current: ast.BinOp, values: "list[Optional[int]]") -> Optional[int]:
    """The folded value of a binary operator over two already-folded operands."""
    left, right = values
    return None if left is None or right is None else _fold(current.op, left, right)


def _int_combine(current: ast.AST, values: "list[Optional[int]]", consts: "dict[str, int]") -> Optional[int]:
    """The int *current* evaluates to, given the folded values of its :func:`_int_children`."""
    if isinstance(current, (ast.Constant, ast.Name)):
        return _int_leaf(current, consts)
    if isinstance(current, ast.UnaryOp) and isinstance(current.op, (ast.USub, ast.UAdd)):
        inner = values[0]
        return None if inner is None else (-inner if isinstance(current.op, ast.USub) else inner)
    if isinstance(current, ast.Call) and _numpy_integer_scalar(current) and len(current.args) == 1:
        return values[0]  # np.int64(3) is the seed 3
    if isinstance(current, ast.BinOp) and type(current.op) in _FOLDED_OPS:
        return _int_binop(current, values)
    return None


def _int_value(node: ast.AST, consts: "dict[str, int]") -> Optional[int]:
    """The int *node* evaluates to when it is a literal, a folded ``+ - * // % ** <<`` of literals, a numpy integer scalar of one, or a module constant bound once to one.

    Folded bottom-up with an explicit stack: a left-nested ``1 + 1 + ...`` chain is as deep as it is long.
    """
    result: Optional[int] = postorder_fold(node, _int_children, lambda current, values: _int_combine(current, values, consts))
    return result


_FOLDED_OPS = frozenset({ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod, ast.Pow, ast.LShift})


def _fold(op: ast.operator, left: int, right: int) -> Optional[int]:
    """The value of ``left <op> right`` for the integer operators a seed is written with, or None when it is not a seed value."""
    if isinstance(op, ast.Add):
        return left + right
    if isinstance(op, ast.Sub):
        return left - right
    if isinstance(op, ast.Mult):
        return left * right
    if isinstance(op, (ast.Pow, ast.LShift)):
        # a negative or huge exponent is not an int seed (2 ** -1 is a float, 2 ** 10**9 is not a value to fold)
        if not 0 <= right <= 64:
            return None
        return pow(left, right) if isinstance(op, ast.Pow) else left << right
    if right == 0:
        return None
    return left // right if isinstance(op, ast.FloorDiv) else left % right


_NUMPY_INT_TYPES = frozenset({"int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64", "intc", "intp", "int_", "uint"})


def _numpy_integer_scalar(call: ast.Call) -> bool:
    """``np.int64(...)`` / ``numpy.uint32(...)``: a numpy integer scalar wrapping its value."""
    func = call.func
    return isinstance(func, ast.Attribute) and func.attr in _NUMPY_INT_TYPES and isinstance(func.value, ast.Name) and func.value.id in {"np", "numpy"}


def _module_int_constants(tree: ast.Module) -> "dict[str, int]":
    """Module-level names assigned exactly once, to an int (``SEED = 42``)."""
    counts: dict[str, int] = {}
    values: dict[str, ast.expr] = {}
    for stmt in tree.body:
        for name, value in assigned_names(stmt):
            counts[name] = counts.get(name, 0) + 1
            values[name] = value
    out: dict[str, int] = {}
    for name, value in values.items():
        if counts[name] == 1:
            folded = _int_value(value, out)
            if folded is not None:
                out[name] = folded
    return out


def _own_params(func: Union[ast.FunctionDef, ast.AsyncFunctionDef]) -> set[str]:
    a = func.args
    return {p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs) if _SEED_PARAM_RE.search(p.arg)}


def _follows_seed_return(child: ast.AST, parent: ast.AST, params: set[str]) -> bool:
    """*child* sits in a statement list after ``if <seed> is not None: ... return``: the fall-through is the no-seed default."""
    for field in ("body", "orelse", "finalbody"):
        block = getattr(parent, field, None)
        if not isinstance(block, list):
            continue
        for index, stmt in enumerate(block):
            if stmt is child:
                for earlier in block[:index]:
                    if (
                        isinstance(earlier, ast.If)
                        and true_when_none(earlier.test, params) is False
                        and earlier.body
                        and isinstance(earlier.body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))
                    ):
                        return True
    return False


def _is_default_for_missing_seed(call: ast.Call, parents: dict[int, ast.AST], params: set[str]) -> bool:
    """A literal seed that only applies when the caller supplied none (``if rng is None: rng = default_rng(0)``,
    ``rng or default_rng(0)``, ``x if seed is not None else default_rng(0)``) does not drop the caller's seed."""
    child: ast.AST = call
    parent = parents.get(id(child))
    while parent is not None:
        if _follows_seed_return(child, parent, params):
            return True
        if isinstance(parent, (ast.If, ast.IfExp)):
            unset = true_when_none(parent.test, params)
            in_body = any(child is s for s in (parent.body if isinstance(parent.body, list) else [parent.body]))
            in_else = any(child is s for s in (parent.orelse if isinstance(parent.orelse, list) else [parent.orelse]))
            if (unset is True and in_body) or (unset is False and in_else):
                return True
        if isinstance(parent, ast.BoolOp) and isinstance(parent.op, ast.Or) and parent.values and child is not parent.values[0]:
            first = parent.values[0]
            if isinstance(first, ast.Name) and first.id in params:
                return True
        child, parent = parent, parents.get(id(parent))
    return False


def _seed_description(call: ast.Call, aliases: ImportAliases, consts: "Optional[dict[str, int]]" = None) -> str:
    """How *call* hard-codes a seed (``seed=0``, ``default_rng(0)``, ``**{"random_state": 7}``), or an empty string when it does not."""
    known = consts or {}
    what = ""
    for keyword in call.keywords:
        if keyword.arg in _SEED_KEYWORDS and _int_value(keyword.value, known) is not None:
            what = f"{keyword.arg}={unparse_stable(keyword.value)}"
        elif keyword.arg is None and isinstance(keyword.value, ast.Dict):
            for key, val in zip(keyword.value.keys, keyword.value.values):
                if isinstance(key, ast.Constant) and key.value in _SEED_KEYWORDS and _int_value(val, known) is not None:
                    what = f"{key.value}={unparse_stable(val)}"
    if what or not call.args:
        return what
    first = call.args[0]
    fixed = _int_value(first, known) is not None or (isinstance(first, ast.Constant) and isinstance(first.value, str))  # Random("abc") has a fixed seed too
    return f"{unparse_stable(call.func)}({unparse_stable(first)})" if fixed and _seeds_by_call(call, aliases) else ""


def _seeds_by_call(call: ast.Call, aliases: ImportAliases) -> bool:
    """Whether the first argument of *call* is a seed."""
    return (isinstance(call.func, ast.Attribute) and call.func.attr in _SEED_METHODS) or not _SEEDERS.isdisjoint(aliases.qualified_names(call))


#: The nodes that give a name a value.
_BINDING = frozenset((*ASSIGNMENTS, ast.AugAssign, ast.For, ast.AsyncFor, ast.With, ast.AsyncWith))


def _rebound(node: ast.AST) -> "list[ast.AST]":
    """The targets *node* gives a value we do not fold: ``+=``, a loop or ``with`` variable, an unpacked tuple."""
    if isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor)):
        return [node.target]
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return [item.optional_vars for item in node.items if item.optional_vars is not None]
    return [target for target, _ in assigned(node) if not isinstance(target, ast.Name)]


def _scan_local_bindings(func: ast.AST) -> "tuple[dict[str, int], dict[str, ast.expr]]":
    """``(rebind counts, single-assignment values)`` of the names *func* binds outside nested scopes; a rebind by anything but a plain assignment counts double."""
    counts: dict[str, int] = {}
    values: dict[str, ast.expr] = {}
    for node in scope_nodes(func):
        if node.__class__ not in _BINDING:
            continue
        for name, value in assigned_names(node):
            counts[name] = counts.get(name, 0) + 1
            values[name] = value
        for sub in (n for target in _rebound(node) for n in nodes_of(target, ast.Name) if isinstance(n.ctx, ast.Store)):
            counts[sub.id] = counts.get(sub.id, 0) + 2  # rebound by something we do not fold: never constant
    return counts, values


def _replaced_params(func: ast.AST, consts: "dict[str, int]") -> "dict[str, tuple[int, int]]":
    """``{parameter: (last line of the statement, value)}`` for each parameter that *func* overwrites with an int as a statement of its own, and
    assigns nowhere else.

    ``if seed is None: seed = 42`` keeps the caller's seed and is none of them."""
    if not isinstance(func, _FUNCTIONS):
        return {}
    counts, _ = _scan_local_bindings(func)
    params = {a.arg for a in nodes_of(func.args, ast.arg)}
    folded = [(name, stmt.end_lineno or stmt.lineno, _int_value(value, consts)) for stmt in func.body for name, value in assigned_names(stmt)]
    return {name: (line, value) for name, line, value in folded if name in params and counts[name] == 1 and value is not None}


def _local_int_constants(func: ast.AST, inherited: "Optional[dict[str, int]]") -> "dict[str, int]":
    """*inherited* plus the names *func* itself assigns exactly once, to an int (``s = 42`` then ``default_rng(s)``)."""
    counts, values = _scan_local_bindings(func)
    params = {a.arg for a in nodes_of(func.args, ast.arg)} if isinstance(func, _FUNCTIONS) else set()
    out = {k: v for k, v in (inherited or {}).items() if k not in counts and k not in params}
    for name, value in values.items():
        if counts[name] == 1 and name not in params:
            folded = _int_value(value, out)
            if folded is not None:
                out[name] = folded
    return out


def _own_calls(func: ast.AST) -> Iterator[tuple[ast.Call, dict[int, ast.AST]]]:
    """Each call of *func* outside nested functions, classes and lambdas, with the parent map built so far (the call's own chain is complete)."""
    parents: dict[int, ast.AST] = {}
    stack = list(child_nodes(func))
    for child in stack:
        parents[id(child)] = func
    while stack:
        node = stack.pop()
        if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            continue  # judged as their own scope (a lambda is part of the function that writes it)
        for child in child_nodes(node):
            parents[id(child)] = node
            stack.append(child)
        if isinstance(node, ast.Call):
            yield node, parents


def _check_seeds(
    func: ast.AST, qualname: str, params: list[str], rel: str, aliases: ImportAliases, lines: list[str], consts: "Optional[dict[str, int]]" = None
) -> list[Finding]:
    """The findings of one function that takes its own seed parameter(s) *params*."""
    out: list[Finding] = []
    consts = _local_int_constants(func, consts)
    replaced = _replaced_params(func, consts)
    for node, parents in _own_calls(func):
        what = _seed_description(node, aliases, consts)
        gone = {name: value for name, (line, value) in replaced.items() if line < node.lineno}
        if not what and gone:
            what = _seed_description(node, aliases, {**consts, **gone})
            what += f" (after {', '.join(f'{name} = {value}' for name, value in sorted(gone.items()))})" if what else ""
        if what and not has_marker(lines, SUPPRESSION, *own_lines(node)) and not _is_default_for_missing_seed(node, parents, set(params)):
            out.append(Finding(rel, node.lineno, RULE, f"{qualname}: {what} hard-codes a seed in a function that takes its own {'/'.join(params)}"))
    return out


def _visit_seed_scopes(
    node: ast.AST, prefix: str, inherited: frozenset[str], rel: str, aliases: ImportAliases, lines: list[str], consts: "Optional[dict[str, int]]" = None
) -> list[Finding]:
    """Walk classes and functions below *node*, checking each function that has (or inherits) a seed parameter."""
    out: list[Finding] = []
    # An explicit stack in source order, not recursion: a deep expression in a generated module must not reach the recursion limit.
    pending: list[tuple[ast.AST, str, frozenset[str]]] = [(child, prefix, inherited) for child in reversed(block_children(node))]
    while pending:
        child, child_prefix, child_inherited = pending.pop()
        if isinstance(child, ast.ClassDef):
            inner_prefix, inner_inherited = f"{child_prefix}{child.name}.", frozenset[str]()
        elif isinstance(child, _FUNCTIONS):
            params = frozenset(_own_params(child)) | child_inherited
            qualname = f"{child_prefix}{child.name}"
            if params:
                out.extend(_check_seeds(child, qualname, sorted(params), rel, aliases, lines, consts))
            inner_prefix, inner_inherited = f"{qualname}.<locals>.", params
        else:
            inner_prefix, inner_inherited = child_prefix, child_inherited
        pending.extend((grandchild, inner_prefix, inner_inherited) for grandchild in reversed(block_children(child)))
    return out


def _findings_in(tree: ast.Module, rel: str, aliases: ImportAliases, lines: Optional[list[str]] = None) -> list[Finding]:
    """The findings in one parsed file. ``lines`` are its source lines, for the suppression comment."""
    return _visit_seed_scopes(tree, "", frozenset(), rel, aliases, lines or [], _module_int_constants(tree))


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = DEFAULT_EXCLUDE_FRAGMENTS,
) -> FileCheck:
    skipped = tuple(exclude)
    out: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        if any(f"/{fragment}" in f"/{parsed.rel}" for fragment in skipped) or not _SEED_WORD.search(spelled_out(parsed.source)):
            return  # a finding is inside a function with its own seed-like parameter, and that parameter's name is in the text
        if any(map(_own_params, nodes_of(parsed.tree, *_FUNCTIONS))):
            out.extend(_findings_in(parsed.tree, parsed.rel, ImportAliases.from_tree(parsed.tree, scoped=True), parsed.lines))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(out, key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


@checked_per_file(_find_check)
def find_hardcoded_seed_in_library(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = DEFAULT_EXCLUDE_FRAGMENTS,
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line.

    *exclude* holds path fragments matched against the POSIX relative path (``tests`` matches ``x.py`` and
    ``pkg/tests/x.py``, not ``contests/x.py``); the default skips ``tests/`` and ``_benchmarks/``. Raises ``EmptyScanError``
    when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless
    *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, exclude=exclude))


def _assert_check(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = DEFAULT_EXCLUDE_FRAGMENTS,
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "pass the function's own seed on (random_state=random_state), or `# seed-ok: <reason>` for a deliberately fixed one"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="hardcoded_seed_in_library", refresh_command="PY_CI_SHARED_REFRESH=hardcoded_seed_in_library")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} hardcoded-seed-in-library finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, exclude=exclude).then(report)


@checked_per_file(_assert_check)
def assert_hardcoded_seed_in_library(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = DEFAULT_EXCLUDE_FRAGMENTS,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(
        _assert_check(root, baseline_path=baseline_path, refresh=refresh, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, exclude=exclude)
    )
