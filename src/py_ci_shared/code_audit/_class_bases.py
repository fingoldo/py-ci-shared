"""(internal) What an object can get from the bases of its class: the question behind every rule that says "this class has no such attribute".

The tree shows the attributes of the classes it defines. It does not show those that a base from another package brings along, and it says nothing at all
about an object that is only known by a ``Protocol``: that one belongs to whatever class happens to have the listed methods."""

from __future__ import annotations

import ast
import builtins
from collections import namedtuple
from collections.abc import Iterable, Mapping

from .._core.aliases import ImportAliases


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


def base_names(node: ast.ClassDef, aliases: ImportAliases) -> "set[str]":
    """The last name of each base of *node*: ``Generic`` for ``Generic[T]``, ``object`` when it has none."""
    parts = [base.value if isinstance(base, ast.Subscript) else base for base in node.bases]
    names = {(aliases.called(part) if isinstance(part, (ast.Name, ast.Attribute)) else None) or COMPUTED for part in parts}
    return names or {"object"}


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
