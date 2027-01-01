"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""
from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of
from .._core.shared_helpers import argument, assigned_names, constant_of
from .._core.unparse import unparse_stable
from ._base import _rel, walk_nodes, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _own_nodes, _line_text, _read_src_lines, _safe_parse

__all__ = ["scan_readonly_to_numpy_mutation"]

# --- in-place numpy mutation of an uncopied pandas .to_numpy() result --------

# ``np.<attr>(target, ...)`` calls whose first positional arg is mutated IN PLACE.
_INPLACE_MUTATORS = frozenset({"fill_diagonal", "copyto"})


def _is_to_numpy_call_without_copy(call: ast.Call, tree: ast.Module) -> bool:
    """True for ``<anything>.to_numpy(...)`` with no ``copy=True`` keyword argument.

    Under pandas Copy-on-Write (default from pandas 3.0, opt-in in 2.x via
    ``pd.options.mode.copy_on_write``), ``DataFrame.to_numpy()`` / ``Series.to_numpy()`` can return
    a read-only view of the frame's backing storage. Passing that straight into an in-place numpy
    mutator raises ``ValueError: underlying array is read-only`` -- environment-dependent (silent
    on a non-CoW pandas install, real on a CoW one), so it is easy to ship unnoticed.
    """
    func = call.func
    if not (isinstance(func, ast.Attribute) and func.attr == "to_numpy"):
        return False
    copy = constant_of(argument(call, 1, "copy"), tree)
    return copy is None or copy.value is not True


def _mutated_argument(call: ast.Call, aliases: ImportAliases) -> "ast.expr | None":
    """The array that ``np.fill_diagonal(X, ...)`` / ``np.copyto(X, ...)`` writes into, or None for any other call."""
    if isinstance(call.func, ast.Attribute) and call.func.attr not in _INPLACE_MUTATORS:
        return None
    module, _, name = (aliases.qualified_name(call) or "").rpartition(".")
    if name not in _INPLACE_MUTATORS or module not in ("np", "numpy"):
        return None
    return argument(call, 0, "a", "dst")


def _risky_to_numpy_names(func_node: ast.AST, tree: ast.Module) -> set[str]:
    """Names assigned directly from an uncopied ``.to_numpy()`` call within this function's own scope."""
    risky_names: set[str] = set()
    for node in _own_nodes(func_node):
        risky_names.update(name for name, value in assigned_names(node) if isinstance(value, ast.Call) and _is_to_numpy_call_without_copy(value, tree))
    return risky_names


def _uncopied_targets(tree: ast.Module, aliases: ImportAliases) -> "Iterator[tuple[ast.Call, ast.expr]]":
    """Each in-place mutator call of *tree* with the uncopied ``.to_numpy()`` view it writes into."""
    inherited: "dict[int, set[str]]" = {}  # names a closure reads from the functions around it
    for func_node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        rebound = {name for node in _own_nodes(func_node) for name, _value in assigned_names(node)}
        risky_names = _risky_to_numpy_names(func_node, tree) | (inherited.get(id(func_node), set()) - rebound)
        for inner in walk_nodes(func_node):
            if inner is not func_node and isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inherited.setdefault(id(inner), set()).update(risky_names)
        for node in _own_nodes(func_node):
            if not isinstance(node, ast.Call):
                continue
            target = _mutated_argument(node, aliases)
            if isinstance(target, ast.Name) and target.id in risky_names:
                yield node, target
            elif isinstance(target, ast.Call) and _is_to_numpy_call_without_copy(target, tree):
                yield node, target


def scan_readonly_to_numpy_mutation(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find ``np.fill_diagonal(X, ...)`` / ``np.copyto(X, ...)`` where ``X`` was assigned, earlier
    in the same function, from an uncopied ``<pandas obj>.to_numpy()`` call.

    Real bug this generalizes (2026-07-31, mlframe): ``dataset_diagnostics`` fed
    ``df.corr().to_numpy()`` straight into ``np.fill_diagonal(C, 0.0)``; under a CoW-enabled pandas
    install ``to_numpy()`` returned a read-only array and the mutation raised at runtime, while
    passing silently on a non-CoW install -- invisible without the exact same pandas config. Fix:
    ``.to_numpy(copy=True)``.

    False-negative-biased by design (matches this package's other heuristic scanners): only
    same-function, same-name tracking (no cross-function/attribute flow), only the two mutators
    listed above, and only a direct ``Name = <call>.to_numpy()`` assignment shape, or that call right in the argument.
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        aliases = ImportAliases.from_tree(tree)
        if not any(_mutated_argument(call, aliases) for call in nodes_of(tree, ast.Call)):
            return  # a finding needs an in-place mutator somewhere in the module
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        for node, target in _uncopied_targets(tree, aliases):
            findings.append(Finding(
                check="readonly_to_numpy_mutation",
                severity="P2",
                file=rel,
                line=node.lineno,
                snippet=_line_text(src_lines, node.lineno),
                detail=(
                    f"`{unparse_stable(target)}` came from an uncopied `.to_numpy()` and is passed to an in-place "
                    f"numpy mutator; under pandas Copy-on-Write this raises `ValueError: underlying "
                    f"array is read-only`. Use `.to_numpy(copy=True)`."
                ),
            ))

    each_py_file(root, exclude_dirs, visit)
    return findings
