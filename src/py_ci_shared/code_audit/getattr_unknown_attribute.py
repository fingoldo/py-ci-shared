"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from collections.abc import Container, Iterator
from pathlib import Path
from typing import Optional

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of, tree_cached
from .._core.shared_helpers import constant_of, name_bindings, value_behind

from ._base import _rel, Finding, _arg_names, module_level_names, names_put_into_dict, setattr_names, walk_nodes
from ._base import _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse
from ._class_bases import FOREIGN_BASES, ClassFamilies, base_names, modules_of, receiver_classes

__all__ = ["scan_getattr_unknown_attribute"]


@tree_cached
def attribute_names_in(tree: ast.Module) -> set[str]:
    """Every name that one file shows to be an attribute; a name counts as known when ANY file of the tree shows it.

    Deliberately the union across the whole project rather than the attributes of the specific object being
    read. Resolving `getattr(a.b.c, "x")` to a type needs cross-module inference, which is where this kind of
    check normally dies; the union needs none and is still decisive, because a name that is not an attribute
    of ANY class here cannot be an attribute of the one at hand.

    Collected from everywhere a name is used AS an attribute or as a module global, because each of those is
    direct evidence that the name exists on something:
      * annotated class-body fields (`x: int`) - dataclasses, and the common case;
      * plain class-body assignments and method/property names;
      * ANY attribute assignment, `anything.x = ...`, not only `self.x`. A `threading.local()` and a plain
        namespace object gain their attributes exactly this way, and a rule that ignored them would report
        every such read as a miss. A key put into ``x.__dict__`` or ``vars(x)`` counts too;
      * module-level bindings, since `getattr(some_module, "NAME", default)` is a legitimate pattern and the
        name is a global rather than an attribute of any class;
      * any UNGUARDED attribute access, `x.name`. This is the widening that makes the rule usable at all on
        code that works with objects it does not define: a file that reads `node.lineno` directly is
        asserting that the attribute exists, and it would crash on the first call if it did not. Without it
        the rule fires on every read of a stdlib or third-party field - measured at 49 hits on this package
        alone, all of them `ast` node attributes;
      * every ``__init__`` parameter name. The common sklearn-`BaseEstimator`-style constructor binds each
        parameter onto ``self`` via a bulk ``for k, v in defaults.items(): setattr(self, k, v)`` (or an
        equivalent loop) rather than one literal `self.x = x` per field - real, direct evidence the name is
        an attribute, but invisible to a literal-assignment walk since neither `self.<name>` nor a string
        constant naming it appears anywhere in the source. Measured: a single large sklearn-style estimator
        with ~500 constructor parameters bound this way produced ~500 false `getattr_unknown_attribute` hits
        for its own fields before this widening;
      * what a class has from a builtin base, ``args`` of an exception or ``items`` of a dict (added by :class:`TreeClasses`);
      * module-level ``def``/``class``/``from X import Y`` bindings, not just module-level ``Assign``. A
        very common facade-patchability pattern is ``getattr(some_module, "func_name", func_name)`` --
        looking a name up on a live module object (so a test's ``monkeypatch.setattr(module, "func_name",
        ...)`` is honored) with the LOCAL, in-tree function/import as the fallback. The module-level-bindings
        widening above already claims to cover this ("since `getattr(some_module, "NAME", default)` is a
        legitimate pattern"), but the implementation only walked module-level `Assign`/`AnnAssign`, missing
        `def`/`class`/`import` bindings entirely -- confirmed in the wild dogfooding this scanner on
        pyutilz's own source (2026-08-04): ``cache_base.py``'s ``getattr(_facade, "_cpu_model_slug",
        _cpu_model_slug)`` (a module-level function) and ``getattr(_facade, "gpu_capability_summary",
        gpu_capability_summary)`` (a module-level `from ... import` name) both false-positived because
        neither kind of module-level binding was in ``names``.

    The defect the rule exists for survives this widening precisely BECAUSE it is the defect: a name that is
    only ever reached through a defaulted `getattr` is a name nobody was ever confident enough to touch
    directly, and that is the signature of a field that does not exist.

    Deliberately generous. The cost of a false positive here is a reader sent to inspect correct code; the
    cost of a false negative is a panel that silently prints nothing. But generosity is bounded by what is
    written in the tree, and the defect this rule exists for - a name that appears NOWHERE as an attribute -
    survives all four widenings.
    """
    names = set(module_level_names(tree)) | setattr_names(tree) | names_put_into_dict(tree)
    # An attribute assignment target (`anything.x = ...`) is an Attribute node of the tree like any read, so one bucket covers the
    # assignment, annotated-assignment and read cases; classes are the only other node that adds names.
    for node in nodes_of(tree, ast.ClassDef, ast.Attribute):
        if isinstance(node, ast.ClassDef):
            _add_class_body_names(node, names)
        else:
            names.add(node.attr)
    return names


