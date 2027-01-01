"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from .._core.node_index import nodes_of
from .._core.ast_try import TRY_NODES
from .._core.aliases import ImportAliases
from .._core.shared_helpers import ASSIGNMENTS, assigned, stored_targets, target_parts, union_members
from pathlib import Path
from typing import Optional, Union
from collections import Counter
from collections.abc import Iterator

from ._base import (
    _rel,
    Finding,
    _DEFAULT_EXCLUDE_DIRS,
    _arg_names,
    each_py_file,
    _line_text,
    _read_src_lines,
    _safe_parse,
    _subscript_index,
    walk_nodes,
    child_nodes,
)

__all__ = ["scan_mutable_defaults", "scan_parameter_aliasing_mutation"]

# --- Class A: mutable defaults ------------------------------------------


_DEFAULT_MUTATING_METHODS = frozenset(
    {
        "append",
        "extend",
        "insert",
        "pop",
        "clear",
        "remove",
        "sort",
        "reverse",
        "setdefault",
        "update",
        "add",
        "discard",
        "popitem",
        "__setitem__",
        "__delitem__",
        "__iadd__",
        "__ior__",
    }
)

_MUTABLE_CALLS = frozenset({"list", "dict", "set"})
# collections factories that likewise build one shared mutable object at def time, and the numpy/pandas
# containers five downstream repos' own copies of this check flagged and this one did not: an array or a
# frame built as a default is one object every call writes into.
_MUTABLE_FACTORIES = {
    "defaultdict": "dict",
    "OrderedDict": "dict",
    "Counter": "dict",
    "ChainMap": "dict",
    "deque": "list",
    "ndarray": "ndarray",
    "DataFrame": "DataFrame",
    "Series": "Series",
    "bytearray": "bytearray",
}
_NUMPY_MODULES = frozenset({"np", "numpy"})
_NUMPY_CONSTRUCTORS = frozenset({"array", "zeros", "ones", "empty"})


def _is_mutable_default(default: ast.AST, aliases: ImportAliases) -> Optional[str]:
    """Return a short label if ``default`` is a mutable literal/call,
    else None. ``label`` is one of ``"list"``, ``"dict"``, ``"set"``."""
    if isinstance(default, ast.List):
        return "list"
    if isinstance(default, ast.Dict):
        return "dict"
    if isinstance(default, ast.Set):
        return "set"
    if isinstance(default, (ast.ListComp, ast.DictComp, ast.SetComp)):
        # A comprehension builds one fresh container at def time, exactly like its literal form.
        return {ast.ListComp: "list", ast.DictComp: "dict", ast.SetComp: "set"}[type(default)]
    if isinstance(default, ast.BinOp):
        # ``[0] * 3`` and ``[] + []`` still produce a list at def time; a mutable operand decides the type.
        return _is_mutable_default(default.left, aliases) or _is_mutable_default(default.right, aliases)
    if isinstance(default, ast.Call):
        # Arguments do NOT make the call safe: ``dict(a=1)`` builds a fresh mutable object once,
        # at def time, exactly like ``{}`` does.
        name = aliases.called(default)
        if name in _MUTABLE_CALLS:
            return name
        if name in _MUTABLE_FACTORIES:
            return _MUTABLE_FACTORIES[name]
        if _is_numpy_constructor(aliases.qualified_name(default)):
            return "ndarray"
    return None


def _is_numpy_constructor(callee: Optional[str]) -> bool:
    """True for ``numpy.array``/``numpy.zeros``/``numpy.ones``/``numpy.empty``, however imported: each builds one shared array at def time."""
    module, _, name = (callee or "").rpartition(".")
    return module in _NUMPY_MODULES and name in _NUMPY_CONSTRUCTORS


def _shadows_param(node: ast.AST, param_name: str) -> bool:
    """True if a nested function/lambda redeclares ``param_name`` as its own parameter,
    shadowing the outer binding for its entire body."""
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        return False
    args = node.args
    all_names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg is not None:
        all_names.add(args.vararg.arg)
    if args.kwarg is not None:
        all_names.add(args.kwarg.arg)
    return param_name in all_names


