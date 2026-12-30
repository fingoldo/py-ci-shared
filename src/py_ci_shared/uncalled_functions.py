"""Shared check: a function that production code never calls.

The sibling of ``guard_population.py``. That module catches a guard SCRIPT whose file selection
matches nothing; this one catches a guard FUNCTION that nothing invokes. Both are the same failure:
the control exists, the suite is green, and the rule has not been enforced since it was written.

Generalises three 2026-09-03/04 findings in the Upwork proposal generator, all found by hand:

* ``prompt_safety.redact_injection_attempts`` -- defined, listed in ``__all__``, doctested, and
  called from nowhere. A prompt-injection redactor that never redacted anything.
* ``pipeline.humanize._ascii_cleanup`` -- defined, re-exported through ``pipeline/__init__.py``,
  covered by a parametrised test, called from nowhere. Every cover letter shipped with the bullet,
  ellipsis and arrow characters it exists to remove, while the letter scorer separately deducted
  points for those same characters.
* The prompt rule "NEVER WITHDRAW THE APPLICATION" -- not a function, so out of scope here, but the
  same shape: a control with no enforcement. Four of nineteen real letters withdrew the application.

WHY THE EXISTING GATE DOES NOT SEE THIS
---------------------------------------
Vulture is the obvious answer and it cannot help at the setting these repos run. Measured:

    $ python -m vulture probe.py --min-confidence 0
    probe.py:1: unused import 'os'          (90% confidence)
    probe.py:4: unused function 'f'         (60% confidence)

An unused import scores 90 and an unused function scores 60, so a hook running
``--min-confidence 80`` -- which is what the realtime_applications gate runs, tuned to catch exactly
the seven stale ``timezone`` imports it was triaged against -- reports imports and is blind to
functions by construction. Lowering the threshold to 60 is not the fix: it also surfaces every
legitimate extension point, framework callback and backward-compat re-export, which is why the
threshold is where it is.

WHY AST AND NOT GREP
--------------------
The interesting part of this check is what does NOT count as a call, and with ``ast`` that falls out
for free rather than needing an exception list:

* ``__all__ = ["f"]`` is a list of STRING constants. A string is not a ``Name`` load, so exporting a
  function does not make it used -- which is the single most common way dead code hides.
* A docstring, including its own doctests, is a string constant too.
* A comment is not in the tree at all.

A grep-based version would have to special-case all three, and would still count ``# TODO: call f()``
as a call.
"""

from __future__ import annotations

import ast
import logging
import weakref
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from ._core.corpus import one_path
from ._core.outcome import refreshed_skip
from ._core import Baseline, ScanResult, UnparsedFilesError, child_nodes, nodes_of, refresh_requested, relative_posix
from ._core import walk as shared_walk
from ._core.scopes import body_nodes, iter_scopes, scope_bodies
from ._core.node_index import docstring_ids, tree_memo
from ._core.shared_helpers import assigned_names, exported_by, module_statements
from ._core.source import parse_expression, resolve_cached
from ._core.shared_helpers import is_private_name
from ._core.refresh import refresh_option_registrar
from ._core.perfile import FileCheck, checked_per_file, collected_over, listed_check, run_check
from ._core import ParsedFile

logger = logging.getLogger(__name__)

__all__ = [
    "CATEGORIES",
    "Exemption",
    "REFRESH_FLAG",
    "assert_no_new_uncalled_function",
    "find_uncalled_functions",
    "reexported_public_api",
    "register_refresh_option",
]

REFRESH_FLAG = "--refresh-uncalled-functions-baseline"

