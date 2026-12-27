"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs.

DELIBERATE PAIR, not an accident -- `reexport_patch_target.py` targets the same defect class. THIS
one is what `run_all()` selects by default; the two differ in exactly one place, their
false-positive suppression rule, and this one is the more permissive reading: it goes SILENT when
the facade also calls the name, because the patch then does reach a real call and which one the
test means is not decidable from here (see the third bullet of the reported-when list below). Its
sibling reports that case, and is `registry.OPT_IN_ONLY` for exactly that reason.

Shared-gate counterpart: py_ci_shared.inert_patch_targets reports a patch of a name the module does not
have. This scanner reports a patch of a name the module has only as a re-export, a different shape.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import NamedTuple

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of
from .._core.shared_helpers import argument, constant_of
from ._base import walk_tree, Finding, is_test_file, _DEFAULT_EXCLUDE_DIRS, _dotted_module_path, _iter_py_files, _line_text, _read_src_lines, _safe_parse

__all__ = ["scan_patch_target_is_a_reexport"]

# --- a patch aimed at a re-export, where the real call site never looks -------------------------
#
# `patch("facade.fetch")` rebinds the name in `facade`'s namespace. That works only if the code
# under test reaches `fetch` THROUGH `facade` at call time. When `facade` merely re-exports it
# (`from _impl import fetch`) and the real caller lives in `_impl` and calls `fetch()` directly,
# the patch rebinds a name nobody reads: the production function still runs, the mock records no
# calls, and every assertion about it is vacuous.
#
# What it costs depends on what the test then does, and the rule does not overstate it. A test that
# asserts ON THE MOCK (`m.assert_called_once()`, or an expected return value) fails loudly, and is
# merely confusing. The expensive case is the defensive patch -- one applied to keep a test off the
# network or the database -- where the assertions are about the output: the production function
# runs, reaches the real dependency, and the test passes anyway. Verified by construction: the
# worked example in the tests returns the production value, not the mocked one.
#
# A facade module is precisely where this happens, and a facade is exactly what a package with a
# monolith split into siblings and re-exports will have.
#
# MEASURED REACH, so silence is not mistaken for coverage. On the scraper codebase this rule comes
# from: 1,407 string patch targets, 823 of them naming a re-exported name, 328 where the facade
# does not use the name itself -- and zero where the implementation calls it directly, because
# every implementation module there reaches back through its own facade (`_facade.fetch()`). Those
# patches all land. That is the answer, not a gap: an earlier version that counted the
# facade-routed call as a direct one reported fifteen correct tests as vacuous.
#
# Reported when all three hold:
#
# * the patch target names a module in this tree that binds the name by `from ... import name`,
#   not by defining it.
# * the module the name is imported FROM also calls it.
# * the facade module itself does not call it -- if the facade calls it too, the patch does reach
#   that call, and whether the test means the other one is not decidable from here.

def _patch_targets(tree: ast.Module) -> list[tuple[str, int]]:
    """(dotted target, line) for every `patch("a.b.c")` and `patch.object(mod, "c")` here.

    `patch.object(...)` is a standard spelling; matching only on the callee's last attribute saw
    it as `object` and never examined it.
    """
    aliases = ImportAliases.from_tree(tree)
    targets: list[tuple[str, int]] = []
    for node in nodes_of(tree, ast.Call):
        *_, owner_name, function = ("", *(aliases.qualified_name(node) or "").split("."))
        first = argument(node, 0, "target")
        if function == "patch":
            dotted = constant_of(first, tree)
            if dotted is not None and isinstance(dotted.value, str) and "." in dotted.value:
                targets.append((dotted.value, node.lineno))
        elif (owner_name, function) == ("patch", "object") and first is not None:
            owner, attr = aliases.qualified_name(first), constant_of(argument(node, 1, "attribute"), tree)
            if owner and attr is not None and isinstance(attr.value, str):
                targets.append((f"{owner}.{attr.value}", node.lineno))
    return targets


def _resolve(module: str | None, level: int, package: str, is_package: bool = True) -> str:
    """Turn a possibly-relative `from . import x` module into an absolute dotted path.

    Relative imports are the normal spelling inside a package, and leaving them unresolved was why
    this rule found nothing at all: 328 candidate patches in one codebase all named an origin like
    `_core`, which resolves to no top-level module, so every one was dropped at the last step.
    """
    if not level:
        return module or ""
    # `package` is the module's OWN dotted path. For a plain module (`pkg/facade.py` -> `pkg.facade`)
    # the containing package is one segment shorter; for a `__init__.py` it is the path itself.
    # Getting this wrong made `pkg/facade.py`'s `from ._impl import fetch` resolve to
    # `pkg.facade._impl`, a module that does not exist, so the relative spelling never matched.
    base = package.split(".") if is_package else package.split(".")[:-1]
    # `from . import x` inside `pkg.mod` is `pkg`; each extra dot climbs one more level.
    prefix = base[: len(base) - level + 1] if len(base) >= level else []
    return ".".join([*prefix, module]) if module else ".".join(prefix)