def _walk_skipping_shadowed_scopes(func: ast.AST, param_name: str) -> Iterator[ast.AST]:
    """Like ast.walk(func), but stops descending into nested function/lambda scopes that
    redeclare param_name as their own parameter (a shadow of the outer binding)."""
    todo = list(child_nodes(func))
    while todo:
        node = todo.pop()
        yield node
        if _shadows_param(node, param_name):
            continue
        todo.extend(child_nodes(node))


def _param_is_mutated(func: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda, param_name: str) -> bool:
    """Heuristic: does the function body apply a mutating operation to
    the named parameter? Walks calls of shape ``param.append(...)``,
    subscript-assigns ``param[k] = v``, augmented assigns ``param += x``.
    Does not descend into nested functions/lambdas that shadow ``param_name`` with their
    own parameter of the same name -- those mutate an independently-scoped binding."""
    for node in _walk_skipping_shadowed_scopes(func, param_name):
        # param.<mutating_method>(...)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func
            if isinstance(attr.value, ast.Name) and attr.value.id == param_name and attr.attr in _DEFAULT_MUTATING_METHODS:
                return True
        # param[k] = v  /  param[k] += v  /  del param[k]
        if isinstance(node, ast.Subscript) and not isinstance(node.ctx, ast.Load) and isinstance(node.value, ast.Name) and node.value.id == param_name:
            return True
        # param += v
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == param_name:
            return True
    return False


_KNOWN_IMMUTABLE_SCALAR_NAMES = frozenset({"int", "float", "str", "bytes", "bool", "complex"})


def _param_annotations(func: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Optional[ast.expr]]:
    """param_name -> its annotation AST node (None if unannotated)."""
    a = func.args
    out: dict[str, Optional[ast.expr]] = {}
    for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs):
        out[arg.arg] = arg.annotation
    return out


def _param_default_looks_like_immutable_scalar(func: ast.FunctionDef | ast.AsyncFunctionDef, param_name: str) -> bool:
    """True if ``param_name`` is unannotated but its OWN default value is an int/float/str/bool/
    complex/None literal -- a caller overriding a ``title=""`` / ``count=0`` default with a
    completely different (mutable) type would be a pre-existing contract violation on the
    function's own terms, not something this scanner needs to defend against. Confirmed real
    false-positive shape: ``def f(title="", ...): title_line = title; title_line += f"..."`` --
    ``title_line`` can only ever hold a str (its own default proves the contract), so the
    ``+=`` always rebinds, never mutates in place, regardless of the missing annotation."""
    a = func.args
    positional = (*a.posonlyargs, *a.args)
    defaults_by_name: dict[str, ast.expr] = dict(zip((p.arg for p in positional[len(positional) - len(a.defaults) :]), a.defaults))
    for kw, kw_default in zip(a.kwonlyargs, a.kw_defaults):
        if kw_default is not None:  # a kwonly arg with no default has a None placeholder here
            defaults_by_name[kw.arg] = kw_default
    default = defaults_by_name.get(param_name)
    if default is None:
        return False
    # A `None` default (`items: list = None`) is the universal "optional/unset" sentinel and
    # says nothing about the real type -- only a CONCRETE scalar literal default is a genuine
    # type signal (a caller wouldn't override `count=0`/`title=""` with a container type).
    return isinstance(default, ast.Constant) and default.value is not None and isinstance(default.value, (int, float, str, bytes, bool, complex))


