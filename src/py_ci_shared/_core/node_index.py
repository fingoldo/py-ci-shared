"""One ``ast.walk`` per tree per process, shared by every gate.

Each gate used to walk every tree itself, several times: on mlframe the unresolved-import check walked 18M nodes
and the marker check 7.7M, most of the 12 minutes a full meta-suite run took. The parse cache already hands every
caller the SAME tree object while the file is unchanged, so what a walk finds can be kept next to it:

* :func:`nodes_of` -- the nodes of the given types, in ``ast.walk`` order, from one walk of the tree;
* :func:`tree_memo` -- any per-tree derived value (a module's import aliases, a file's marker analysis), computed once.

Both are keyed WEAKLY on the tree object: an entry lives exactly as long as its tree, so a tree the parse cache replaced
(or one a caller built with a plain ``ast.parse`` and dropped) is freed with everything derived from it. Holding the
tree strongly, as this module first did, pinned every superseded tree of a long-lived process (audit 2026-10-03 K-9).
The index never stores the root node itself (a value referencing its key would keep the key alive); a memo value
must not hold its tree for the same reason. Trees are shared and read-only (see :func:`py_ci_shared._core.source.parse_source`); a caller that
mutates one must not use these. :func:`clear` drops everything, and ``clear_parse_cache`` calls it.
"""

from __future__ import annotations

import ast
import functools
import itertools
import threading
import weakref
from array import array
from collections import deque
from operator import itemgetter
from collections.abc import Callable, Hashable, Iterator, Sequence
from typing import Any, Optional, TypeVar, Union, get_args, overload

T = TypeVar("T")
_A = TypeVar("_A", bound=ast.AST)
_B = TypeVar("_B", bound=ast.AST)
_C = TypeVar("_C", bound=ast.AST)
_D = TypeVar("_D", bound=ast.AST)

# tree -> {node type: (walk positions, [nodes]), several node types that were asked for together: [nodes]}, the root itself left out (position 0, see nodes_of). The positions are an unsigned 32-bit array: a list of ints costs 36 bytes a node (the int object and its slot), an array 4.
_INDEX: "weakref.WeakKeyDictionary[ast.AST, dict[type, tuple[Sequence[int], list[ast.AST]]]]" = weakref.WeakKeyDictionary()
# tree -> {key: value}
_MEMO: "weakref.WeakKeyDictionary[ast.AST, dict[Hashable, Any]]" = weakref.WeakKeyDictionary()
# tree or subtree root -> every node below it in ``ast.walk`` order, the root itself left out (a value referencing its key would keep the tree alive)
_DESCENDANTS: "weakref.WeakKeyDictionary[ast.AST, list[ast.AST]]" = weakref.WeakKeyDictionary()
_KINDS: "weakref.WeakKeyDictionary[ast.AST, frozenset[type]]" = weakref.WeakKeyDictionary()
_LOCK = threading.Lock()


def _all_node_types() -> "list[type]":
    found: "list[type]" = []
    todo = [ast.AST]
    while todo:
        cls = todo.pop()
        found.append(cls)
        todo.extend(cls.__subclasses__())
    return found


# every ``ast`` node type with its field names, filled once at import and only read afterwards (no lock needed); a node of an unknown subclass reads ``_fields`` directly
_FIELDS: "dict[type, tuple[str, ...]]" = {cls: getattr(cls, "_fields", ()) for cls in _all_node_types()}

# fields that never hold a node, whatever the class: names, numbers and flags
_PLAIN_FIELDS = frozenset(
    {"id", "attr", "arg", "asname", "module", "level", "kind", "type_comment", "simple", "conversion", "is_async", "rest", "kwd_attrs", "lineno", "tag", "is_lazy"}
)
# the same for fields whose name holds nodes in another class (``Import.names``, ``TypeAlias.name``, ``Return.value``)
_PLAIN_IN_CLASS = {
    "Constant": {"value"},
    "MatchSingleton": {"value"},
    "Global": {"names"},
    "Nonlocal": {"names"},
    **{name: {"name"} for name in ("FunctionDef", "AsyncFunctionDef", "ClassDef", "alias", "ExceptHandler", "MatchStar", "MatchAs", "TypeVar", "ParamSpec", "TypeVarTuple")},
}


