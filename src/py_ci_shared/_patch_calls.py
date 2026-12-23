"""Which name a test replaces, and with what: ``patch("pkg.mod.NAME")``, ``patch.object(mod, "NAME", fake)``, ``patch.multiple(mod, NAME=fake)``,
``monkeypatch.setattr(mod, "NAME", fake)`` and the same calls of pytest-mock's ``mocker``, under whatever name they are imported.
"""

from __future__ import annotations

import ast
import builtins
from typing import NamedTuple, Optional, Union

from ._core import ImportAliases
from ._core.shared_helpers import argument, constant_of, text_of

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
        return called if isinstance(call.func, ast.Attribute) and aliases.called(call.func.value) == "patch" else None
    return called if called in ("patch", "setattr", "delattr") else None


def _creates(call: ast.Call, kind: str, name: str, tree: ast.AST) -> bool:
    if kind == "setattr" and isinstance(call.func, ast.Name):
        return True
    option, needed, position = _ALLOWS_A_NEW_NAME[kind]
    given = constant_of(argument(call, position, option), tree)
    return (given is not None and given.value is needed) or (option == "create" and hasattr(builtins, name))


def _put_there(value: Optional[ast.expr], aliases: ImportAliases) -> Optional[ast.expr]:
    """*value*, without ``DEFAULT``, which asks ``patch`` for a mock."""
    return None if value is None or aliases.called(value) == "DEFAULT" else value


def _dotted(text: Optional[str]) -> "Optional[tuple[str, str]]":
    """``("pkg.mod", "NAME")`` for ``pkg.mod.NAME``; ``None`` for a text that is no dotted name (``client.patch("/items/1.json")``)."""
    parts = (text or "").split(".")
    return (".".join(parts[:-1]), parts[-1]) if len(parts) > 1 and all(part.isidentifier() for part in parts) else None


def replaced_names(call: ast.Call, tree: ast.AST) -> "list[Replaced]":
    """The names that *call* replaces or removes, none for a call that is no patch or whose target the source does not tell."""
    aliases = ImportAliases.from_tree(tree)
    kind, target = _kind(call, aliases), argument(call, 0, "target")
    if kind is None or target is None:
        return []
    text = text_of(target, tree)
    if kind == "multiple":
        named = [(keyword.arg, keyword.value) for keyword in call.keywords if keyword.arg and keyword.arg not in _OPTIONS_OF_MULTIPLE]
        return [Replaced(text or target, name, _put_there(value, aliases), _creates(call, kind, name, tree)) for name, value in named]
    if text is not None:
        owner, name = _dotted(text) or ("", "")
        given = argument(call, 1, "new", "name")
        return [Replaced(owner, name, _put_there(given, aliases), _creates(call, kind, name, tree))] if name else []
    name = text_of(argument(call, 1, "attribute", "name"), tree) or ""
    return [Replaced(target, name, _put_there(argument(call, 2, "new", "value"), aliases), _creates(call, kind, name, tree))] if name else []


def injects_a_mock(call: ast.expr, tree: ast.AST) -> bool:
    """Whether the decorator *call* hands a mock of its own to the function: ``@patch(...)`` and ``@patch.object(...)``, unless told what to put there."""
    aliases = ImportAliases.from_tree(tree)
    kind = _kind(call, aliases) if isinstance(call, ast.Call) else None
    if kind not in ("patch", "object"):
        return False
    return _put_there(argument(call, 1 if kind == "patch" else 2, "new"), aliases) is None  # type: ignore[arg-type]  # a call, or kind is None