def _is_known_immutable_scalar_annotation(annotation: Optional[ast.expr], aliases: ImportAliases) -> bool:
    """True for a bare ``int``/``float``/``str``/``bytes``/``bool``/``complex`` annotation or a union of them, with or without ``None``
    (``X | None``, ``Optional[X]``, quoted too). ``+=``/``-=`` etc. on any of these
    types always rebinds (creates a new object via ``__add__``/``__sub__``,
    never ``__iadd__``/in-place mutation), so aliasing one is never the
    parameter-mutation-leak shape this scanner targets -- unlike a bare,
    unannotated name (where the type is unknown and the conservative default
    of flagging AugAssign stays in effect) or a container-typed one. ``float | np.ndarray`` is no scalar: an array is changed in place.
    """
    members = set(union_members(annotation, aliases)) - {"None"} if annotation is not None else set()
    return bool(members) and members <= _KNOWN_IMMUTABLE_SCALAR_NAMES


_SHARED_BUFFER_SUFFIXES = ("_shared", "_buf", "_buffer", "_out", "_output")
_SHARED_BUFFER_NAMES = frozenset({"out", "buf", "buffer", "output", "dest", "destination"})


def _looks_like_a_shared_output_buffer(param_name: str) -> bool:
    """Whether a parameter's NAME declares it to be a caller-owned buffer the callee is meant to
    write into (``out``, ``dest``, ``scores_buf``, ``final_transformed_vals_shared``).

    For such a parameter, writing through the caller's object is the entire contract -- it is why
    the caller preallocated and passed it -- so the "silent cross-call corruption" this rule reports
    is neither silent nor corruption. Measured on a downstream repo (2026-09-03): 4 of the 11 P0
    findings were one deliberately reused preallocated column buffer whose slots are fully
    overwritten before use, and 3 more were the same ``out``-buffer shape in tests.
    """
    return param_name in _SHARED_BUFFER_NAMES or param_name.endswith(_SHARED_BUFFER_SUFFIXES)


#: The conditionals around a statement, from the outside in, each with the number of the arm: the ``id`` of the node, or for an ``if`` whose
#: test cannot change between two of them the text of the test.
_BranchPath = tuple[tuple[Union[int, str], int], ...]


def _tested(node: ast.If, bound: "Counter[str]") -> "tuple[Union[int, str], bool]":
    """What names the condition of *node*, and whether its test says ``not``.

    ``if pipe: X = fit(train)`` / ``else: X = train`` and a later ``if pipe: X[c] = ...`` go the same way, so the second never sees ``train``.
    That holds for a test of plain names which are bound at most once in the function."""
    negated = isinstance(node.test, ast.UnaryOp) and isinstance(node.test.op, ast.Not)
    test = node.test.operand if isinstance(node.test, ast.UnaryOp) and negated else node.test
    parts = list(walk_nodes(test))
    changes = any(isinstance(part, (ast.Call, ast.Await, ast.NamedExpr)) or (isinstance(part, ast.Name) and bound[part.id] > 1) for part in parts)
    return (id(node) if changes else ast.dump(test)), negated and not changes


