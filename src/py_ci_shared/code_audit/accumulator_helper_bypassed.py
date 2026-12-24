"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from pathlib import Path

from .._core.shared_helpers import assigned_names, final_name, head_name
from ._class_bases import ClassFamilies
from ._base import (
    walk_tree,
    Finding,
    is_test_file,
    _DEFAULT_EXCLUDE_DIRS,
    _arg_names,
    _iter_py_files,
    _line_text,
    _read_src_lines,
    _safe_parse,
    _subscript_index,
    walk_nodes,
)

__all__ = ["scan_accumulator_helper_bypassed"]

# --- a shared accumulator that some call sites write around ------------------------------------
#
# A module grows a helper -- `_inc_stat(name)`, `record(event)`, `_bump(counter)` -- that owns one
# structure and does something on the way in: registers the key, clamps the value, takes a lock,
# fires a callback. Most call sites use it. One or two write to the structure directly, and those
# skip whatever the helper does.
#
# In the audited codebase this was a production `KeyError`: `_inc_stat("overlapping_axis_skipped")`
# on a key the reset function never declared. The direct writers were the ones that had never gone
# through the helper's registration, and a green test suite said nothing because only one test
# built its stats from the real initialiser.
#
# Three conditions, each added because the version without it was wrong on real code:
#
# * the structure is SHARED -- an attribute or a module-level name, never a local. Accepting a
#   local made every scanner in this very package look like a bypass, because each appends to its
#   own `findings` list: 56 hits across three repositories, not one of them real.
# * the structure READS as an accumulator. Without that the rule named `_get_infonet_model` the
#   owner of `path` and a numba kernel cache the owner of `atomic`.
# * the helper writes the accumulator using ITS OWN PARAMETER as the key. That is what separates
#   `_inc_stat(name)` from an ordinary site writing `stats["dup"] += 1`. Without it the rule
#   picked whichever writer it saw first and called it the owner, reporting two functions that
#   both write `self.stats` with literal keys, where no helper exists at all.
#
# Setup functions (`__init__`, `reset`, `_reset_stats`) are never bypasses: building the structure
# is not writing around the accumulator that maintains it.

# Matched as whole `_`-separated SEGMENTS of the function name, never as substrings: as substrings
# `load`/`copy`/`init` exempted `upload_batch`, `download_page`, `reload_rows`, `payload_scan` and
# `recopy` -- ordinary methods, every one of them a possible bypass site.
_REBUILDING_NAME_PARTS = frozenset({"init", "reset", "clear", "setup", "load", "restore", "from", "new", "copy", "snapshot", "getstate", "setstate"})
_ACCUMULATING_METHODS = frozenset({"append", "add", "extend", "update", "insert"})
_ACCUMULATOR_HINTS = ("stat", "count", "counter", "metric", "tally", "total", "histogram", "skipped", "errors", "failures", "seen")


def _mutated_structures(node: ast.AST, module_level: frozenset[str]) -> set[str]:
    """The SHARED structures this subtree writes to, by subscript or by a mutating method."""
    written: set[str] = set()
    for sub in walk_nodes(node):
        target: ast.expr | None = None
        if isinstance(sub, ast.Subscript) and isinstance(sub.ctx, (ast.Store, ast.Del)):
            target = sub.value
        elif isinstance(sub, ast.AugAssign) and isinstance(sub.target, ast.Subscript):
            target = sub.target.value
        elif isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr in _ACCUMULATING_METHODS:
            target = sub.func.value
        if isinstance(target, ast.Attribute):
            written.add(target.attr)
        elif isinstance(target, ast.Name) and target.id in module_level:
            written.add(target.id)
    return written


def _is_setup(name: str) -> bool:
    """Whether this function's job is to build the structure rather than accumulate into it."""
    return bool(_REBUILDING_NAME_PARTS & set(name.lower().split("_")))


def _module_assigned_names(tree: ast.Module) -> frozenset[str]:
    """Names ASSIGNED at module level -- the only bare names shared between functions.

    Narrower on purpose than ``_base.module_level_names``, which also counts imports and def/class
    names: a function name is not a structure this rule can be written around.
    """
    return frozenset(name for stmt in tree.body for name, _ in assigned_names(stmt))


