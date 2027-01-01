"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs.

Shared-gate counterpart: py_ci_shared.config_getattr_default_parity compares a getattr default with a
pydantic schema default. This scanner reports a getattr literal naming a field a dataclass does not have.
"""

from __future__ import annotations

import ast
from collections.abc import Container, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of
from .._core.shared_helpers import constant_of
from .._core.unparse import unparse_stable
from .getattr_unknown_attribute import _dynamic_attribute_classes
from ._base import _rel, Finding, module_level_names, names_put_into_dict, setattr_names
from ._base import _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse
from ._class_bases import FOREIGN_BASES, ClassFamilies, base_names, modules_of, receiver_classes

__all__ = ["scan_getattr_literal_on_known_dataclass"]


def _class_shapes(tree: ast.Module, modules: "Container[str]") -> tuple[dict[str, set[str]], dict[str, set[str]], set[str]]:
    """``(own members, base class names, @dataclass-decorated class names)`` for every class here.

    "Own members" is deliberately wider than the annotated fields: a method or a property is a real
    attribute of the instance, and reporting ``getattr(c, "helper", None)`` on one is a false
    positive on correct code.
    """
    members: dict[str, set[str]] = {}
    bases: dict[str, set[str]] = {}
    decorated: set[str] = set()
    aliases = ImportAliases.from_tree(tree)
    for node in nodes_of(tree, ast.ClassDef):
        # Two modules can define same-named classes; union the shapes rather than let the last one
        # win, so an unrelated namesake can never make a correct read look like a miss.
        members.setdefault(node.name, set()).update(module_level_names(node))
        bases.setdefault(node.name, set()).update(base_names(node, aliases, modules))
        if any(aliases.is_called(dec, "dataclass") for dec in node.decorator_list):
            decorated.add(node.name)
    return members, bases, decorated


def _known_members(decorated: set[str], members: dict[str, set[str]], bases: dict[str, set[str]], dynamic: set[str]) -> dict[str, set[str]]:
    """``{dataclass -> every member an object known as that dataclass can have}``, without the dataclasses that have a base from another package
    or that take names which only the running program knows (*dynamic*).

    The members of a class derived from it count: ``getattr(event, "user_id", None)`` with ``event: Event`` asks whether this event is a ``UserEvent``."""
    families = ClassFamilies(bases)
    return {
        cls: {member for one in families.family(cls) for member in (*members.get(one, ()), *FOREIGN_BASES.get(one, ()))}
        for cls in decorated
        if families.is_known(cls, dynamic)
    }


@dataclass(frozen=True)
class _Read:
    """A ``getattr(x, "name", default)``. Whether it is a finding depends on the classes of the whole tree."""

    #: The classes that *x* can be an instance of: the last one that is a known dataclass counts.
    classes: "tuple[str, ...]"
    receiver: str
    literal: str
    file: str
    line: int
    snippet: str


def _attribute_store_names(tree: ast.Module) -> set[str]:
    """Names assigned as attributes somewhere in one module (``anything.name = ...``, ``setattr(anything, "name", ...)``, ``anything.__dict__["name"] = ...``)."""
    return setattr_names(tree) | names_put_into_dict(tree) | {node.attr for node in nodes_of(tree, ast.Attribute) if isinstance(node.ctx, ast.Store)}


def _getattr_literal_reads(tree: ast.Module, aliases: ImportAliases, modules: "Container[str]", rel: str, py: Path) -> "Iterator[_Read]":
    """The three-argument ``getattr`` calls of a module that give a literal name and whose receiver is an instance of a class."""
    calls: "list[tuple[ast.Call, str]]" = []
    for node in nodes_of(tree, ast.Call):
        if not (isinstance(node.func, ast.Name) and node.func.id == "getattr") or len(node.args) != 3 or node.keywords:
            continue
        name_arg = constant_of(node.args[1], tree)
        if name_arg is not None and isinstance(name_arg.value, str) and not name_arg.value.startswith("__"):
            calls.append((node, name_arg.value))
    if not calls:
        return
    classes = receiver_classes(tree, [node.args[0] for node, _literal in calls], aliases, modules)
    for node, literal in calls:
        options = classes.get(id(node.args[0]))
        if options:
            yield _Read(tuple(options), unparse_stable(node.args[0]), literal, rel, node.lineno, _line_text(_read_src_lines(py), node.lineno))


def _getattr_literal_finding(read: _Read, known: dict[str, set[str]], dynamic_attrs: set[str]) -> "Optional[Finding]":
    """The P1 finding for a read from an instance of a known dataclass that lacks the name, else None."""
    cls_name = next((name for name in reversed(read.classes) if name in known), None)
    if cls_name is None or read.literal in known[cls_name] or read.literal in dynamic_attrs:
        return None
    return Finding(
        check="getattr_literal_on_known_dataclass",
        severity="P1",
        file=read.file,
        line=read.line,
        snippet=read.snippet,
        detail=(
            f"getattr({read.receiver}, {read.literal!r}, default): {read.receiver} is a {cls_name!r} "
            f"instance and {cls_name!r} has no attribute named {read.literal!r} ({sorted(known[cls_name])!r} "
            "are its known attributes, inherited ones included) - this call can only ever return the default."
        ),
    )


def scan_getattr_literal_on_known_dataclass(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find ``getattr(x, "literal", default)`` where ``x`` is a KNOWN dataclass instance whose real fields
    do not include ``"literal"``.

    Narrower and stronger than ``scan_getattr_unknown_attribute``: that rule only catches a name that is an
    attribute of NOTHING anywhere in the tree, so it misses the sharper case of a name that IS a real field
    on some OTHER class but not on the one actually being read - which is exactly the shape of a printer
    written against a stale or wrong dataclass shape (``out.plan.steps`` when ``Sheet`` has never had a
    ``steps`` field, but some unrelated class happens to).

    ``x``'s type is inferred locally and conservatively per function - a parameter annotated with a known
    dataclass's name, a variable just assigned from that dataclass's own constructor call, or that call itself. Anything this
    cannot resolve is left alone rather than guessed at, by design: the false-positive cost of guessing wrong
    here is a reader sent to inspect correct code for nothing, and duck-typing across an intentional boundary
    (an object built one way and read as if built another) is the one legitimate escape hatch this leaves
    unflagged.

    A literal is also excluded when it is assigned as an attribute ANYWHERE in the tree
    (``anything.literal = ...``), tree-wide and untyped - a dataclass instance that gains fields dynamically
    (a sibling module doing ``state.cache = ...`` on an instance passed in) is real, direct evidence the name
    is a legitimate attribute, even though it is invisible to ``_dataclass_fields``'s literal-annotation walk.
    Measured: without this widening, three genuinely wired dynamic-attribute reads on one project's dataclass
    (a batch-precompute cache and two per-call scratch flags, each set via ``instance.name = value`` from a
    sibling module) reported as this class's flagship defect while being correct, live code.

    Only the THREE-argument form is reported, same reasoning as ``scan_getattr_unknown_attribute``: two-arg
    ``getattr(obj, "name")`` raises on a miss and needs no scanner.

    Severity: P1 - the same class of silent, test-invisible defect ``scan_getattr_unknown_attribute``
    documents, found by a project that shipped `out.plan.steps`/`out.flows.lines` against dataclasses whose
    real fields were `ask`/`obtain`/`refused`/`notes` and `hypotheses`/`mechanisms`/`findings`/`flows` - two
    panels of the same flagship demo printed empty while the work behind them was computed and paid for.
    """
    all_members: dict[str, set[str]] = {}
    all_bases: dict[str, set[str]] = {}
    decorated: set[str] = set()
    dynamic_attrs: set[str] = set()
    dynamic: set[str] = set()
    reads: "list[_Read]" = []
    modules = modules_of(root, exclude_dirs)

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        module_members, module_bases, module_decorated = _class_shapes(tree, modules)
        for cls, own in module_members.items():
            all_members.setdefault(cls, set()).update(own)
        for cls, parents in module_bases.items():
            all_bases.setdefault(cls, set()).update(parents)
        decorated.update(module_decorated)
        dynamic_attrs.update(_attribute_store_names(tree))
        dynamic.update(_dynamic_attribute_classes(tree))
        reads.extend(_getattr_literal_reads(tree, ImportAliases.from_tree(tree), modules, _rel(py, root), py))

    each_py_file(root, exclude_dirs, visit)

    # Base classes resolve across the whole scanned tree, not just within one module.
    known = _known_members(decorated, all_members, all_bases, dynamic)
    return [finding for read in reads for finding in [_getattr_literal_finding(read, known, dynamic_attrs)] if finding is not None]