def _add_class_body_names(node: ast.ClassDef, names: set[str]) -> None:
    """Add the fields, methods and ``__init__`` parameter names declared in one class body to ``names``."""
    names |= module_level_names(node)
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "__init__":
            names.update(name for name in _arg_names(item) if name != "self")


def _is_self(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "self"


def _binds_computed_names(call: ast.Call, tree: ast.Module) -> bool:
    """Whether *call* binds attributes of ``self`` that cannot be read here: ``setattr(self, name, v)``, ``self.__dict__.update(...)`` or
    ``vars(self).update(...)``."""
    func = call.func
    if isinstance(func, ast.Name) and func.id == "setattr" and len(call.args) >= 2:
        return _is_self(call.args[0]) and constant_of(call.args[1], tree) is None
    if not (isinstance(func, ast.Attribute) and func.attr == "update"):
        return False
    owner = value_behind(func.value, tree)
    if isinstance(owner, ast.Call):
        return isinstance(owner.func, ast.Name) and owner.func.id == "vars" and len(owner.args) == 1 and _is_self(owner.args[0])
    return isinstance(owner, ast.Attribute) and owner.attr == "__dict__" and _is_self(owner.value)


@tree_cached
def _dynamic_attribute_classes(tree: ast.Module) -> set[str]:
    """Classes in one module that bind attributes onto ``self`` DYNAMICALLY -- a
    ``setattr(self, k, v)`` with a non-literal name, or ``self.__dict__.update(...)``.

    A name bound this way appears nowhere in the source as an attribute, so no walk can see it and
    every ``getattr(self, "x", d)`` on such a class reads as a miss. Measured on a downstream repo
    (2026-09-03): a config object whose fields are injected by a bulk ``setattr`` loop produced a
    long tail of false ``getattr_unknown_attribute`` hits for its own, live fields.
    """
    classes = nodes_of(tree, ast.ClassDef)
    computed = {cls.name for cls in classes if any(isinstance(node, ast.Call) and _binds_computed_names(node, tree) for node in walk_nodes(cls))}
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    answering = {cls.name for cls in classes if any(isinstance(node, functions) and node.name in ("__getattr__", "__getattribute__") for node in cls.body)}
    return computed | answering


class TreeClasses:
    """The classes of a tree and the names of their attributes, collected file by file with :meth:`add`; the questions make sense once every file is in."""

    def __init__(self, modules: "Container[str]") -> None:
        self._modules = modules
        self._names: set[str] = set()
        self._bases: dict[str, set[str]] = {}
        self._dynamic: set[str] = set()  # the classes that bind attributes by computed names

    def add(self, tree: ast.Module) -> None:
        self._names |= attribute_names_in(tree)
        aliases = ImportAliases.from_tree(tree)
        for node in nodes_of(tree, ast.ClassDef):
            self._bases.setdefault(node.name, set()).update(base_names(node, aliases, self._modules))
        self._dynamic |= _dynamic_attribute_classes(tree)

    def attribute_names(self) -> set[str]:
        """Every name that is an attribute of something in the tree."""
        return self._names.union(*(FOREIGN_BASES.get(base, ()) for bases in self._bases.values() for base in bases))

    def fully_known(self) -> set[str]:
        """The classes of the tree whose objects have no attribute from anywhere else, see ``_class_bases``."""
        families = ClassFamilies(self._bases)
        return {name for name in self._bases if families.is_known(name, self._dynamic)}

    def own(self) -> set[str]:
        """The classes of the tree whose objects have every attribute that the tree gives them in plain sight, those with a base from another package included."""
        families = ClassFamilies(self._bases)
        return {name for name in self._bases if families.is_own(name, self._dynamic)}


def getattr_receiver_classes(tree: ast.Module, receivers: "list[ast.expr]", modules: "Container[str]") -> "dict[int, set[str]]":
    """``{id(receiver) -> classes}`` for every one of *receivers* that this module can PROVE to be an instance
    of a class, provided the scanned tree defines one of these classes completely, which the caller knows once it has seen the tree.

    Deliberately conservative -- exactly three bindings are recognised, each of them written in the
    file being scanned:

    * ``self`` inside a class defined here (and not one that binds its attributes dynamically);
    * a parameter or variable ANNOTATED with an in-tree class name (``sheet: Sheet``);
    * a local assigned straight from an in-tree class's constructor (``sheet = Sheet(...)``), or the constructor call itself.

    Everything else is left alone. That is the whole repair of 2026-09-03: without it the rule's
    premise ("an attribute of no class in this tree") is applied to receivers this tree does not
    own -- an ``ast`` node, a pandas dtype, a CUDA error object, a foreign model tagged by a
    sibling library -- for which the premise says nothing at all. 13 of 13 sampled findings across
    two fresh repos were exactly that, with no true positive observed.

    An object is not the tree's own either when its class is a ``Protocol`` (any class with those
    methods will do) or has a base from another package: ten readings of what an LLM provider can
    report, ``getattr(provider, "last_upstream_model", None)`` with ``provider: LLMProvider | None``
    and ``class LLMProvider(Protocol)``, were reported as attributes nobody has.
    """
    found = {node: set(classes) for node, classes in receiver_classes(tree, receivers, ImportAliases.from_tree(tree), modules).items()}
    selves = {id(node) for node in receivers if _is_self(node)}
    for cls in nodes_of(tree, ast.ClassDef) if selves else ():
        for node in walk_nodes(cls):
            if id(node) in selves:
                found.setdefault(id(node), set()).add(cls.name)
    return found


def _module_receiver_names(tree: ast.Module) -> set[str]:
    """Names bound to a module object of THIS tree: the ``_facade = sys.modules[__name__]`` /
    ``import <own package> as _facade`` self-reference idiom. Reading an unknown name off one is
    the same provable miss as reading it off an in-tree class, since the module's globals are all
    written here."""
    aliases = ImportAliases.from_tree(tree)
    return {name for name, value in name_bindings(tree) if isinstance(value, ast.Subscript) and aliases.is_called(value.value, "modules")}


def _named_getattrs(tree: ast.AST) -> list[tuple[ast.Call, str]]:
    """Every ``getattr(obj, "<literal>", default)`` of a module whose literal is no dunder, with the literal."""
    found: list[tuple[ast.Call, str]] = []
    for node in nodes_of(tree, ast.Call):
        if not (isinstance(node.func, ast.Name) and node.func.id == "getattr"):
            continue
        # Three arguments exactly: a two-argument getattr raises on a miss and is not silent.
        if len(node.args) != 3 or node.keywords:
            continue
        attribute = constant_of(node.args[1], tree)
        if attribute is None or not isinstance(attribute.value, str):
            continue  # a computed name is a different pattern and this rule cannot judge it
        if not attribute.value.startswith("__"):
            found.append((node, attribute.value))
    return found


def _judged_getattrs(tree: ast.Module, modules: "Container[str]") -> "Iterator[tuple[ast.Call, str, Optional[set[str]]]]":
    """The calls of :func:`_named_getattrs` whose receiver may be the tree's own, with the classes it can be of; None for a module object, which is."""
    calls = _named_getattrs(tree)
    if not calls:
        return
    classes = getattr_receiver_classes(tree, [node.args[0] for node, _name in calls], modules)
    module_receivers = _module_receiver_names(tree)
    for node, name in calls:
        receiver = node.args[0]
        if isinstance(receiver, ast.Name) and receiver.id in module_receivers:
            yield node, name, None
        elif id(receiver) in classes:
            yield node, name, classes[id(receiver)]


def scan_getattr_unknown_attribute(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
    extra_known: frozenset[str] = frozenset(),
    require_known_receiver: bool = True,
) -> list[Finding]:
    """Find ``getattr(obj, "name", default)`` where ``name`` is an attribute of no class in this tree.

    Such a call can only ever return the default. It does not raise, it does not warn, and with the common
    ``getattr(obj, "rows", None) or []`` spelling it produces an empty result that reads as "there was
    nothing" rather than "nobody asked". A renamed field, a printer written against an older shape, or a
    plain typo all land here and stay silent for as long as nobody checks the value against another source.

    **This is not hypothetical.** The rule exists because a project's flagship demonstration printed two of
    its headline panels as empty for want of `out.plan.steps` and `out.flows.lines` - neither of which had
    ever existed on those dataclasses, whose real fields were `ask`/`obtain`/`refused`/`notes` and
    `hypotheses`/`mechanisms`/`findings`/`flows`. The work behind both panels was computed and paid for on
    every run. Strategy was then argued from the blank output for several days.

    Only the THREE-argument form is reported. Two-argument `getattr(obj, "name")` raises `AttributeError`
    on a miss, which is loud and needs no scanner; it is the default that converts the mistake into silence.

    The RECEIVER must be an object this tree defines (``require_known_receiver``, on by default):
    ``self`` in an in-tree class, a name annotated with an in-tree class, a variable assigned from
    an in-tree constructor, or a self-referencing module object. A ``Protocol`` and a class with a
    base from another package do not count. The premise "this name is an
    attribute of no class in this tree" is only decisive about a receiver the tree owns; applied
    to an ``ast`` node, a pandas dtype or a foreign model object it says nothing, and a
    2026-09-03 scan of two fresh repos measured 13 of 13 sampled findings as exactly that, with no
    true positive observed. Pass ``require_known_receiver=False`` for the pre-2026-09-03,
    tree-wide-name-union-only behaviour -- it is a broader net at a measured cost of near-total
    noise on code that touches stdlib or third-party objects, which is all real code.

    ``extra_known`` is for names a project reads on objects it does not define - a third-party class, or a
    duck-typed protocol. Passing one is a statement that the attribute exists somewhere out of tree, so it
    belongs in the caller's parameters rather than in this rule.

    Severity: P1 - silently wrong output, and by construction invisible to any test that asserts on the
    same expression.
    """
    modules = modules_of(root, exclude_dirs)
    tree_classes = TreeClasses(modules)
    reads: "list[tuple[str, Optional[set[str]], str, int, str]]" = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        tree_classes.add(tree)
        rel = _rel(py, root)
        judged = _judged_getattrs(tree, modules) if require_known_receiver else ((node, name, None) for node, name in _named_getattrs(tree))
        reads.extend((name, classes, rel, node.lineno, _line_text(_read_src_lines(py), node.lineno)) for node, name, classes in judged)

    each_py_file(root, exclude_dirs, visit)

    known = tree_classes.attribute_names() | extra_known
    ours = tree_classes.fully_known() if require_known_receiver else set()
    return [
        Finding(
            check="getattr_unknown_attribute",
            severity="P1",
            file=rel,
            line=line,
            snippet=snippet,
            detail=(
                f"getattr(..., {name!r}, default) always returns the default: {name!r} is an "
                f"attribute of no class defined in this tree. Read the real field, or pass the name "
                f"in `extra_known` if it belongs to a class defined outside it."
            ),
        )
        for name, classes, rel, line, snippet in reads
        if name not in known and (classes is None or not classes.isdisjoint(ours))
    ]
