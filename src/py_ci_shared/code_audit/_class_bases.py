"""(internal) What an object can get from the bases of its class: the question behind every rule that says "this class has no such attribute".

The tree shows the attributes of the classes it defines. It does not show those that a base from another package brings along, and it says nothing at all
about an object that is only known by a ``Protocol``: that one belongs to whatever class happens to have the listed methods."""

from __future__ import annotations

import ast
import builtins
from collections import namedtuple
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Optional

from .._core.aliases import ImportAliases
from .._core.corpus import iter_files_pruned
from .._core.shared_helpers import annotated_class, assigned_names
from ._base import walk_nodes
from ._batched import corpus_index, merge_sets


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


def modules_of(root: Path, exclude_dirs: "frozenset[str]") -> "frozenset[str]":
    """Every dotted name under which a file of the tree can be imported: each tail of its path, with the name of *root* in front.

    It walks the whole tree also when a scan goes over it in slices."""
    names: set[str] = set()
    for file in iter_files_pruned(root, (".py",)):
        if exclude_dirs.intersection(file.relative_to(root).parts[:-1]):
            continue
        parts = (root.resolve().name, *file.relative_to(root).with_suffix("").parts)
        parts = parts[:-1] if parts[-1] == "__init__" else parts
        names.update(".".join(parts[start:end]) for start in range(len(parts)) for end in range(start + 1, len(parts) + 1))
    return frozenset(names)


@corpus_index(merge_sets)
def tree_modules(root: Path, exclude_dirs: "frozenset[str]") -> "frozenset[str]":
    """:func:`modules_of` as a summary that a scan in slices computes before its loop."""
    return modules_of(root, exclude_dirs)


def is_foreign(qualified: str, modules: "frozenset[str]") -> bool:
    """Whether *qualified* comes from a module that the tree does not have, so that a class of the same last name in the tree is another class."""
    module = qualified.rpartition(".")[0]
    return bool(module) and not module.startswith(".") and module not in modules


def own_class_called(node: ast.AST, aliases: ImportAliases, modules: "frozenset[str]") -> Optional[str]:
    """The last name of what *node* calls or names, when it is not from outside the tree."""
    qualified = aliases.qualified_name(node)
    return None if qualified is None or is_foreign(qualified, modules) else qualified.rpartition(".")[2]


def own_annotated(annotation: "Optional[ast.expr]", aliases: ImportAliases, modules: "frozenset[str]") -> Optional[str]:
    """:func:`annotated_class` for a class that is not from outside the tree."""
    return annotated_class(annotation, aliases, lambda name: is_foreign(name, modules))


def base_names(node: ast.ClassDef, aliases: ImportAliases, modules: "frozenset[str]") -> "set[str]":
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
    plain = (node for node in walk_nodes(func) if isinstance(node, ast.Assign))
    bound = (pair for node in plain for pair in assigned_names(node))
    return {name for name, value in bound if name in typed and not (isinstance(value, ast.Call) and aliases.called(value) == typed[name])}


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