def _declared_plain(cls: type, name: str) -> bool:
    """Whether Python itself says that the field holds no node (``_field_types``, Python 3.13): a later version can bring a flag that the lists above do not have."""
    declared = getattr(cls, "_field_types", {}).get(name)
    return declared is not None and not any(isinstance(part, type) and issubclass(part, ast.AST) for part in (declared, *get_args(declared)))


# node type -> its fields that can hold nodes: half of the fields of a typical tree hold none, and every walk paid for reading them
_NODE_FIELDS: "dict[type, tuple[str, ...]]" = {
    cls: tuple(name for name in fields if name not in _PLAIN_FIELDS and name not in _PLAIN_IN_CLASS.get(cls.__name__, ()) and not _declared_plain(cls, name))
    for cls, fields in _FIELDS.items()
    if cls.__module__ in ("ast", "_ast")
}


def _walk(node: ast.AST) -> "Iterator[ast.AST]":
    """The breadth-first walk itself (no caching); see :func:`walk`."""
    _ast, fields_of = ast.AST, _NODE_FIELDS
    todo = deque([node])
    pop, push, extend = todo.popleft, todo.append, todo.extend
    while todo:
        current = pop()
        fields = fields_of.get(type(current))
        for name in current._fields if fields is None else fields:
            value = getattr(current, name, None)
            if isinstance(value, _ast):
                push(value)
            elif value and isinstance(value, list):
                extend([item for item in value if isinstance(item, _ast)])
        yield current


def _walked(node: ast.AST) -> "list[ast.AST]":
    """:func:`_walk` as a list, a third faster: a field of ``_NODE_FIELDS`` holds a node, a list of nodes or None, so only a list is told apart, and the list is its own queue."""
    out: "list[ast.AST]" = [node]
    push, extend, fields_of = out.append, out.extend, _NODE_FIELDS
    for current in out:  # grows while it is read
        fields = fields_of.get(current.__class__)
        if fields is None:  # a class that ``ast`` does not have
            extend(child_nodes(current))
            continue
        for name in fields:
            value = getattr(current, name, None)
            if value is None:
                continue
            if value.__class__ is list:
                extend(value if None not in value else [item for item in value if item is not None])  # ``{**a}`` and ``*, key`` leave a None
            else:
                push(value)
    return out


def walk(node: ast.AST) -> "Iterator[ast.AST]":
    """``ast.walk`` with the same breadth-first order, about 1.5x faster: the stdlib version goes through two generator
    layers (``iter_child_nodes`` over ``iter_fields``) per node, and every gate here walks millions of nodes.

    A tree, or any subtree a gate walks (a function inside a module), is walked once per process: the node list is kept next to the node (weakly keyed, freed with it) and every
    later ``walk`` of that node replays it. On the mlframe suite gates called ``walk`` on the same trees 221 million times, almost all of them
    repeats. Trees are shared and read-only (see :func:`py_ci_shared._core.source.parse_source`); a caller that mutates one must not use this.
    """
    return itertools.chain((node,), _descendants(node))


def _descendants(tree: ast.AST) -> "list[ast.AST]":
    """Every node below *tree* in ``ast.walk`` order (the root left out), kept for any node, so a scanner that walks each function of a module costs one pass, not one per nesting level."""
    with _LOCK:
        hit = _DESCENDANTS.get(tree)
    if hit is not None:
        return hit
    rest = _walked(tree)
    del rest[0]  # the root
    with _LOCK:
        _DESCENDANTS[tree] = rest
    return rest


def _kinds_in(tree: ast.AST) -> "frozenset[type]":
    """The classes of the nodes below *tree*. A function has thirty of the hundred that there are, and a gate that asks for another one goes over none of its nodes."""
    kinds = _KINDS.get(tree)
    if kinds is None:
        kinds = _KINDS[tree] = frozenset(map(type, _descendants(tree)))
    return kinds


def child_nodes(node: ast.AST) -> "list[ast.AST]":
    """The direct children of *node*, in the order ``ast.iter_child_nodes`` yields them, as a list.

    The stdlib generator goes through ``iter_fields`` and a second generator layer per node; a gate that recurses over a tree calls it millions of times.
    This reads only the fields that can hold nodes and returns a plain list; callers that only iterate need no change.
    Keeping the list on the node was measured and does not pay: trees took 36% more memory and the first walk twice the time, for repeats 1.6 times faster.
    """
    fields = _NODE_FIELDS.get(type(node))
    out: "list[ast.AST]" = []
    if fields is not None:  # see _walked
        for name in fields:
            value = getattr(node, name, None)
            if value is None:
                continue
            if value.__class__ is list:
                out.extend(value if None not in value else [item for item in value if item is not None])
            else:
                out.append(value)
        return out
    for name in node._fields:
        value = getattr(node, name, None)
        if isinstance(value, ast.AST):
            out.append(value)
        elif value and isinstance(value, list):
            out.extend([item for item in value if isinstance(item, ast.AST)])
    return out