def _reexports(tree: ast.Module, package: str, is_package: bool = True) -> dict[str, str]:
    """Names this module binds by `from X import name` rather than defining, mapped to X."""
    defined = {node.name for node in walk_tree(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    imported: dict[str, str] = {}
    for node in walk_tree(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        origin = _resolve(node.module, node.level, package, is_package)
        if not origin:
            continue
        for alias in node.names:
            bound = alias.asname or alias.name
            if bound != "*" and bound not in defined:
                imported[bound] = origin
    return imported


def _bare_calls(tree: ast.Module) -> set[str]:
    """Names this module calls DIRECTLY -- `fetch()`, never `facade.fetch()`.

    The distinction is the whole rule, and getting it wrong inverted the answer. An implementation
    module routinely calls back through its own facade (`_facade._load_tracked_active_from_db(db)`),
    and a patch on the facade DOES reach that call. Counting attribute calls here reported fifteen
    correct tests in one codebase as vacuous.
    """
    return {node.func.id for node in walk_tree(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}


def _any_calls(tree: ast.Module) -> set[str]:
    """Names this module calls at all, bare or through an attribute.

    Used for the FACADE side, where either spelling means the patch lands on something real.
    """
    called: set[str] = set()
    for node in walk_tree(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            called.add(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            called.add(node.func.attr)
    return called


class _Module(NamedTuple):
    """What a patch on a module, or on a name it re-exports, needs to know about it."""

    #: Names it re-exports and never calls itself, mapped to the module they come from. A name it does call is left out: a patch on it lands somewhere real.
    uncalled_reexports: dict[str, str]
    bare_calls: set[str]


def _index_modules(root: Path, exclude_dirs: frozenset[str]) -> dict[str, _Module]:
    """Every parsable module under *root* by dotted path."""
    modules: dict[str, _Module] = {}
    for py in _iter_py_files(root, exclude_dirs):
        tree = _safe_parse(py)
        if tree is not None:
            dotted = _dotted_module_path(py.relative_to(root).as_posix())
            called = _any_calls(tree)
            reexports = {name: origin for name, origin in _reexports(tree, dotted, py.name == "__init__.py").items() if name not in called}
            modules[dotted] = _Module(reexports, _bare_calls(tree))
    return modules


def _vacuous_reexport_origin(module_path: str, attribute: str, modules: dict[str, _Module]) -> str | None:
    """The module a facade re-exports *attribute* from when a patch on the facade would be vacuous, else None."""
    facade = modules.get(module_path)
    origin = None if facade is None else facade.uncalled_reexports.get(attribute)
    source = None if origin is None else modules.get(origin)
    return origin if source is not None and attribute in source.bare_calls else None


def scan_patch_target_is_a_reexport(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a test that patches a name on a facade the real caller never looks through.

    `patch("facade.fetch")` rebinds the name in `facade`'s namespace, which reaches the code under
    test only if it resolves `fetch` through `facade` at call time. When `facade` re-exports it
    from `_impl` and the caller lives in `_impl` calling `fetch()` directly, the patch rebinds a
    name nobody reads: the production function runs, the mock records nothing, and every assertion
    about it is vacuous.

    Silent when the facade calls the name too -- the patch does reach that call, and which one the
    test means is not decidable from here.
    """
    findings: list[Finding] = []
    modules = _index_modules(root, exclude_dirs)

    for py in _iter_py_files(root, exclude_dirs):
        if not is_test_file(py, root):
            continue
        tree = _safe_parse(py)
        if tree is None:
            continue
        src_lines = _read_src_lines(py)
        rel = py.relative_to(root).as_posix()

        for target, line in _patch_targets(tree):
            module_path, _, attribute = target.rpartition(".")
            origin = _vacuous_reexport_origin(module_path, attribute, modules)
            if origin is None:
                continue
            findings.append(
                Finding(
                    check="patch_target_is_a_reexport",
                    severity="P1",
                    file=rel,
                    line=line,
                    snippet=_line_text(src_lines, line),
                    detail=(
                        f"`{module_path}` does not define `{attribute}` -- it re-exports it from "
                        f"`{origin}`, which is also where it is called. Patching it here rebinds a "
                        "name nothing reads at call time: the production function still runs, the "
                        f"mock records nothing, and every assertion about it holds vacuously. Patch "
                        f"`{origin}.{attribute}` instead."
                    ),
                )
            )
    return findings
