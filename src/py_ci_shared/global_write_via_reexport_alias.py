"""A write to a global through a re-exporting facade changes the facade's copy, not the global.

``facade.py`` holds ``from .impl import _LIMIT``; ``user.py`` does ``from . import facade as _f`` and ``_f._LIMIT = v``.
The name ``_f._LIMIT`` is rebound on the facade, while the code that reads ``impl._LIMIT`` never sees the change. The
setting appears to apply and does not, and nothing fails (mlframe 2026-07-18, ``_gpu_resident_radix_ktc.py``).

Per file, an assignment or augmented assignment to ``alias.NAME`` (unpacking included) is checked when ``NAME`` is ALL_CAPS (optionally
with a leading underscore), and ``alias`` is bound by a relative ``from . import mod as alias`` (or ``from .sub import mod``), at the top of
the module or in the function that writes, to a sibling module file. The sibling is a re-exporter of NAME when it binds NAME only through an
import, not through a module-level assignment, definition or class. Relative imports that resolve to no file are not checked.

Write through the owning module. Accepted deliberately with ``# reexport-write-ok: <reason>`` on the write's line or the
line above; a marker with no reason is a finding.

Usage::

    from py_ci_shared.global_write_via_reexport_alias import assert_global_write_via_reexport_alias

    def test_no_writes_through_reexports():
        assert_global_write_via_reexport_alias("mypackage", min_files=20)
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ImportAliases, SourceError, nodes_of, parse_file
from ._core.gate_contract import check_scan
from ._core.markers import marker_hint, marker_reason
from ._gate_report import scan_tree, skip_set

__all__ = ["MARKER", "RULE", "assert_global_write_via_reexport_alias", "find_global_write_via_reexport_alias"]

RULE = "global-write-via-reexport-alias"
MARKER = "reexport-write-ok"
_GLOBAL = re.compile(r"_?[A-Z][A-Z0-9_]*")


def _sibling(target: str, path: Path) -> Optional[Path]:
    """The module file that ``.mod``, ``.sub.mod`` or ``..mod`` names in the file at *path*; ``None`` for an absolute name and for no such file."""
    module = target.lstrip(".")
    level = len(target) - len(module)
    if not level or not module:
        return None
    base = path.parent
    for _ in range(level - 1):
        base = base.parent
    *packages, name = module.split(".")
    candidate = base.joinpath(*packages, f"{name}.py")
    return candidate if candidate.is_file() else None


def _origin_of_reexport(module_path: Path, name: str) -> Optional[str]:
    """Where *module_path* imports *name* from (e.g. ``.impl``) when it binds *name* only through an import, else None."""
    try:
        tree = parse_file(module_path)
    except SourceError:  # best-effort: a file of the tree that does not parse is reported by the scan
        return None
    origin: Optional[str] = None
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and any((a.asname or a.name) == name for a in node.names):
            origin = "." * node.level + (node.module or "")
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and any((a.asname or a.name.split(".")[0]) == name for a in node.names):
            origin = origin or "?"
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
            return None
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(n.id == name and isinstance(n.ctx, ast.Store) for t in targets for n in nodes_of(t, ast.Name)):
                return None
    return origin


def _writes(tree: ast.Module) -> Iterator[tuple[ast.Name, str, ast.stmt]]:
    """``(name, ATTR, statement)`` for each ``<name>.<ATTR>`` that ``=``, ``+=``, ``: T =`` or an unpacking writes; a bare ``<name>.<ATTR>: T`` writes
    nothing."""
    for node in nodes_of(tree, ast.Assign, ast.AnnAssign, ast.AugAssign):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if node.value is not None else []
        for written in (n for target in targets for n in nodes_of(target, ast.Attribute)):
            if isinstance(written.ctx, ast.Store) and isinstance(written.value, ast.Name):
                yield written.value, written.attr, node


def find_global_write_via_reexport_alias(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every write to a re-exported ALL_CAPS name through a sibling facade under *root*, sorted by path and line."""
    base = Path(root)
    scan = scan_tree(root, skip=skip_set(skip_dir_names, include_tests=include_tests), use_git=use_git)
    check_scan(scan, min_files=min_files, allow_unparsed=allow_unparsed)
    out: list[Finding] = []
    for parsed in scan:
        written = [write for write in _writes(parsed.tree) if _GLOBAL.fullmatch(write[1])]
        aliases = ImportAliases.from_tree(parsed.tree, scoped=True) if written else ImportAliases()
        for owner, name, stmt in written:
            module = _sibling(aliases.qualified_name(owner) or "", base / parsed.rel)
            origin = _origin_of_reexport(module, name) if module is not None else None
            if module is None or origin is None:
                continue
            reason = marker_reason(parsed.lines, MARKER, stmt.lineno, stmt.end_lineno)
            if reason:
                continue
            out.append(
                Finding(
                    parsed.rel,
                    stmt.lineno,
                    RULE,
                    f"`{owner.id}.{name} = ...` rebinds the facade `{module.name}`, which imports {name} from `{origin}`; that module's global is unchanged. Write through `{origin}`{marker_hint(MARKER, reason)}",
                )
            )
    return sorted(out, key=lambda f: (f.path, f.line))


def assert_global_write_via_reexport_alias(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any write to a re-exported global through a facade alias."""
    found = find_global_write_via_reexport_alias(
        root,
        skip_dir_names=skip_dir_names,
        include_tests=include_tests,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )
    if found:
        raise AssertionError(f"{len(found)} {RULE} finding(s):\n  " + "\n  ".join(f.render() for f in found))