def _branch_paths(func: ast.AST) -> "dict[int, _BranchPath]":
    """``{id(node) -> its branch path}``, a tuple of ``(id(If/Try), arm index)`` for each
    conditional arm the node sits inside.

    Two nodes whose paths disagree on the ARM of a shared ``If``/``Try`` can never both execute, so
    an alias established in one and a mutation performed in the other are not the same object's
    story. The pre-existing source-line ordering only defended against a REBIND in a sibling branch;
    it could still pair an alias in the ``if`` arm with a mutation in the ``else`` arm. Measured on
    a downstream repo (2026-09-03): ``if run_tags is None: run_tags = tags`` / ``else:
    run_tags.update(tags)`` was reported as a P0 caller-mutation leak, where the two lines are
    mutually exclusive by construction.
    """
    paths: dict[int, _BranchPath] = {}
    bound = Counter(node.id for node in nodes_of(func, ast.Name) if not isinstance(node.ctx, ast.Load))
    bound.update(node.arg for node in nodes_of(func, ast.arg))
    in_loops = {
        part.id
        for loop in nodes_of(func, ast.For, ast.AsyncFor, ast.While)
        if isinstance(loop, (ast.For, ast.AsyncFor, ast.While))
        for part in nodes_of(loop, ast.Name)
        if isinstance(part, ast.Name) and not isinstance(part.ctx, ast.Load)
    }
    bound.update(in_loops)  # one binding in a loop is a new one on every pass

    def visit(node: ast.AST, path: _BranchPath, looping: bool = False) -> None:
        """Walks the tree, tagging every statement with the branch arms it sits under."""
        paths[id(node)] = path
        looping = looping or isinstance(node, (ast.For, ast.AsyncFor, ast.While))
        arms: list[list] = []
        conditional: Union[int, str] = id(node)
        if isinstance(node, ast.If):
            visit(node.test, path, looping)
            conditional, negated = _tested(node, bound)
            # A later pass of the loop can take the other arm, when what the condition reads is bound anew on each pass.
            if not (looping and any(isinstance(part, ast.Name) and part.id in in_loops for part in walk_nodes(node.test))):
                arms = [node.orelse, node.body] if negated else [node.body, node.orelse]
        elif isinstance(node, TRY_NODES):
            arms = [node.body, *[h.body for h in node.handlers], node.orelse, node.finalbody]
        if arms:
            for index, arm in enumerate(arms):
                for stmt in arm:
                    visit(stmt, (*path, (conditional, index)), looping)
            return
        for child in child_nodes(node):
            visit(child, path, looping)

    visit(func, ())
    return paths


def _branches_are_exclusive(left: "_BranchPath", right: "_BranchPath") -> bool:
    """Whether two branch paths sit in different arms of the same conditional, or of two that test the same thing."""
    arms = dict(left)
    return any(arms.get(conditional, arm) != arm for conditional, arm in right)


def _augassign_target_is_a_scalar_counter(func: ast.AST, local_name: str, node: ast.AugAssign) -> bool:
    """Whether ``local += <numeric literal>`` is provably arithmetic on a NUMBER rather than an
    in-place mutation of a container the caller still holds.

    ``+=`` on an ``int``/``float`` rebinds the name (``x = x + 1``); on a list or a numpy array it
    mutates in place, so the numeric literal alone is not enough (``arr += 1`` is a real leak). The
    second half of the evidence is that the name is used as a SUBSCRIPT INDEX or as the operand of a
    comparison driving a ``while``/``if`` -- neither of which a numpy array can do (a truth-value
    test on an array raises). Together they are the ``i = l; while i < r: ... buf[i] ...; i += 1``
    hand-rolled loop counter, 3 of the 11 false P0s measured on a downstream repo (2026-09-03), all
    of them inside ``@njit`` kernels where that spelling is mandatory.
    """
    if not (isinstance(node.value, ast.Constant) and isinstance(node.value.value, (int, float)) and not isinstance(node.value.value, bool)):
        return False
    for other in nodes_of(func, ast.Subscript, ast.While, ast.If, ast.Call):
        if isinstance(other, ast.Subscript):
            index = _subscript_index(other)  # 3.8 wraps the index in ast.Index; `.slice` alone never matched a Name there
            if isinstance(index, ast.Name) and index.id == local_name:
                return True
        elif isinstance(other, (ast.While, ast.If)) and isinstance(other.test, ast.Compare):
            operands = [other.test.left, *other.test.comparators]
            if any(isinstance(o, ast.Name) and o.id == local_name for o in operands):
                return True
        elif isinstance(other, ast.Call) and isinstance(other.func, ast.Name) and other.func.id == "range":
            if any(isinstance(a, ast.Name) and a.id == local_name for a in other.args):
                return True
    return False


def _track_param_aliases(
    node: ast.AST,
    aliases: dict[str, str],
    alias_paths: "dict[str, _BranchPath]",
    param_names: set[str],
    node_path: "_BranchPath",
) -> None:
    """Update the alias maps for every name that ``node`` assigns."""
    for target, value in assigned(node):
        for part in target_parts(target):
            if not isinstance(part, ast.Name):
                continue
            if part is target and isinstance(value, ast.Name) and value.id in param_names:
                aliases[part.id] = value.id
                alias_paths[part.id] = node_path
            else:
                aliases.pop(part.id, None)  # reassigned to something else -- no longer a bare alias


