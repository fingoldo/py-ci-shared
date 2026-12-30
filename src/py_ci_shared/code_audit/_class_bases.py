"""(internal) What an object can get from the bases of its class: the question behind every rule that says "this class has no such attribute".

The tree shows the attributes of the classes it defines. It does not show those that a base from another package brings along, and it says nothing at all
about an object that is only known by a ``Protocol``: that one belongs to whatever class happens to have the listed methods."""

from __future__ import annotations

import ast
import builtins
import os
from collections import namedtuple
from collections.abc import Container, Iterable, Mapping
from pathlib import Path
from typing import Optional

from .._core.aliases import ImportAliases
from .._core.corpus import iter_files_pruned, relative_posix
from .._core.lockstep import once_in_step
from .._core.node_index import nodes_of
from .._core.shared_helpers import ASSIGNMENTS, annotated_class, assigned_names
from .._core.visit_state import AskedNames
from ._base import walk_nodes


def _attributes(*classes: type) -> "frozenset[str]":
    """The names that *classes* give to an object, without the ones like ``__len__``: no rule judges those."""
    return frozenset(name for cls in classes for name in dir(cls) if not name.startswith("__"))


#: What the bases from outside the tree that every reader knows give to a class. Any other one can bring any attribute.
FOREIGN_BASES: "dict[str, frozenset[str]]" = {
    **{name: _attributes(cls) for name, cls in vars(builtins).items() if isinstance(cls, type)},
    **dict.fromkeys(("ABC", "Generic", "Protocol"), frozenset()),
    "NamedTuple": _attributes(namedtuple("_Row", ())),
    **dict.fromkeys(("Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"), _attributes(str, int) | {"name", "value"}),
}

#: Stands for a base that is computed (``class Row(make_base())``).
COMPUTED = "?"


def modules_of(root: Path, exclude_dirs: "frozenset[str]") -> AskedNames:
    """Every dotted name under which a file of the tree can be imported: each tail of its path, with the name of *root* in front."""
    key = "modules_of", os.fspath(root), exclude_dirs
    return AskedNames("modules", once_in_step(key, lambda: _module_names(root, exclude_dirs)))


def _module_names(root: Path, exclude_dirs: "frozenset[str]") -> "set[str]":
    names: set[str] = set()
    top = root.resolve().name
    for file in iter_files_pruned(root, (".py",)):
        *folders, name = relative_posix(file, root).split("/")
        if not exclude_dirs.isdisjoint(folders):
            continue
        parts = [top, *folders] if name == "__init__.py" else [top, *folders, name[: -len(".py")]]
        names.update([".".join(parts[start:end]) for start in range(len(parts)) for end in range(start + 1, len(parts) + 1)])
    return names


def is_foreign(qualified: str, modules: "Container[str]") -> bool:
    """Whether *qualified* comes from a module that the tree does not have, so that a class of the same last name in the tree is another class."""
    module = qualified.rpartition(".")[0]
    return bool(module) and not module.startswith(".") and module not in modules


def own_class_called(node: ast.AST, aliases: ImportAliases, modules: "Container[str]") -> Optional[str]:
    """The last name of what *node* calls or names, when it is not from outside the tree."""
    qualified = aliases.qualified_name(node)
    return None if qualified is None or is_foreign(qualified, modules) else qualified.rpartition(".")[2]


def own_annotated(annotation: "Optional[ast.expr]", aliases: ImportAliases, modules: "Container[str]") -> Optional[str]:
    """:func:`annotated_class` for a class that is not from outside the tree."""
    return annotated_class(annotation, aliases, lambda name: is_foreign(name, modules))


def base_names(node: ast.ClassDef, aliases: ImportAliases, modules: "Container[str]") -> "set[str]":
    """The last name of each base of *node*: ``Generic`` for ``Generic[T]``, ``object`` when it has none. A base from another package that only shares its last
    name with something keeps its full name, unless every reader knows what it gives."""
    names: set[str] = set()
    for base in node.bases:
        part = base.value if isinstance(base, ast.Subscript) else base
        qualified = aliases.qualified_name(part) if isinstance(part, (ast.Name, ast.Attribute)) else None
        last = qualified.rpartition(".")[2] if qualified else COMPUTED
        if qualified and "." in qualified and last == node.name:
            names.add(COMPUTED)  # ``class Thread(threading.Thread)``: by its last name the base would be the class itself
        else:
            names.add(qualified if qualified and last not in FOREIGN_BASES and is_foreign(qualified, modules) else last)
    return names or {"object"}