_BLOCK_FIELDS = frozenset({"body", "orelse", "finalbody", "handlers", "cases"})


_BLOCKS = {cls: tuple(name for name in fields if name in _BLOCK_FIELDS) for cls, fields in _FIELDS.items()}


def block_children(node: ast.AST) -> "list[ast.AST]":
    """The nodes held in *node*'s statement blocks (``body``, ``orelse``, ``finalbody``, ``handlers``, ``cases``), in field order.

    A ``def`` or ``class`` can only sit in a statement block, so a gate that looks for scopes visits these and never an expression: on a typical module that is a tenth of the nodes.
    A ``Lambda`` or ``IfExp`` ``body`` is one expression, not a block, and is not returned."""
    out: "list[ast.AST]" = []
    known = _BLOCKS.get(type(node))
    for name in [name for name in node._fields if name in _BLOCK_FIELDS] if known is None else known:
        value = getattr(node, name, None)
        if isinstance(value, list):
            out.extend([item for item in value if isinstance(item, ast.AST)])
    return out


def import_statements(tree: ast.AST) -> "list[Union[ast.Import, ast.ImportFrom]]":
    """Every ``import`` / ``from ... import`` statement of *tree*, found by walking statement blocks only (about a tenth of the nodes), in source order.

    A module that only needs its imports (an import graph, an alias table) no longer builds the whole per-type node index for them; the statements are
    the same ones ``nodes_of(tree, ast.Import, ast.ImportFrom)`` returns, up to order (that one is breadth-first). The list is shared: do not mutate it."""
    return tree_memo(tree, "py_ci_shared.import_statements", lambda: _import_statements(tree))


def _import_statements(tree: ast.AST) -> "list[Union[ast.Import, ast.ImportFrom]]":
    out: "list[Union[ast.Import, ast.ImportFrom]]" = []
    stack: "list[ast.AST]" = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            out.append(node)
        else:
            stack.extend(reversed(block_children(node)))
    return out


def parent_map(tree: ast.Module) -> "dict[int, Optional[ast.AST]]":
    """``{id(node): its parent node}`` for every node below *tree*, built once per tree and shared (do not mutate).

    A child of the module itself maps to ``None`` (the memo lives next to the tree and must not hold it); :func:`parent_of` turns that back into the tree. The expression
    contexts (``Load``, ``Store``, ``Del``) and the operator nodes (``Add``, ``Eq``, ``And``, ``Not``, ...) are one shared instance each in CPython, so they have no single parent and
    their entry is whichever node was seen last.
    """

    def build() -> "dict[int, Optional[ast.AST]]":
        out: "dict[int, Optional[ast.AST]]" = {}
        for node in _descendants(tree):
            for child in child_nodes(node):
                out[id(child)] = node
        for child in child_nodes(tree):
            out[id(child)] = None
        return out

    return tree_memo(tree, "py_ci_shared.parent_map", build)


def parent_of(tree: ast.Module, node: ast.AST) -> "Optional[ast.AST]":
    """The parent of *node* inside *tree* (the tree itself for a top-level statement), or ``None`` for the tree or a node not in it."""
    parents = parent_map(tree)
    if id(node) not in parents:
        return None
    return parents[id(node)] or tree


def _index(tree: ast.AST) -> "dict[type, tuple[Sequence[int], list[ast.AST]]]":
    with _LOCK:
        hit = _INDEX.get(tree)
    if hit is not None:
        return hit
    positions: "dict[type, array[int]]" = {}
    members: "dict[type, list[ast.AST]]" = {}
    nodes = _descendants(tree)
    for pos, node in enumerate(nodes, start=1):  # position 0 is the root: see nodes_of
        kind = type(node)
        if kind not in positions:
            positions[kind] = array("I")
            members[kind] = []
        positions[kind].append(pos)
        members[kind].append(node)
    by_type: "dict[type, tuple[Sequence[int], list[ast.AST]]]" = {kind: (positions[kind], members[kind]) for kind in positions}
    with _LOCK:
        _INDEX[tree] = by_type
    return by_type


