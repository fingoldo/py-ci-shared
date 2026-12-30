"""Which name a test replaces, and with what: ``patch("pkg.mod.NAME")``, ``patch.object(mod, "NAME", fake)``, ``patch.multiple(mod, NAME=fake)``,
``monkeypatch.setattr(mod, "NAME", fake)`` and the same calls of pytest-mock's ``mocker``, under whatever name they are imported. And which function of the test
file ``fake`` is.
"""

from __future__ import annotations

import ast
import builtins
from typing import NamedTuple, Optional, Union

from ._core import ImportAliases, nodes_of, parent_map, tree_memo
from ._core.assignments import assigned, target_parts
from ._core.scopes import SCOPE_TYPES, function_param_names, own_nodes_list
from ._core.shared_helpers import argument, constant_of, head_name, text_of

#: What ``patch.multiple(m, X=1, create=True)`` takes for itself; every other keyword is a name of *m*.
_OPTIONS_OF_MULTIPLE = frozenset({"target", "spec", "create", "spec_set", "autospec", "new_callable"})
#: The option that lets a call name something its object lacks, with the value that does and its place among the arguments.
_ALLOWS_A_NEW_NAME = {
    "setattr": ("raising", False, 3),
    "delattr": ("raising", False, 2),
    "patch": ("create", True, 3),
    "object": ("create", True, 4),
    "multiple": ("create", True, 2),
}


class Replaced(NamedTuple):
    """One name that a call replaces or removes."""

    #: The object as the call has it, or its dotted name from the text of ``patch("pkg.mod.NAME")``.
    owner: "Union[ast.expr, str]"
    name: str
    #: What takes the place of the name; ``None`` when the call makes a mock itself, or removes the name.
    given: "Optional[ast.expr]"
    #: Whether the call also works on an object that has no such name: the builtin ``setattr``, ``create=True``, ``raising=False``, and
    #: ``patch("pkg.mod.open")``, because ``patch`` puts a builtin into any module.
    creates: bool


def _kind(call: ast.Call, aliases: ImportAliases) -> Optional[str]:
    """``patch``, ``object``, ``multiple``, ``setattr`` or ``delattr``; ``None`` for any other call."""
    called = aliases.called(call)
    if called in ("object", "multiple"):
        return called if isinstance(call.func, ast.Attribute) and aliases.is_called(call.func.value, "patch") else None
    return called if called in ("patch", "setattr", "delattr") else None


_KINDS = frozenset({"patch", "object", "multiple", "setattr", "delattr"})


def patch_calls(tree: ast.Module) -> "list[ast.Call]":
    """The calls of the file that can replace a name, in ``ast.walk`` order: :func:`replaced_names` finds nothing in any other. Found once per tree (do not mutate)."""

    def build() -> "list[ast.Call]":
        mapping = ImportAliases.from_tree(tree).mapping
        names = {name for name, target in mapping.items() if target.rpartition(".")[2] in _KINDS} | (_KINDS - mapping.keys())
        return [
            call
            for call in nodes_of(tree, ast.Call)
            if (isinstance(call.func, ast.Attribute) and call.func.attr in _KINDS) or (isinstance(call.func, ast.Name) and call.func.id in names)
        ]

    return tree_memo(tree, "_patch_calls.patch_calls", build)


def _creates(call: ast.Call, kind: str, name: str, tree: ast.AST) -> bool:
    if kind == "setattr" and isinstance(call.func, ast.Name):
        return True
    option, needed, position = _ALLOWS_A_NEW_NAME[kind]
    given = constant_of(argument(call, position, option), tree)
    return (given is not None and given.value is needed) or (option == "create" and hasattr(builtins, name))


def _put_there(value: Optional[ast.expr], aliases: ImportAliases) -> Optional[ast.expr]:
    """*value*, without ``DEFAULT``, which asks ``patch`` for a mock."""
    return None if value is None or aliases.is_called(value, "DEFAULT") else value


def _dotted(text: Optional[str]) -> "Optional[tuple[str, str]]":
    """``("pkg.mod", "NAME")`` for ``pkg.mod.NAME``; ``None`` for a text that is no dotted name (``client.patch("/items/1.json")``)."""
    parts = (text or "").split(".")
    return (".".join(parts[:-1]), parts[-1]) if len(parts) > 1 and all(part.isidentifier() for part in parts) else None


def _new_value(call: ast.Call, kind: str, position: int, names: "tuple[str, ...]", aliases: ImportAliases) -> Optional[ast.expr]:
    return None if kind == "delattr" else _put_there(argument(call, position, *names), aliases)


def replaced_names(call: ast.Call, tree: ast.AST) -> "tuple[Replaced, ...]":
    """The names that *call* replaces or removes, none for a call that is no patch or whose target the source does not tell. Read once per call of a tree."""
    known: "dict[ast.Call, tuple[Replaced, ...]]" = tree_memo(tree, "_patch_calls.replaced_names", dict)
    if call not in known:
        known[call] = tuple(_replaced_by(call, tree))
    return known[call]


