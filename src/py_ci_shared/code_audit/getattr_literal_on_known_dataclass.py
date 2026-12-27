"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs.

Shared-gate counterpart: py_ci_shared.config_getattr_default_parity compares a getattr default with a
pydantic schema default. This scanner reports a getattr literal naming a field a dataclass does not have.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of
from .._core.shared_helpers import ASSIGNMENTS, assigned_names, constant_of
from .._core.unparse import unparse_stable
from .getattr_unknown_attribute import _dynamic_attribute_classes
from ._base import walk_tree, Finding, module_level_names, setattr_names, walk_nodes
from ._base import _DEFAULT_EXCLUDE_DIRS, _iter_py_files, _line_text, _read_src_lines, _safe_parse
from ._class_bases import FOREIGN_BASES, ClassFamilies, base_names, own_annotated, own_class_called, rebound_parameters, tree_modules

__all__ = ["scan_getattr_literal_on_known_dataclass"]


def _class_shapes(tree: ast.Module, modules: "frozenset[str]") -> tuple[dict[str, set[str]], dict[str, set[str]], set[str]]:
    """``(own members, base class names, @dataclass-decorated class names)`` for every class here.

    "Own members" is deliberately wider than the annotated fields: a method or a property is a real
    attribute of the instance, and reporting ``getattr(c, "helper", None)`` on one is a false
    positive on correct code.
    """
    members: dict[str, set[str]] = {}
    bases: dict[str, set[str]] = {}
    decorated: set[str] = set()
    aliases = ImportAliases.from_tree(tree)
    for node in walk_tree(tree):
        if not isinstance(node, ast.ClassDef):
            continue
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


def _names_mentioned(tree: ast.Module, aliases: ImportAliases) -> set[str]:
    """Every class the module can mean: the names and attributes it uses, what its imports bring, and the words of its quoted annotations."""
    quoted = [node.annotation for node in nodes_of(tree, ast.arg, ast.AnnAssign) if isinstance(node.annotation, ast.Constant)]
    names = {word for text in quoted if isinstance(text.value, str) for word in re.findall(r"\w+", text.value)}
    names.update(target.rpartition(".")[2] for target in aliases.mapping.values())
    names.update(node.attr for node in nodes_of(tree, ast.Attribute))
    return names.union(node.id for node in nodes_of(tree, ast.Name))


def _assigned_dataclass_types(func: ast.AST, known: dict[str, set[str]], aliases: ImportAliases, modules: "frozenset[str]") -> dict[str, str]:
    """``{local name -> dataclass name}`` for names assigned from a known dataclass constructor or annotated with one."""
    types: dict[str, str] = {}
    for node in walk_nodes(func):
        if not isinstance(node, ASSIGNMENTS):
            continue
        typed = [(name, own_class_called(value, aliases, modules)) for name, value in assigned_names(node) if isinstance(value, ast.Call)]
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            typed.insert(0, (node.target.id, own_annotated(node.annotation, aliases, modules)))
        types.update({name: cls_name for name, cls_name in typed if cls_name in known})
    return types


def _local_dataclass_types(func: ast.AST, known: dict[str, set[str]], aliases: ImportAliases, modules: "frozenset[str]") -> dict[str, str]:
    """``{local variable name -> dataclass class name}`` inferred within ONE function body.

    Two sources, both intentionally conservative (a missed binding only costs a missed finding, never a
    false one): a parameter annotated with a known dataclass's name, and a plain assignment ``x = ClassName(...)``
    calling a known dataclass's constructor directly. Anything else - a function return, an attribute chain,
    a rebind through a different constructor - is left untracked rather than guessed at.
    """
    if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return {}
    types: dict[str, str] = {}
    all_args = (*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs)
    for arg in all_args:
        cls_name = own_annotated(arg.annotation, aliases, modules)
        if cls_name in known:
            types[arg.arg] = cls_name
    for name in rebound_parameters(func, types, aliases):
        del types[name]
    types.update(_assigned_dataclass_types(func, known, aliases, modules))
    return types