@functools.cache
def _classes_of(types: "tuple[type, ...]") -> "frozenset[type]":
    """The node classes that are one of *types* or below it: a look into this set is half the price of ``isinstance`` with several types."""
    return frozenset(cls for cls in _all_node_types() if issubclass(cls, types))


@overload
def nodes_of(tree: ast.AST, node_type: "type[_A]", /) -> "list[_A]": ...


@overload
def nodes_of(tree: ast.AST, node_type: "type[_A]", other_type: "type[_B]", /) -> "list[Union[_A, _B]]": ...


@overload
def nodes_of(tree: ast.AST, node_type: "type[_A]", other_type: "type[_B]", third_type: "type[_C]", /) -> "list[Union[_A, _B, _C]]": ...


@overload
def nodes_of(
    tree: ast.AST, node_type: "type[_A]", other_type: "type[_B]", third_type: "type[_C]", fourth_type: "type[_D]", /
) -> "list[Union[_A, _B, _C, _D]]": ...


@overload
def nodes_of(tree: ast.AST, *types: "type[_A]") -> "list[_A]": ...


def nodes_of(tree: ast.AST, *types: type) -> "list[Any]":
    """Every node of *tree* that is an instance of one of *types*, in ``ast.walk`` order. Subclasses count, as with
    ``isinstance``. The returned list is shared: do not mutate it."""
    if not isinstance(tree, ast.Module):  # a function is asked a few times in a process: numbering its nodes by type pays from about ten questions on
        wanted = _classes_of(types)
        if wanted.isdisjoint(_kinds_in(tree)):
            return [tree] if isinstance(tree, types) else []
        found = [node for node in _descendants(tree) if node.__class__ in wanted]
        return [tree, *found] if isinstance(tree, types) else found
    by_type = _index(tree)
    merged = by_type.get(types)  # type: ignore[call-overload]
    if merged is not None:
        return merged  # type: ignore[no-any-return]
    hits = [by_type[kind] for kind in _classes_of(types) if kind in by_type]
    if isinstance(tree, types):  # the root is walk position 0 and is not stored in the index
        hits.insert(0, ([0], [tree]))
    if not hits:
        return []
    if len(hits) == 1:
        return hits[0][1]
    pairs = [pair for pos, nodes in hits for pair in zip(pos, nodes)]
    pairs.sort(key=itemgetter(0))  # sorted runs: one merge in C
    found = [node for _, node in pairs]
    if not isinstance(tree, types):  # see _INDEX: the root is not kept
        by_type[types] = found  # type: ignore[index, assignment]
    return found


def tree_memo(tree: ast.AST, key: Hashable, compute: "Callable[[], T]") -> T:
    """``compute()`` for (*tree*, *key*), computed once while the tree is cached. *key* names what is derived, and
    must include every argument the value depends on besides the tree."""
    missing = object()
    with _LOCK:
        hit = _MEMO.get(tree, {}).get(key, missing)
    if hit is not missing:
        return hit  # type: ignore[no-any-return]
    value = compute()
    with _LOCK:
        _MEMO.setdefault(tree, {})[key] = value
    return value


def tree_cached(fn: "Callable[[ast.Module], T]") -> "Callable[[ast.Module], T]":
    """Decorator: compute ``fn(tree)`` once per tree and return the same (shared, read-only) result afterwards.

    For a gate helper that is a pure function of one module tree (a scope map, a per-function table). The result must not hold the tree itself (see :func:`tree_memo`):
    keying by ``id(node)`` or holding descendants is fine, a list containing the module node is not.
    """
    key = f"{fn.__module__}.{fn.__qualname__}"

    @functools.wraps(fn)
    def wrapper(tree: ast.Module) -> T:
        return tree_memo(tree, key, lambda: fn(tree))

    return wrapper


class TreeVisitor:
    """``ast.NodeVisitor`` over :func:`child_nodes`: ``visit`` dispatches to ``visit_<NodeType>`` and ``generic_visit`` visits the children in field order.

    For a gate whose traversal carries state down the tree (a scope stack, a "inside a finally" counter) and so cannot be a flat :func:`nodes_of` query. It gives the same
    order and dispatch as the stdlib class, about twice as fast, and keeps hand-written visitors off ``ast.NodeVisitor`` (see ``tests/test_gates_use_shared_traversal.py``).
    """

    def visit(self, node: ast.AST) -> Any:
        """Call ``visit_<NodeType>`` when the subclass defines it, else :meth:`generic_visit`."""
        method = getattr(self, "visit_" + type(node).__name__, None)
        if method is None:
            return self.generic_visit(node)
        return method(node)

    def generic_visit(self, node: ast.AST) -> None:
        """Visit every child of *node*."""
        for child in child_nodes(node):
            self.visit(child)