def _mutated_aliases(
    node: ast.AST,
    aliases: dict[str, str],
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    param_annotations: dict[str, ast.expr | None],
    imports: ImportAliases,
) -> list[str]:
    """The locals that alias a parameter and that ``node`` mutates in place, each once."""
    if isinstance(node, ast.Call):
        receiver = node.func.value if isinstance(node.func, ast.Attribute) and node.func.attr in _DEFAULT_MUTATING_METHODS else None
        return [receiver.id] if isinstance(receiver, ast.Name) and receiver.id in aliases else []
    if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
        name = node.target.id
        rebinds = name not in aliases or (
            _is_known_immutable_scalar_annotation(param_annotations.get(aliases[name]), imports)
            or _param_default_looks_like_immutable_scalar(func, aliases[name])
            or _augassign_target_is_a_scalar_counter(func, name, node)
        )
        return [] if rebinds else [name]
    # alias[k] = v  /  alias[k] += v  /  del alias[k]
    written = [part for target in node.targets for part in target_parts(target)] if isinstance(node, ast.Delete) else stored_targets(node)
    names = [part.value.id for part in written if isinstance(part, ast.Subscript) and isinstance(part.value, ast.Name)]
    return [name for name in dict.fromkeys(names) if name in aliases]


def _find_param_aliasing_mutation(func: ast.FunctionDef | ast.AsyncFunctionDef, imports: ImportAliases) -> list[tuple[str, str, int]]:
    """Find ``local = param`` (bare Name-to-Name rebind, no ``.copy()``/``list()``/``dict()``/
    ``[*...]`` wrapping) followed later in the SAME function by an in-place mutation of ``local``
    (``+=``, ``.append``/``.extend``/``.update``/etc., or subscript-assign) -- the mutation then
    silently reaches the CALLER's object through ``param``, since no copy was ever made.

    Returns a list of ``(param_name, local_name, mutation_lineno)`` for each such site found.

    Nodes are processed in SOURCE-LINE order (not ``ast.walk``'s breadth-first order): mutually
    exclusive ``if``/``elif``/``else`` branches routinely reassign the same local name (e.g.
    ``res = obj`` in one branch, ``res = {}`` in a sibling branch, then ``res[key] = ...`` inside
    that sibling branch's own body) -- BFS order can pair a mutation from one branch against an
    alias established in a DIFFERENT, mutually-exclusive branch, a false positive found in the
    wild (``text/strings/jsonutils.py``) during the first real run of this scanner.

    An ``AugAssign`` (``+=``/``-=``/etc.) on a local aliasing a parameter
    annotated as a known-immutable scalar (``int``/``float``/``str``/
    ``bytes``/``bool``/``complex``, optionally ``| None``) is never flagged:
    unlike a mutable container's ``__iadd__``, augmented assignment on an
    immutable type always REBINDS the local name to a new object (``x = x -
    y``), never mutating the original -- confirmed false positive found in
    the wild (a `remaining -= slice_sec` loop over a `total: float`
    parameter) during the first real run of this scanner.
    """
    param_names = {name for name in _arg_names(func) if not _looks_like_a_shared_output_buffer(name)}
    if not any(
        isinstance(target, ast.Name) and isinstance(value, ast.Name) and value.id in param_names
        for node in nodes_of(func, *ASSIGNMENTS)
        for target, value in assigned(node)
    ):
        return []  # no local is another name of a parameter: the branches of the function need not be mapped
    param_annotations = _param_annotations(func)
    paths = _branch_paths(func)
    aliases: dict[str, str] = {}  # local_name -> param_name
    alias_paths: dict[str, _BranchPath] = {}  # local_name -> the branch path the alias was established in
    hits: list[tuple[str, str, int]] = []
    nodes = sorted(walk_nodes(func), key=lambda n: getattr(n, "lineno", 0))
    for node in nodes:
        node_path = paths.get(id(node), ())
        if isinstance(node, ASSIGNMENTS):
            _track_param_aliases(node, aliases, alias_paths, param_names, node_path)
        if not aliases:
            continue
        found = _mutated_aliases(node, aliases, func, param_annotations, imports)
        mutated = [name for name in found if not _branches_are_exclusive(alias_paths[name], node_path)]
        hits.extend((aliases[name], name, node.lineno) for name in mutated)  # type: ignore[attr-defined]  # a statement or a call: both have a line
    return hits