#: Named exemption categories. Each names one reason a function can be uncalled by production code legitimately; a
#: consumer chooses from this set rather than inventing free text. An exemption outside this set fails the gate.
CATEGORIES: dict[str, str] = {
    "PUBLIC_API": "the library's public surface: exported through __all__ or a package re-export, for callers outside the repo",
    "FRAMEWORK_HOOK": "invoked by name by a framework or the interpreter (callbacks, lazy-module protocol, entry points)",
    "PLUGIN_HOOK": "an extension point a downstream package calls by name",
    "SUPERSEDED": "replaced by a live twin and kept as the reference; a parity test must pin the twin",
    "RETAINED_KERNEL": "a deliberately kept alternative implementation (A/B, fallback) that no switch currently reaches",
    "PLANNED": "a documented feature whose caller is not written yet; the owner must decide whether to wire it or drop it, and the reason names the feature",
    "ALTERNATE": "an alternative implementation a flag or config selects on request; the default path does not use it, and a parity test pins it to the default within a stated tolerance",
    "OPT_IN_SLOW": "a valid path enabled by an explicit call or flag, slower than the default, so not on the default path",
    "OFFLINE_HELPER": "a benchmark, generator or diagnostic helper run by hand, never by the shipped pipeline",
    "TEST_UTILITY": "a test-isolation helper (cache reset, fixture hook) that only tests call",
}


@dataclass(frozen=True)
class Exemption:
    """Why one bare function name is exempt: a category from :data:`CATEGORIES` and a non-empty reason."""

    category: str
    reason: str


_FuncDef = Union[ast.FunctionDef, ast.AsyncFunctionDef]

#: The functions of a module that the interpreter calls (PEP 562).
_MODULE_HOOKS = frozenset({"__getattr__", "__dir__"})


@dataclass
class _Loads:
    """What one module loads: plain names, names read off an object (``mod.f``, ``getattr(mod, "f")``), and its ``{local: original}`` import aliases."""

    names: set[str] = field(default_factory=set)
    attributes: set[str] = field(default_factory=set)
    aliases: dict[str, str] = field(default_factory=dict)


register_refresh_option = refresh_option_registrar(REFRESH_FLAG)


def _definitions(tree: ast.Module, path: Path, root: Path, constants: bool = False) -> dict[str, str]:
    """The functions defined at module level in *tree*, mapped to ``relative/path.py::name``; with *constants* also the names assigned there and the classes.

    MODULE LEVEL ONLY (a platform switch or an optional import still defines a module function). A method is reached
    through an instance and its name is often shared across unrelated classes, so resolving "is this method called"
    needs type information this check does not have; reporting one would be a guess. Nested functions are excluded for
    the same reason plus a stronger one: they are called by their enclosing function or they are unreachable, and the
    enclosing function is itself in scope here.
    """
    out: dict[str, str] = {}
    rel = relative_posix(path, root)
    for node in module_statements(tree.body):
        names: list[str] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names = [node.name] if node.name not in _MODULE_HOOKS else []
        elif constants:  # a dunder is read by the interpreter or by a tool
            names = [n for n in ([node.name] if isinstance(node, ast.ClassDef) else dict(assigned_names(node))) if not n.startswith("__")]
        out.update({name: f"{rel}::{name}" for name in names})
    return out


# function def -> the nodes of its own scope from the shared index (header included, see _local_bindings); filled by _references
_OWN_NODES: "weakref.WeakKeyDictionary[ast.AST, list[ast.AST]]" = weakref.WeakKeyDictionary()


_HEADER_IDS: "weakref.WeakKeyDictionary[ast.AST, set[int]]" = weakref.WeakKeyDictionary()


def _header_ids(fn: _FuncDef) -> set[int]:
    """Ids of the nodes in a def's header (decorators, parameters with their defaults and annotations, return annotation).

    The index lists a def's header with its body; a local name is bound by the body only, so the header is left out.
    Computed once per def: the binding pass and the body visit both ask."""
    cached = _HEADER_IDS.get(fn)
    if cached is None:
        parts: list[ast.AST] = [*fn.decorator_list, fn.args, *([fn.returns] if fn.returns is not None else [])]
        cached = _HEADER_IDS[fn] = {id(sub) for part in parts for sub in shared_walk(part)}
    return cached


def _body_nodes_by_walk(fn: "Union[_FuncDef, ast.Lambda]") -> list[ast.AST]:
    """The body's nodes outside nested scopes, by walking (a lambda, or a def the index does not hold)."""
    return body_nodes(fn)