def index_size() -> int:
    """How many trees have an index or a memo (both shrink as their trees are freed)."""
    with _LOCK:
        return len(set(_INDEX.keys()) | set(_MEMO.keys()))


def clear() -> None:
    """Drop every index and memo (frees memory; correctness never depends on it)."""
    with _LOCK:
        _INDEX.clear()
        _MEMO.clear()
        _DESCENDANTS.clear()
        _KINDS.clear()


def names_read(node: ast.AST) -> set[str]:
    """Every bare name read inside *node*."""
    return {n.id for n in walk(node) if isinstance(n, ast.Name)}


def docstring_ids(tree: ast.AST) -> set[int]:
    """``id()`` of each docstring: a bare string statement that opens a module, class or function body."""
    return tree_memo(tree, "py_ci_shared.docstring_ids", lambda: _docstring_ids(tree))


def _docstring_ids(tree: ast.AST) -> set[int]:
    """The docstring owners (module, class, function) come from the type index, and the set is kept per tree for every gate that asks; do not mutate it."""
    ids: set[int] = set()
    for node in nodes_of(tree, ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef):
        if node.body:  # type: ignore[attr-defined]
            first = node.body[0]  # type: ignore[attr-defined]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                ids.add(id(first.value))
    return ids


def function_nodes(tree: ast.AST) -> "Iterator[Union[ast.FunctionDef, ast.AsyncFunctionDef]]":
    """Every ``def`` and ``async def`` under *tree*, nested or not, in walk order."""
    for node in walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def dotted_name(node: ast.AST) -> str:
    """``a.b.C`` for a pure Name/Attribute chain; ``""`` for anything else."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def dotted_chain(node: ast.AST) -> str:
    """The attribute chain of *node* as written (``a.b.c``), without its root when the root is not a name (``f().g`` gives ``g``)."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def binop_operands(node: ast.AST, ops: "tuple[type, ...]") -> "list[Any]":
    """The operands of a chain of ``ops`` BinOps below *node*, left to right, without recursion.

    ``1 + 2 + ... + n`` is a left-nested tree as deep as it is long; a recursive walker over it hits the interpreter's recursion limit. This returns the
    leaves of the chain (the first node that is not one of ``ops``) in source order, so a caller folds them with a loop.
    """
    out: list[Any] = []
    pending: list[Any] = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, ast.BinOp) and isinstance(current.op, ops):
            pending.append(current.right)
            pending.append(current.left)
        else:
            out.append(current)
    return out


def postorder_fold(root: ast.AST, children: "Callable[[ast.AST], list[ast.AST]]", combine: "Callable[[ast.AST, list[Any]], Any]") -> Any:
    """``combine(node, [value of each child])`` evaluated bottom-up over the tree of *root*, with an explicit stack.

    *children* gives the nodes a node's value depends on (``[]`` for a leaf); *combine* is called once per node, after its children. A value is kept per
    node identity for the whole fold, so a node is combined once even when it is reached again.
    """
    values: dict[int, Any] = {}
    pending: list[tuple[ast.AST, bool]] = [(root, False)]
    while pending:
        node, expanded = pending.pop()
        kids = children(node)
        if expanded or not kids:
            values[id(node)] = combine(node, [values[id(kid)] for kid in kids])
        else:
            pending.append((node, True))
            pending.extend((kid, False) for kid in reversed(kids))
    return values[id(root)]


def ids_leading_to(tree: ast.Module, *types: "type[ast.AST]") -> "frozenset[int]":
    """Ids of the nodes of *types* and of all their ancestors. A subtree whose root is not among them holds no such node, so a visitor can skip it."""
    parents = parent_map(tree)
    out: "set[int]" = set()
    for node in nodes_of(tree, *types):
        current: "Optional[ast.AST]" = node
        while current is not None and id(current) not in out:
            out.add(id(current))
            current = parents.get(id(current))
    return frozenset(out)