def _called_names(tree: ast.Module) -> set[str]:
    """Every name called anywhere in this module. A function nobody calls is not the way in."""
    called: set[str] = set()
    for node in walk_tree(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                called.add(func.id)
            elif isinstance(func, ast.Attribute):
                called.add(func.attr)
    return called


def _keys_by_parameter(func: ast.AST, structure: str) -> bool:
    """Whether this function writes the accumulator using one of its own parameters as the key."""
    if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    params = set(_arg_names(func))
    for sub in walk_nodes(func):
        subscript: ast.Subscript | None = None
        if isinstance(sub, ast.Subscript) and isinstance(sub.ctx, ast.Store):
            subscript = sub
        elif isinstance(sub, ast.AugAssign) and isinstance(sub.target, ast.Subscript):
            subscript = sub.target
        if subscript is None:
            continue
        owner = subscript.value
        name = owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", "")
        if name != structure:
            continue
        index = _subscript_index(subscript)
        if isinstance(index, ast.Name) and index.id in params:
            return True
    return False


def _accumulates(node: ast.AST, structure: str) -> bool:
    """Whether this node ACCUMULATES into the structure, rather than assigning a fresh value.

    The helper's operation is `+=`. `self.stats["root_total_count"] = count` stores a measurement
    that was just computed; routing it through `_inc_stat` would be wrong, not safer. All four of
    this rule's surviving hits in one codebase were that shape, and narrowing to accumulation is
    the difference between a rule about a real bypass and a rule about any write at all.
    """
    if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Subscript):
        owner = node.target.value
        name = owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", "")
        return name == structure
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Subscript):
        owner = node.targets[0].value
        name = owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", "")
        if name != structure:
            return False
        # `stats[k] = stats.get(k, 0) + 1` is `+=` spelled out, and is the same bypass.
        return any(
            isinstance(sub, ast.Attribute)
            and sub.attr == "get"
            and isinstance(sub.value, (ast.Attribute, ast.Name))
            and (sub.value.attr if isinstance(sub.value, ast.Attribute) else sub.value.id) == structure
            for sub in walk_nodes(node.value)
        )
    return False


def _is_lock_with(node: ast.With | ast.AsyncWith) -> bool:
    """True when a ``with`` statement's context expressions name a lock or mutex.

    Only the context expressions themselves (`with self._ids_lock:`), and matched on whole
    `_`-separated segments: scanning the whole subtree for the substring "lock" let
    `with self._block_reader:`, `with blocking_section():` and `with clock_timer:` silence
    genuine bypasses.
    """
    names: set[str] = set()
    for item in node.items:
        for sub in walk_nodes(item.context_expr):
            if isinstance(sub, ast.Attribute):
                names.add(sub.attr)
            elif isinstance(sub, ast.Name):
                names.add(sub.id)
    return any({"lock", "mutex"} & set(name.lower().split("_")) for name in names)


def _lines_under_a_lock(func: ast.AST) -> set[int]:
    """Line numbers inside a `with <something>lock:` block in this function.

    The helper this rule points at is typically nothing BUT a lock plus the write, so a direct
    write that already holds the lock has skipped nothing that matters. Without this the rule
    reported fifteen sites in one codebase, most of them inside `with self._ids_lock:`.
    """
    protected: set[int] = set()
    for node in walk_nodes(func):
        if not isinstance(node, (ast.With, ast.AsyncWith)) or not _is_lock_with(node):
            continue
        for stmt in node.body:
            for sub in walk_nodes(stmt):
                line = getattr(sub, "lineno", None)
                if line is not None:
                    protected.add(line)
    return protected