_BINDING_TYPES = (ast.Global, ast.Nonlocal, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom, ast.ExceptHandler)
#: Node types that can never bind a name here. `ast.Name` is not in it: a Store/Del name binds, a Load name does not, and that is read off the node.
_NOT_BINDING = frozenset(
    t
    for t in vars(ast).values()
    if isinstance(t, type) and issubclass(t, ast.AST) and not issubclass(t, _BINDING_TYPES) and t is not ast.Name and t is not ast.AST
)


def _local_bindings(fn: "Union[_FuncDef, ast.Lambda]") -> set[str]:
    """Names *fn* binds in its own scope (parameters, assignments, loop/with/except targets, local imports and
    defs), minus those it declares ``global``/``nonlocal``."""
    args = fn.args
    bound = {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, *(a for a in (args.vararg, args.kwarg) if a)]}
    declared_outer: set[str] = set()
    imported: set[str] = set()
    if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn in _OWN_NODES:
        header = _header_ids(fn)
        nodes = [node for node in _OWN_NODES[fn] if node.__class__ not in _NOT_BINDING and not (node.__class__ is ast.Name and node.ctx.__class__ is ast.Load)]
        nodes = [node for node in nodes if id(node) not in header]
    else:
        nodes = _body_nodes_by_walk(fn)
    for node in nodes:
        if type(node) in _NOT_BINDING:  # the common case (Load names, calls, constants, attributes...): one set lookup instead of five isinstance
            continue
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            declared_outer.update(node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)  # its body is its own scope
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            # Not a shadow: a local import binds the name to the imported object itself, so ``from ids import
            # make_id`` inside a function followed by ``make_id()`` IS a call of make_id. Counting it as a local
            # binding reported every lazily imported function as dead (49 in glossum on 2026-09-24).
            imported.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
    # A name the function imports is the imported object on the path that imported it, even when a fallback also assigns
    # it (``try: from x import f`` / ``except ImportError: f = None``); treating it as a shadow reported f as dead.
    return bound - declared_outer - imported


def _references(tree: ast.Module) -> _Loads:
    """Every module-level name this module LOADS, by any mechanism that could reach a function.

    Deliberately generous about what counts as a reference, because a false "this is dead" is far
    more expensive than a missed one: it invites someone to delete working code. A bare mention as a
    value -- ``handlers = [f]``, ``partial(f, x)``, ``@f``, ``getattr(mod, "f")`` -- all count.

    Two loads do NOT count, since neither reaches the module function: a load inside a function of a name that
    function (or an enclosing one) binds locally, and a function's load of its OWN name (self-recursion: a
    function that only calls itself is still never called).

    ``getattr``/``hasattr`` with a literal name is included: dynamic dispatch is a real call site even though no
    ``Name`` node names it.

    ALIASED IMPORTS resolve to the original name. ``from secrets_scrub import redact_secrets as
    _redact_secrets`` followed by ``_redact_secrets(...)`` is a call to ``redact_secrets``, and the
    first version of this module reported that function as dead because the two names never met.
    An import is not itself a use -- importing something and never calling it is exactly the state
    this check hunts -- so the alias only counts when the LOCAL name is loaded somewhere, which :class:`_Uses` resolves across files.
    """
    seen = _Loads()
    for scope in iter_scopes(tree):  # the shared per-tree index: each def's own nodes, read by _local_bindings
        if isinstance(scope.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _OWN_NODES[scope.node] = scope.nodes
    bodies = tree_memo(tree, "uncalled_functions.bodies", lambda: scope_bodies(tree))
    _visit_context(bodies[id(tree)], bodies, frozenset(), frozenset(), seen)
    return seen


def _visit_def_parts(node: _FuncDef, shadowed: "frozenset[str]", own: "frozenset[str]", seen: _Loads) -> None:
    """Decorators, defaults and annotations of a def: they run in the ENCLOSING scope, so they are read with its bindings."""
    parts: list[ast.AST] = [*node.decorator_list, *node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]
    parts += [param.annotation for param in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs] if param.annotation is not None]
    for part in parts:
        if part.__class__ is not ast.Constant:
            _visit_references(part, shadowed, own, seen)