def _replaced_by(call: ast.Call, tree: ast.AST) -> "list[Replaced]":
    aliases = ImportAliases.from_tree(tree)
    kind = _kind(call, aliases)
    target = argument(call, 0, "target") if kind is not None else None
    if kind is None or target is None:
        return []
    text = text_of(target, tree)
    if kind == "multiple":
        named = [(keyword.arg, keyword.value) for keyword in call.keywords if keyword.arg and keyword.arg not in _OPTIONS_OF_MULTIPLE]
        return [Replaced(text or target, name, _put_there(value, aliases), _creates(call, kind, name, tree)) for name, value in named]
    if text is not None:
        owner, name = _dotted(text) or ("", "")
        given = _new_value(call, kind, 1, ("new", "name"), aliases)
        return [Replaced(owner, name, given, _creates(call, kind, name, tree))] if name else []
    name = text_of(argument(call, 1, "attribute", "name"), tree) or ""
    given = _new_value(call, kind, 2, ("new", "value"), aliases)
    return [Replaced(target, name, given, _creates(call, kind, name, tree))] if name else []


def injects_a_mock(call: ast.expr, tree: ast.AST) -> bool:
    """Whether the decorator *call* hands a mock of its own to the function: ``@patch(...)`` and ``@patch.object(...)``, unless told what to put there."""
    aliases = ImportAliases.from_tree(tree)
    kind = _kind(call, aliases) if isinstance(call, ast.Call) else None
    if kind not in ("patch", "object"):
        return False
    return _put_there(argument(call, 1 if kind == "patch" else 2, "new"), aliases) is None  # type: ignore[arg-type]  # a call, or kind is None


# --------------------------------------------------------------------------------------------------------------------
# what is put there

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
#: A function that a test writes to stand in for a real one.
StandIn = Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda]
_Scope = Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module]


def _scopes_around(node: ast.AST, tree: ast.Module) -> "list[_Scope]":
    """The functions and classes in whose body *node* stands, the innermost first, then the module. A decorator runs around its function, not in it."""
    parents = parent_map(tree)
    around: "list[_Scope]" = []
    child, parent = node, parents.get(id(node))
    while parent is not None:
        if isinstance(parent, (*_FUNCTIONS, ast.ClassDef)) and any(child is statement for statement in parent.body):
            around.append(parent)
        child, parent = parent, parents.get(id(parent))
    return [*around, tree]


def _given_by(node: ast.AST) -> "list[tuple[str, ast.AST]]":
    """The names that *node* binds, each with what it gets: a ``def``, the value of an assignment, or *node* itself for a loop, a ``with``, an import and an
    unpacked value."""
    if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
        return [(node.name, node)]
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return [(name, node) for name in ImportAliases.from_tree(node).mapping]
    pairs: "list[tuple[ast.expr, ast.AST]]" = list(assigned(node))
    if isinstance(node, (ast.For, ast.AsyncFor)):
        pairs.append((node.target, node))
    if isinstance(node, (ast.With, ast.AsyncWith)):
        pairs += [(item.optional_vars, node) for item in node.items if item.optional_vars is not None]
    return [(part.id, value if part is target else node) for target, value in pairs for part in target_parts(target) if isinstance(part, ast.Name)]


def _bindings(scope: _Scope) -> "dict[str, list[tuple[int, ast.AST]]]":
    """What each name of *scope* gets, with the line, in source order."""

    def build() -> "dict[str, list[tuple[int, ast.AST]]]":
        table: "dict[str, list[tuple[int, ast.AST]]]" = {}
        for node in own_nodes_list(scope.body, SCOPE_TYPES):
            for name, value in _given_by(node):
                table.setdefault(name, []).append((getattr(node, "lineno", 0), value))
        return {name: sorted(found, key=lambda pair: pair[0]) for name, found in table.items()}

    return tree_memo(scope, "_patch_calls._bindings", build)


def _function_behind(name: str, call: ast.Call, tree: ast.Module) -> Optional[StandIn]:
    """The ``def`` or lambda that *name* is where *call* stands; None for a parameter, and for whatever else the name is bound to."""
    for depth, scope in enumerate(_scopes_around(call, tree)):
        if name in function_param_names(scope):
            return None
        if depth and isinstance(scope, ast.ClassDef):
            continue  # a class body is invisible to the functions written inside it
        bound = [value for line, value in _bindings(scope).get(name, []) if depth or line <= call.lineno]
        if bound:
            last = bound[-1]
            return last if isinstance(last, (*_FUNCTIONS, ast.Lambda)) else None
    return None


def stand_ins(call: ast.Call, tree: ast.Module) -> "list[tuple[Replaced, StandIn]]":
    """The functions of the file that *call* puts in the place of a name, as its new value or as the ``side_effect=`` of the mock that it puts there."""
    effect = next((keyword.value for keyword in call.keywords if keyword.arg == "side_effect"), None)
    out: "list[tuple[Replaced, StandIn]]" = []
    for replaced in replaced_names(call, tree):
        for value in (replaced.given, effect):
            function = _function_behind(value.id, call, tree) if isinstance(value, ast.Name) else value
            if isinstance(function, (*_FUNCTIONS, ast.Lambda)):
                out.append((replaced, function))
    return out


def patched_name(replaced: Replaced, aliases: ImportAliases) -> Optional[str]:
    """``pkg.mod.fn`` for a patch that names it as a text, or as an attribute of an imported module or class; None for an attribute of a local object."""
    owner = replaced.owner
    if not isinstance(owner, str):
        owner = (aliases.qualified_name(owner) or "") if aliases.is_imported(head_name(owner) or "") else ""
    return f"{owner}.{replaced.name}" if owner else None