def _owners_of_accumulators(parsed: list[tuple[str, ast.Module, list[str]]], called: set[str]) -> dict[str, list[tuple[str, str]]]:
    """Every function that keys an accumulator by one of its own parameters, per structure.

    A list, not one winner: a module routinely carries a batched sibling (`_inc_stat` and
    `_inc_stats`), and treating a second parameter-keyed writer as ambiguous discarded both.
    """
    owners: dict[str, list[tuple[str, str]]] = {}
    for rel, tree, lines in parsed:
        # An owner writes a structure whose name carries an accumulator hint, and that name is written out in the function's own source: a module or a
        # function whose text holds no hint cannot be one, so it is not walked.
        module_text = "\n".join(lines).lower()
        if not any(hint in module_text for hint in _ACCUMULATOR_HINTS):
            continue
        module_level = _module_assigned_names(tree)
        for func in walk_tree(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if _is_setup(func.name) or func.name not in called:
                continue
            body_text = "\n".join(lines[func.lineno - 1 : getattr(func, "end_lineno", None) or len(lines)]).lower()
            if not any(hint in body_text for hint in _ACCUMULATOR_HINTS):
                continue
            written = _mutated_structures(func, module_level)
            if len(written) != 1:
                continue
            structure = next(iter(written))
            if not any(hint in structure.lower() for hint in _ACCUMULATOR_HINTS):
                continue
            if _keys_by_parameter(func, structure):
                owners.setdefault(structure, []).append((func.name, rel))
    return owners


def _classes(parsed: list[tuple[str, ast.Module, list[str]]]) -> "tuple[ClassFamilies, dict[tuple[str, str], set[str]], dict[str, set[str]]]":
    """The families of the tree's classes, ``{(file, method name) -> classes that define it}`` and ``{class -> attributes it creates itself}``."""
    bases: dict[str, set[str]] = {}
    methods: dict[tuple[str, str], set[str]] = {}
    created: dict[str, set[str]] = {}
    for rel, tree, _lines in parsed:
        for cls in walk_tree(tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            bases.setdefault(cls.name, set()).update(final_name(base) or "" for base in cls.bases)
            for method in cls.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    methods.setdefault((rel, method.name), set()).add(cls.name)
                    if method.name in ("__init__", "__post_init__"):
                        stored = (node for node in walk_nodes(method) if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store))
                        created.setdefault(cls.name, set()).update(node.attr for node in stored if head_name(node) == "self")
    return ClassFamilies(bases), methods, created


def _can_use(writer: "set[str]", owner: "set[str]", families: ClassFamilies, has_its_own: bool) -> bool:
    """Whether a method of one of the classes *writer* can call a helper of one of the classes *owner*. An unrelated class that creates the structure itself
    cannot; one that creates none may be a mixin beside the owner."""
    return not has_its_own or not owner or any(theirs in families.family(mine) for mine in writer for theirs in owner)


def _bypasses_in(
    rel: str,
    tree: ast.Module,
    src_lines: list[str],
    owners: dict[str, list[tuple[str, str]]],
    classes: "tuple[ClassFamilies, dict[tuple[str, str], set[str]], dict[str, set[str]]]",
) -> list[Finding]:
    """Every site in this module that accumulates into an owned structure without its helper."""
    findings: list[Finding] = []
    module_level = _module_assigned_names(tree)
    for func in walk_tree(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) or _is_setup(func.name):
            continue
        protected = _lines_under_a_lock(func)
        for structure in sorted(_mutated_structures(func, module_level)):
            families, methods, created = classes
            mine = methods.get((rel, func.name), set())
            own = any(structure.rpartition(".")[2] in created.get(cls, ()) for cls in mine)
            entry = [(name, file) for name, file in owners.get(structure, []) if _can_use(mine, methods.get((file, name), set()), families, own)]
            # (file, name), not the bare name: a same-named helper in an unrelated module must not
            # suppress a genuine bypass here.
            if not entry or any(name == func.name and owner_file == rel for name, owner_file in entry):
                continue
            site = _first_bypass(func, structure, protected)
            if site is None:
                continue
            named = ", ".join(f"`{name}`" for name, _file in entry)
            owns, they, are, keys = ("own", "they", "are", "key") if len(entry) > 1 else ("owns", "it", "is", "keys")
            findings.append(
                Finding(
                    check="accumulator_helper_bypassed",
                    severity="P2",
                    file=rel,
                    line=site,
                    snippet=_line_text(src_lines, site),
                    detail=(
                        f"`{func.name}` accumulates into `{structure}` directly, while {named} "
                        f"({entry[0][1]}) {owns} it -- {they} {are} what {keys} the accumulator by an "
                        "argument. Whatever they do on the way in (registering the key, clamping, "
                        "locking) this write skips, and an unregistered key reached production as "
                        "a KeyError exactly this way. Route it through the helper, or say why "
                        "this site cannot."
                    ),
                )
            )
    return findings


def _first_bypass(func: ast.AST, structure: str, protected: set[int]) -> int | None:
    """The line of the first unprotected accumulation into ``structure`` in this function."""
    for sub in walk_nodes(func):
        if not isinstance(sub, (ast.Assign, ast.AugAssign)) or not _accumulates(sub, structure):
            continue
        if sub.lineno not in protected:
            return sub.lineno
    return None


def scan_accumulator_helper_bypassed(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a shared accumulator with a dedicated helper that other sites write around.

    The helper does something on the way in -- registers the key, clamps the value, takes a lock --
    and a direct write skips all of it. That is how `_inc_stat("overlapping_axis_skipped")` reached
    production as a `KeyError`: the key had never been declared, because the writers that would
    have declared it bypassed the helper.

    Package-wide in two passes, because a mixin splits the accumulator from its writers across
    files: `_inc_stat` in one mixin and the direct `self.stats[...] += ...` writes in its sibling.
    A per-file rule saw a helper with no bypasses and bypasses with no helper, and so reported
    nothing on the very defect it was written for.
    """
    parsed: list[tuple[str, ast.Module, list[str]]] = []
    for py in _iter_py_files(root, exclude_dirs):
        tree = _safe_parse(py)
        if tree is None:
            continue
        parsed.append((py.relative_to(root).as_posix(), tree, _read_src_lines(py)))

    # Every name called ANYWHERE in the tree. Per-file was wrong: `_inc_stat` is defined in a mixin
    # and called only from its siblings, so its own file never mentions it and the helper was
    # skipped as uncalled -- on the exact defect this rule was written for.
    called: set[str] = set()
    for _rel, tree, _lines in parsed:
        called |= _called_names(tree)

    owners = _owners_of_accumulators(parsed, called)
    classes = _classes(parsed)
    if not owners:
        return []

    findings: list[Finding] = []
    for rel, tree, src_lines in parsed:
        # A test arranging `c.stats["count_queries"] = 0` before asserting on it is building a
        # fixture, not bypassing an accumulator -- five of this rule's nine surviving hits were
        # exactly that, and reporting them would teach readers to skim the rest.
        # A test module's direct writes are fixture setup, not a bypassed accumulator.
        if is_test_file(rel):
            continue
        findings.extend(_bypasses_in(rel, tree, src_lines, owners, classes))
    return findings