def scan_parameter_aliasing_mutation(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find ``local = param`` (bare rebind, no ``.copy()``) followed by an in-place mutation of
    ``local`` -- the mutation silently reaches the caller's object through the un-copied
    parameter reference.

    Confirmed real bug in the 2026-07-21 audit: ``database/db/upsert.py``'s
    ``returning_fields = history_fields; returning_fields += [hash_field]`` used
    ``list.__iadd__`` (in-place) to mutate the CALLER's own ``history_fields`` list, leaking
    ``hash_field`` into a history-table column list the caller never asked for it in.

    Three shapes are deliberately NOT reported, each measured as a false P0 on a fresh repo
    (2026-09-03, 11 findings, 11 false): a hand-rolled scalar loop counter (``i = l`` ... ``i += 1``
    with ``i`` used as an index or a loop bound -- ``+=`` on a number rebinds, it does not mutate);
    an alias and a mutation sitting in mutually exclusive arms of the same ``if``/``try``; and a
    parameter whose NAME declares it a caller-owned output buffer (``out``, ``*_shared``,
    ``*_buffer``), where writing through to the caller is the contract rather than the leak.

    Severity: P0 (silent cross-call state corruption, same class as a mutable-default leak).
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
            for param_name, local_name, lineno in _find_param_aliasing_mutation(node, ImportAliases.from_tree(tree)):
                findings.append(
                    Finding(
                        check="parameter_aliasing_mutation",
                        severity="P0",
                        file=rel,
                        line=lineno,
                        snippet=_line_text(src_lines, lineno),
                        detail=(
                            f"`{local_name} = {param_name}` (bare alias, no `.copy()`) then mutated "
                            f"in place -- this silently mutates the CALLER's `{param_name}` object "
                            "too, since no copy was ever made."
                        ),
                    )
                )

    each_py_file(root, exclude_dirs, visit)
    return findings


def scan_mutable_defaults(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find ``def f(x=[]) / ={} / =set() / =list() / =dict() / =set()`` defaults.

    Severity rule: parameter mutated in body -> P0 (state leaks across
    callers); not mutated -> Low (idiomatic-but-questionable, no
    observable bug today but reader trap and future-bug bait).
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda):
            fname = node.name if not isinstance(node, ast.Lambda) else "lambda"
            args = node.args
            # Pair every positional default with its corresponding name.
            pos_args = (*args.posonlyargs, *args.args)
            n_defaults = len(args.defaults)
            if n_defaults:
                paired = list(zip(pos_args[-n_defaults:], args.defaults))
            else:
                paired = []
            paired.extend((k, d) for k, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None)
            for arg_node, default in paired:
                label = _is_mutable_default(default, ImportAliases.from_tree(tree))
                if label is None:
                    continue
                mutated = _param_is_mutated(node, arg_node.arg)
                sev = "P0" if mutated else "Low"
                detail = f"def {fname}(..., {arg_node.arg}={label}()): " + (
                    "MUTATED in body -> shared state leaks across callers" if mutated else "default is mutable but never mutated in body (Low)"
                )
                findings.append(
                    Finding(
                        check="mutable_default",
                        severity=sev,
                        file=rel,
                        line=node.lineno,
                        snippet=_line_text(src_lines, node.lineno),
                        detail=detail,
                    )
                )

    each_py_file(root, exclude_dirs, visit)
    return findings