def rebound_parameters(func: ast.AST, typed: "Mapping[str, str]", aliases: ImportAliases) -> "set[str]":
    """The parameters in *typed* (name to class) that the function binds again to something else than a new object of that class: ``p = wrap(p)``."""
    plain = (node for node in nodes_of(func, ast.Assign))
    bound = (pair for node in plain for pair in assigned_names(node))
    return {name for name, value in bound if name in typed and not (isinstance(value, ast.Call) and aliases.called(value) == typed[name])}


def _local_classes(
    func: "ast.FunctionDef | ast.AsyncFunctionDef", wanted: "set[str]", aliases: ImportAliases, modules: "Container[str]"
) -> "dict[str, list[str]]":
    """``{local variable name -> classes}`` for the *wanted* names, inferred within ONE function: a parameter annotated with a class, and an assignment
    that annotates a class or calls its constructor directly.

    Conservative on purpose (a missed binding only costs a missed finding, never a false one): a function return, an attribute chain and a parameter
    that is bound again to something else are left untracked rather than guessed at."""
    classes: "dict[str, list[str]]" = {}
    args = func.args
    for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
        cls = own_annotated(arg.annotation, aliases, modules) if arg.arg in wanted else None
        if cls is not None:
            classes[arg.arg] = [cls]
    for name in rebound_parameters(func, {name: options[0] for name, options in classes.items()}, aliases) if classes else ():
        del classes[name]
    for node in nodes_of(func, *ASSIGNMENTS):
        if not isinstance(node, ASSIGNMENTS):
            continue
        bound = [(name, own_class_called(value, aliases, modules)) for name, value in assigned_names(node) if name in wanted and isinstance(value, ast.Call)]
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id in wanted:
            bound.insert(0, (node.target.id, own_annotated(node.annotation, aliases, modules)))
        for name, cls in bound:
            if cls is not None:
                classes.setdefault(name, []).append(cls)
    return classes


def receiver_classes(tree: ast.Module, receivers: "Iterable[ast.AST]", aliases: ImportAliases, modules: "Container[str]") -> "dict[int, list[str]]":
    """``{id(node) -> classes}`` for each of *receivers* that is visibly an object of a class: a constructor call, or a local that a function around it types.

    The classes come in the order of the code, those of the innermost function last. Which of them the tree defines is for the caller to say, once it
    has seen all of the tree."""
    classes: "dict[int, list[str]]" = {}
    names: "list[ast.Name]" = []
    for node in receivers:
        if isinstance(node, ast.Name):
            names.append(node)
        elif isinstance(node, ast.Call):
            built = own_class_called(node, aliases, modules)
            if built is not None:
                classes[id(node)] = [built]
    for func in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef) if names else ():
        first = min(node.lineno for node in (func, *func.decorator_list))
        near = [node for node in names if first <= node.lineno <= (func.end_lineno or node.lineno)]
        inside = set(map(id, walk_nodes(func))) if near else set()
        here = [node for node in near if id(node) in inside]
        local = _local_classes(func, {node.id for node in here}, aliases, modules) if here else {}
        for node in here:
            if node.id in local:
                classes.setdefault(id(node), []).extend(local[node.id])
    return classes


class ClassFamilies:
    """The classes of the tree with the names of their bases. Two classes of one name count as one that has the bases of both."""

    def __init__(self, bases: "Mapping[str, Iterable[str]]") -> None:
        self._bases = {name: set(parents) for name, parents in bases.items()}
        self._derived: dict[str, set[str]] = {}
        for name, parents in self._bases.items():
            for parent in parents:
                self._derived.setdefault(parent, set()).add(name)

    def family(self, name: str) -> "set[str]":
        """Every class of the tree or outside it that an object known as *name* can have an attribute from.

        Such an object can belong to a class derived from *name*, and that one can have other bases: ``self`` in a mixin is the estimator it is mixed into."""
        return {member for one in _reachable(name, self._derived) for member in _reachable(one, self._bases)}

    def is_protocol(self, name: str) -> bool:
        return "Protocol" in self._bases.get(name, ())

    def is_own(self, name: str, unreadable: "Iterable[str]" = ()) -> bool:
        """Whether the tree shows all that it gives itself to an object known as *name*; a base from another package may give it more. *unreadable*: the classes
        that set attributes by computed names."""
        return not self.is_protocol(name) and not any(one in unreadable for one in self.family(name))

    def is_known(self, name: str, unreadable: "Iterable[str]" = ()) -> bool:
        """Whether every attribute of an object known as *name* stands in the tree."""
        return self.is_own(name, unreadable) and all(one in self._bases or one in FOREIGN_BASES for one in self.family(name))


def _reachable(start: str, edges: "Mapping[str, set[str]]") -> "set[str]":
    seen: set[str] = set()
    pending = [start]
    while pending:
        current = pending.pop()
        if current not in seen:
            seen.add(current)
            pending.extend(edges.get(current, ()))
    return seen