_ASK_BY_NAME = frozenset(("getattr", "hasattr", "setattr"))  # they take the name of an attribute as a text
_REFERENCE_KINDS = (ast.Import, ast.ImportFrom, ast.Call)
_READ_KINDS = frozenset((*_REFERENCE_KINDS, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
_VISITED_KINDS = _READ_KINDS | {ast.Name, ast.Attribute}


def _visit_context(nodes: "list[ast.AST]", bodies: "dict[int, list[ast.AST]]", shadowed: "frozenset[str]", own: "frozenset[str]", seen: _Loads) -> None:
    """Visit the nodes of one scope (:func:`scope_bodies`) with its shadowing and own-name context. A def's body is that def's own
    scope with its header and return annotation left out (the original recursion never read them); a lambda keeps the old path."""
    seen.names.update(node.id for node in nodes if node.__class__ is ast.Name and node.ctx.__class__ is ast.Load and node.id not in shadowed and node.id not in own)  # type: ignore[attr-defined]
    seen.attributes.update([node.attr for node in nodes if node.__class__ is ast.Attribute])  # type: ignore[attr-defined]
    for node in nodes:
        if node.__class__ not in _READ_KINDS:
            continue
        if node.__class__ is ast.Call:
            if node.func.__class__ is ast.Name and node.func.id in _ASK_BY_NAME:  # type: ignore[attr-defined]
                _record_reference(node, shadowed, own, seen)
        elif isinstance(node, _REFERENCE_KINDS):
            _record_reference(node, shadowed, own, seen)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _visit_def_parts(node, shadowed, own, seen)
            header = _header_ids(node)
            body = [child for child in bodies[id(node)] if child.__class__ in _VISITED_KINDS and id(child) not in header]
            _visit_context(body, bodies, frozenset(shadowed | _local_bindings(node)), frozenset(own | {node.name}), seen)
        elif isinstance(node, ast.Lambda):
            _visit_function_scope(node, shadowed, own, seen)


def _record_reference(node: ast.AST, shadowed: "frozenset[str]", own: "frozenset[str]", seen: _Loads) -> None:
    """Record what one node loads or aliases (its children are visited by the caller)."""
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
        if node.id not in shadowed and node.id not in own:
            seen.names.add(node.id)
    elif isinstance(node, ast.Attribute):
        seen.attributes.add(node.attr)
    elif isinstance(node, (ast.Import, ast.ImportFrom)):
        seen.aliases.update({alias.asname: alias.name.rsplit(".", 1)[-1] for alias in node.names if alias.asname})
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _ASK_BY_NAME:
        seen.attributes.update(arg.value for arg in node.args[1:2] if isinstance(arg, ast.Constant) and isinstance(arg.value, str))


def _visit_function_scope(node: "Union[_FuncDef, ast.Lambda]", shadowed: "frozenset[str]", own: "frozenset[str]", seen: _Loads) -> None:
    """Decorators, defaults and annotations in the ENCLOSING scope; the body with the function's own bindings shadowed."""
    outer_parts: list[ast.AST] = [*getattr(node, "decorator_list", []), *node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]
    outer_parts += [param.annotation for param in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs] if param.annotation is not None]
    for part in outer_parts:
        _visit_references(part, shadowed, own, seen)
    inner_shadow = frozenset(shadowed | _local_bindings(node))
    inner_own = frozenset(own | ({node.name} if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else set()))
    body: list[ast.AST] = list(node.body) if isinstance(node.body, list) else [node.body]
    for statement in body:
        _visit_references(statement, inner_shadow, inner_own, seen)


def _visit_references(node: ast.AST, shadowed: "frozenset[str]", own: "frozenset[str]", seen: _Loads) -> None:
    _record_reference(node, shadowed, own, seen)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        _visit_function_scope(node, shadowed, own, seen)
        return
    for child in child_nodes(node):
        _visit_references(child, shadowed, own, seen)


def reexported_public_api(files: Iterable[Path], root: Path) -> dict[str, Exemption]:
    """Map each name a package ``__init__`` re-exports (``from x import f`` or listed in ``__all__``) to a PUBLIC_API exemption.

    The keys are bare names, as :func:`assert_no_new_uncalled_function` matches ``exempt``. Only ``__init__.py`` files count:
    they are the package facade a downstream user imports from.
    """
    out: dict[str, Exemption] = {}
    facades = [path for path in map(Path, files) if path.name == "__init__.py"]

    def of_file(parsed: ParsedFile) -> Iterator[tuple[str, str]]:
        return _facade_exports(parsed.tree, parsed.rel.removesuffix("/__init__.py").replace("/", "."))

    for name, source in collected_over(facades, of_file, min_files=0, root=root)[0]:
        out.setdefault(name, Exemption("PUBLIC_API", source))
    return out


def _facade_exports(tree: ast.Module, module: str) -> Iterator[tuple[str, str]]:
    """Yield ``(name, reason)`` for each name a facade imports or lists in ``__all__``."""
    for node in shared_walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    yield alias.asname or alias.name, f"re-exported by {module}"
        else:
            for elt in _string_items(exported_by(node)):
                yield elt, f"listed in __all__ of {module}"


def _string_items(value: Optional[ast.expr]) -> Iterator[str]:
    if isinstance(value, (ast.List, ast.Tuple)):
        for elt in value.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                yield elt.value


class _Uses:
    """Which files use a name, and how far each use reaches.

    A plain load reaches the names of its own module. It reaches those of another module when the file imports the name (``from m import f``) or holds
    a star import. A name read off an object (``m.f``, ``getattr(m, "f")``) may belong to any module.

    An alias counts when its local name is loaded ANYWHERE, not only in the importing file: a re-export module
    (``from ._impl import _helper as helper``) is loaded through by its consumers, which may alias it once more
    (``from pkg.shared import helper as _helper``). Such chains are followed to a fixpoint.
    """

    def __init__(self, files: "Iterable[_FileFacts]") -> None:
        self._by_file: dict[Path, set[str]] = {}
        self._from_elsewhere: set[str] = set()
        aliases: set[tuple[str, str]] = set()
        for facts in files:
            self._by_file[facts.path] = facts.names
            aliases |= facts.aliases
            self._from_elsewhere |= facts.elsewhere
        self._follow(aliases)

    def _follow(self, aliases: "set[tuple[str, str]]") -> None:
        live = self._from_elsewhere.union(*self._by_file.values())
        grew = True
        while grew:
            reached = {original for local, original in aliases if local in live} - self._from_elsewhere
            self._from_elsewhere |= reached
            live |= reached
            grew = bool(reached)

    def reach(self, name: str, path: Path) -> bool:
        """Whether something uses the *name* that the file at *path* defines."""
        return name in self._from_elsewhere or name in self._by_file[path]


def _quoted_names(tree: ast.Module) -> "tuple[frozenset[str], tuple[tuple[int, str], ...]]":
    """Where *tree* may use a name that :func:`_references` does not look at: the names in the annotation of a result or of ``*args``, and the strings
    (line, text) that may be an expression (a quoted annotation, ``cast("T", x)``, a table of names). A docstring and an entry of ``__all__`` use nothing."""
    parts: list[ast.AST] = []
    for fn in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        annotations = (fn.returns, *(p.annotation for p in (fn.args.vararg, fn.args.kwarg) if p is not None))
        parts += [annotation for annotation in annotations if annotation is not None]
    exported = filter(None, map(exported_by, nodes_of(tree, ast.Assign, ast.AnnAssign, ast.AugAssign)))
    no_use = docstring_ids(tree) | {id(node) for value in exported for node in shared_walk(value)}
    strings = tuple((text.lineno, text.value) for text in nodes_of(tree, ast.Constant) if isinstance(text.value, str) and id(text) not in no_use)
    return _names_of_parts(parts), strings


def _names_of_parts(parts: "list[ast.AST]") -> "frozenset[str]":
    nodes = [node for part in parts for node in shared_walk(part)]
    return frozenset(node.id if isinstance(node, ast.Name) else node.attr for node in nodes if isinstance(node, (ast.Name, ast.Attribute)))


def _used_in_text(annotated: "frozenset[str]", strings: "tuple[tuple[int, str], ...]", wanted: "frozenset[str]") -> "frozenset[str]":
    """The *wanted* names among the annotation names and the strings of one file (see :func:`_quoted_names`)."""
    parts: list[ast.AST] = []
    for line, text in strings:
        if any(name in text for name in wanted):
            try:
                parts.append(parse_expression(text.strip()))
            except (SyntaxError, ValueError):  # a message or a statement, not an expression
                logger.debug("not an expression, so no use of a name: line %d", line)
    return wanted & (annotated | _names_of_parts(parts))


@dataclass(frozen=True)
class _FileFacts:
    """What the verdicts need of one file: the names it uses, what it defines, and (when asked) its re-exports and quoted names."""

    path: Path
    names: "set[str]"
    aliases: "set[tuple[str, str]]"
    elsewhere: "set[str]"
    definitions: "dict[str, str]"
    exports: "list[tuple[str, str]]"
    annotated: "frozenset[str]"
    strings: "tuple[tuple[int, str], ...]"


def _file_facts(parsed: ParsedFile, root: Path, constants: bool, with_exports: bool) -> _FileFacts:
    seen = _references(parsed.tree)
    imported = {alias.name for node in nodes_of(parsed.tree, ast.ImportFrom) for alias in node.names}
    elsewhere = seen.attributes | (seen.names if "*" in imported else seen.names & imported)
    exports: "list[tuple[str, str]]" = []
    if with_exports and parsed.path.name == "__init__.py":
        module = relative_posix(parsed.path, root).removesuffix("/__init__.py").replace("/", ".")
        exports = list(_facade_exports(parsed.tree, module))
    annotated, strings = _quoted_names(parsed.tree) if constants else (frozenset(), ())
    definitions = _definitions(parsed.tree, parsed.path, root, constants)
    return _FileFacts(parsed.path, seen.names, set(seen.aliases.items()), set(elsewhere), definitions, exports, annotated, strings)


def _uncalled(facts: "list[_FileFacts]", judged: "Optional[set[Path]]", private_only: bool, constants: bool) -> "dict[str, str]":
    uses = _Uses(facts)
    unused: dict[str, str] = {}
    for one in facts:
        if judged is not None and resolve_cached(one.path) not in judged:
            continue
        for name, key in one.definitions.items():
            if (not private_only or is_private_name(name)) and not uses.reach(name, one.path):
                unused.setdefault(key, name)

    if constants and unused:
        wanted = frozenset(unused.values())
        in_text = {name for one in facts for name in _used_in_text(one.annotated, one.strings, wanted)}
        unused = {key: name for key, name in unused.items() if name not in in_text}
    return unused


def _judged_files(paths: "list[Path]", defined_in: "Optional[Iterable[Path]]") -> "Optional[set[Path]]":
    judged = None if defined_in is None else {resolve_cached(p) for p in defined_in}
    if judged is not None and not judged <= {resolve_cached(p) for p in paths}:
        raise ValueError("defined_in names files that are not among files, so nobody looks at them")
    return judged


def _find_check(
    files: Iterable[Path],
    root: Path,
    *,
    allow_unparsed: bool = False,
    private_only: bool = False,
    constants: bool = False,
    defined_in: Optional[Iterable[Path]] = None,
) -> FileCheck:
    paths = [one_path(p) for p in files]

    def report(facts: "list[_FileFacts]", scan: ScanResult) -> "dict[str, str]":
        judged = _judged_files(paths, defined_in)
        if scan.unparsed and not allow_unparsed:
            scan.check_unparsed()
        return _uncalled(facts, judged, private_only, constants)

    return listed_check(paths, lambda parsed: [_file_facts(parsed, root, constants, False)], report, min_files=0, rel_root=root)


@checked_per_file(_find_check)
def find_uncalled_functions(
    files: Iterable[Path],
    root: Path,
    *,
    allow_unparsed: bool = False,
    private_only: bool = False,
    constants: bool = False,
    defined_in: Optional[Iterable[Path]] = None,
) -> dict[str, str]:
    """Return ``{"rel/path.py::name": name}`` for module-level functions nothing in *files* loads.

    *files* is the PRODUCTION set: the caller decides what that means, and must exclude tests. A
    test calling a function is not a production call site -- that is precisely how the two findings
    this module generalises stayed hidden, both of them fully covered by tests.

    The defining module is included when counting references, so a private helper used elsewhere in
    its own file is correctly seen as live. A file that cannot be read or parsed raises
    :class:`py_ci_shared._core.UnparsedFilesError`: its call sites are unknown, so every function it calls would be
    reported dead. ``allow_unparsed=True`` restores the old skip for callers that report problems themselves.

    A name belongs to the module that defines it (:class:`_Uses`): ``_parse`` of one module is not used because another module calls a
    ``_parse`` of its own. ``__getattr__`` and ``__dir__`` of a module are called by the interpreter and are not judged.

    ``private_only=True`` reports only functions whose own name starts with an underscore (not a dunder). A private function has no
    caller outside *files*, so a library whose public functions are called only by consumers can still look for dead private code.
    References are still collected from every function and file, so the findings are exactly the private subset of the default ones.

    ``constants=True`` judges module-level constants and classes as well: a pattern that nothing applies reads like a rule that is
    enforced. ``defined_in`` limits the definitions that are judged to these files (an internal package, whose public names have no
    caller outside *files* either); the uses still come from all of *files*.
    """
    return run_check(_find_check(files, root, allow_unparsed=allow_unparsed, private_only=private_only, constants=constants, defined_in=defined_in))


def _walk_problems(scan: Any, allow_unparsed: bool) -> list[str]:
    """The floor, then (unless *allow_unparsed*) the unparsable files, as problem strings for a walk that must not run."""
    problems: list[str] = []
    try:
        scan.check_floor()
    except AssertionError as exc:
        problems.append(str(exc))
    if not allow_unparsed:
        try:
            scan.check_unparsed()
        except UnparsedFilesError as exc:
            problems.append(str(exc))
    return problems


def _reexports(facts: "list[_FileFacts]") -> "dict[str, Exemption]":
    out: dict[str, Exemption] = {}
    for one in facts:
        for name, source in one.exports:
            out.setdefault(name, Exemption("PUBLIC_API", source))
    return out


def _assert_check(
    files: Iterable[Path],
    root: Path,
    baseline_path: Path,
    ignore: Iterable[str] = (),
    *,
    exempt: Optional[Mapping[str, Exemption]] = None,
    public_api_from_exports: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    private_only: bool = False,
    constants: bool = False,
    defined_in: Optional[Iterable[Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
) -> FileCheck:
    import pytest

    paths = [one_path(p) for p in files]

    def report(facts: "list[_FileFacts]", scan: ScanResult) -> None:
        problems = _walk_problems(scan, allow_unparsed)
        if problems:  # never write or compare a baseline from a broken walk
            pytest.fail("\n".join(problems), pytrace=False)

        exemptions: dict[str, Exemption] = dict(_reexports(facts)) if public_api_from_exports else {}
        exemptions.update(exempt or {})
        bad = [
            (
                f"{name}: category {ex.category!r} is not one of {sorted(CATEGORIES)}"
                if ex.category not in CATEGORIES
                else f"{name}: an exemption needs a non-empty reason"
            )
            for name, ex in exemptions.items()
            if ex.category not in CATEGORIES or not ex.reason.strip()
        ]
        if bad:
            pytest.fail("invalid uncalled-function exemption(s):\n  " + "\n  ".join(bad), pytrace=False)
        ignored = set(ignore) | set(exemptions)
        judged = _judged_files(paths, defined_in)
        if scan.unparsed and not allow_unparsed:
            scan.check_unparsed()
        found = _uncalled(facts, judged, private_only, constants)
        current = {k: v for k, v in found.items() if v not in ignored}
        do_refresh = refresh if refresh is not None else refresh_requested(REFRESH_FLAG, request)
        baseline = Baseline(baseline_path, gate="uncalled-functions", refresh_command=f"pytest {REFRESH_FLAG} (or PY_CI_SHARED_REFRESH=uncalled-functions)")
        outcome = baseline.enforce(sorted(current), refresh=do_refresh)
        if outcome.refreshed:
            refreshed_skip(f"uncalled-function baseline refreshed at {baseline_path.name} ({len(current)} entry/entries)")
        if outcome.missing:
            pytest.fail(outcome.message, pytrace=False)
        if outcome.new:
            what = "names are defined and never used" if constants else "functions are defined and never called"
            pytest.fail(
                f"these {what} by production code, so whatever they "
                "enforce is not enforced:\n  " + "\n  ".join(outcome.new) + "\n\nA test calling it is not a production call site, and neither is an `__all__` "
                "entry or a doctest -- that is how this class of dead control hides. Either wire it in, "
                "delete it, or add its name to `ignore` with a reason.",
                pytrace=False,
            )
        if outcome.unjustified:
            pytest.fail(outcome.message, pytrace=False)
        if outcome.stale:
            pytest.fail(
                "these are no longer uncalled and must be dropped from the baseline, or it stops "
                "meaning anything for them:\n  " + "\n  ".join(outcome.stale),
                pytrace=False,
            )

    return listed_check(paths, lambda parsed: [_file_facts(parsed, root, constants, public_api_from_exports)], report, min_files=min_files, rel_root=root)


@checked_per_file(_assert_check)
def assert_no_new_uncalled_function(
    files: Iterable[Path],
    root: Path,
    baseline_path: Path,
    ignore: Iterable[str] = (),
    *,
    exempt: Optional[Mapping[str, Exemption]] = None,
    public_api_from_exports: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    private_only: bool = False,
    constants: bool = False,
    defined_in: Optional[Iterable[Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
) -> None:
    """Fail if a module-level function has no production call site, unless it is baselined or exempt.

    ``exempt`` maps a bare name to an :class:`Exemption`; each must use a category from :data:`CATEGORIES` and a non-empty
    reason, otherwise the gate fails naming the bad entry. ``public_api_from_exports=True`` adds a PUBLIC_API exemption for
    every name a package ``__init__`` re-exports, so a library does not list them by hand. An explicit ``exempt`` entry wins
    over the automatic one. ``ignore`` remains for callers that keep bare names without a category.

    The baseline is a committed multiset (``_core.Baseline``). A MISSING baseline fails and names the refresh
    command; it is written only when a refresh is requested (``refresh=True``, ``--refresh-uncalled-functions-baseline``
    via the pytest *request* or command line, or env ``PY_CI_SHARED_REFRESH=uncalled-functions``), then the run is
    skipped. ``private_only=True`` judges only underscore-named functions (see :func:`find_uncalled_functions`); a baseline written
    without it holds public names, which then read as stale, so give a private-only gate its own baseline. ``constants`` and
    ``defined_in`` are those of :func:`find_uncalled_functions`. A walk that parsed fewer than *min_files* files, or hit an
    unparsable one, fails and never writes.

    ``ignore`` takes bare function NAMES for the cases this check cannot judge and should not guess
    at: a library's public API, a framework callback invoked by name from outside the repo, a
    plugin hook. Prefer listing those over lowering the bar, so the entries stay readable as
    decisions rather than as noise.
    """
    run_check(
        _assert_check(
            files,
            root,
            baseline_path,
            ignore,
            exempt=exempt,
            public_api_from_exports=public_api_from_exports,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            private_only=private_only,
            constants=constants,
            defined_in=defined_in,
            refresh=refresh,
            request=request,
        )
    )