def _attribute_store_names(tree: ast.Module) -> set[str]:
    """Names assigned as attributes somewhere in one module (``anything.name = ...``, ``setattr(anything, "name", ...)``)."""
    return setattr_names(tree) | {node.attr for node in nodes_of(tree, ast.Attribute) if isinstance(node.ctx, ast.Store)}


def _receiver_types(tree: ast.Module, known: dict[str, set[str]], aliases: ImportAliases, modules: "frozenset[str]") -> dict[int, str]:
    """``{id(node) -> dataclass name}`` for each expression of a module that is an instance of a known dataclass: a constructor call, and a typed
    local of a function where it is read."""
    built = ((call, own_class_called(call, aliases, modules)) for call in nodes_of(tree, ast.Call))
    types = {id(call): name for call, name in built if name is not None and name in known}
    for func in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        local_types = _local_dataclass_types(func, known, aliases, modules)
        if local_types:
            types.update({id(node): local_types[node.id] for node in walk_nodes(func) if isinstance(node, ast.Name) and node.id in local_types})
    return types


def _getattr_literal_findings(
    tree: ast.Module,
    types: dict[int, str],
    known: dict[str, set[str]],
    dynamic_attrs: set[str],
    rel: str,
    src_lines: list[str],
) -> list[Finding]:
    """P1 findings for three-argument ``getattr`` on an instance of a known dataclass whose literal name the dataclass lacks."""
    findings: list[Finding] = []
    for node in nodes_of(tree, ast.Call):
        if not (isinstance(node.func, ast.Name) and node.func.id == "getattr"):
            continue
        if len(node.args) != 3 or node.keywords:
            continue
        cls_name, name_arg = types.get(id(node.args[0])), constant_of(node.args[1], tree)
        if cls_name is None or name_arg is None or not isinstance(name_arg.value, str):
            continue
        receiver = unparse_stable(node.args[0])
        literal = name_arg.value
        if literal.startswith("__") or literal in known[cls_name] or literal in dynamic_attrs:
            continue
        findings.append(
            Finding(
                check="getattr_literal_on_known_dataclass",
                severity="P1",
                file=rel,
                line=node.lineno,
                snippet=_line_text(src_lines, node.lineno),
                detail=(
                    f"getattr({receiver}, {literal!r}, default): {receiver} is a {cls_name!r} "
                    f"instance and {cls_name!r} has no attribute named {literal!r} ({sorted(known[cls_name])!r} "
                    "are its known attributes, inherited ones included) - this call can only ever return the default."
                ),
            )
        )
    return findings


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
    known: dict[str, set[str]] = {}
    all_members: dict[str, set[str]] = {}
    all_bases: dict[str, set[str]] = {}
    decorated: set[str] = set()
    dynamic_attrs: set[str] = set()
    dynamic: set[str] = set()
    modules = tree_modules(root, exclude_dirs)
    for py in _iter_py_files(root, exclude_dirs):
        tree = _safe_parse(py)
        if tree is None:
            continue
        module_members, module_bases, module_decorated = _class_shapes(tree, modules)
        for cls, own in module_members.items():
            all_members.setdefault(cls, set()).update(own)
        for cls, parents in module_bases.items():
            all_bases.setdefault(cls, set()).update(parents)
        decorated |= module_decorated
        dynamic_attrs |= _attribute_store_names(tree)
        dynamic |= _dynamic_attribute_classes(tree)

    # Base classes resolve across the whole scanned tree, not just within one module.
    known = _known_members(decorated, all_members, all_bases, dynamic)

    findings: list[Finding] = []
    if not known:
        return findings
    for py in _iter_py_files(root, exclude_dirs):  # a second pass over the files: keeping the trees of the first one holds the whole corpus in memory
        tree = _safe_parse(py)
        if tree is None:
            continue
        src_lines = _read_src_lines(py)
        rel = py.relative_to(root).as_posix()
        aliases = ImportAliases.from_tree(tree)
        # A local gets a known dataclass's type only from an annotation or a constructor call naming it: a module that never names
        # a known dataclass has no typed local in any function, so its functions are not walked at all.
        if known.keys().isdisjoint(_names_mentioned(tree, aliases)):
            continue
        findings.extend(_getattr_literal_findings(tree, _receiver_types(tree, known, aliases, modules), known, dynamic_attrs, rel, src_lines))
    return findings
