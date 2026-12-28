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
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

from ._core.packed import LateDict
from ._core import Finding, ImportAliases, SourceError, nodes_of, parse_file
from ._core.gate_contract import check_scan
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._core.markers import marker_hint, marker_reason
from ._gate_report import skip_set, tree_check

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


def _binding_of(tree: ast.Module, name: str) -> "tuple[Optional[str], bool]":
    """``(origin, bound)`` of *name* at the top of *tree*: the module it is imported from when an import is its only binding, else ``None``; and whether anything binds it."""
    origin: Optional[str] = None
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and any((a.asname or a.name) == name for a in node.names):
            origin = "." * node.level + (node.module or "")
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and any((a.asname or a.name.split(".")[0]) == name for a in node.names):
            origin = origin or "?"
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
            return None, True
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(n.id == name and isinstance(n.ctx, ast.Store) for t in targets for n in nodes_of(t, ast.Name)):
                return None, True
    return origin, origin is not None


def _bindings(tree: ast.Module) -> "dict[str, tuple[Optional[str], bool]]":
    """:func:`_binding_of` for every ALL_CAPS name the top level of *tree* names."""
    names: "set[str]" = set()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(a.asname or a.name.split(".")[0] for a in node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(n.id for t in targets for n in nodes_of(t, ast.Name))
    return {name: _binding_of(tree, name) for name in names if _GLOBAL.fullmatch(name)}


def _writes(tree: ast.Module) -> Iterator[tuple[ast.Name, str, ast.stmt]]:
    """``(name, ATTR, statement)`` for each ``<name>.<ATTR>`` that ``=``, ``+=``, ``: T =`` or an unpacking writes; a bare ``<name>.<ATTR>: T`` writes
    nothing."""
    for node in nodes_of(tree, ast.Assign, ast.AnnAssign, ast.AugAssign):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if node.value is not None else []
        for written in (n for target in targets for n in nodes_of(target, ast.Attribute)):
            if isinstance(written.ctx, ast.Store) and isinstance(written.value, ast.Name):
                yield written.value, written.attr, node


@dataclass
class _Write:
    """One write to ``alias.NAME`` of a sibling module, with what its report needs: no node is kept."""

    path: str
    line: int
    owner: str
    name: str
    module: Path
    reason: Optional[str]


def _writes_of(parsed: ParsedFile, base: Path, accept_lines: "Collection[str]") -> "list[_Write]":
    written = [write for write in _writes(parsed.tree) if _GLOBAL.fullmatch(write[1])]
    if not written:
        return []
    aliases = ImportAliases.from_tree(parsed.tree, scoped=True)
    out: "list[_Write]" = []
    for owner, name, stmt in written:
        module = _sibling(aliases.qualified_name(owner) or "", base / parsed.rel)
        reason = marker_reason(parsed.lines, MARKER, stmt.lineno, stmt.end_lineno) if module is not None else None
        if module is None or reason:
            continue
        if any(marker in parsed.lines[stmt.lineno - 1] for marker in accept_lines):
            continue
        out.append(_Write(parsed.rel, stmt.lineno, owner.id, name, module, reason))
    return out


def _find_check(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    flag_unbound: bool = False,
    accept_lines: "Collection[str]" = (),
) -> FileCheck:
    base = Path(root)
    summaries: "LateDict[Path, dict[str, tuple[Optional[str], bool]]]" = LateDict()
    writes: "list[_Write]" = []

    def visit(parsed: ParsedFile) -> None:
        summaries[(base / parsed.rel).resolve()] = _bindings(parsed.tree)
        writes.extend(_writes_of(parsed, base, accept_lines))

    def binding(module: Path, name: str) -> "tuple[Optional[str], bool]":
        known = summaries.get(module.resolve())
        if known is None:  # a sibling outside the scanned files
            try:
                return _binding_of(parse_file(module), name)
            except SourceError:  # best-effort: a file of the tree that does not parse is reported by the scan
                return None, True
        return known.get(name, (None, False))

    def finish(scan: ScanResult) -> "list[Finding]":
        check_scan(scan, min_files=min_files, allow_unparsed=allow_unparsed)
        out: "list[Finding]" = []
        for write in writes:
            origin, bound = binding(write.module, write.name)
            head = f"`{write.owner}.{write.name} = ...` rebinds the facade `{write.module.name}`, "
            if origin is not None:
                message = head + f"which imports {write.name} from `{origin}`; that module's global is unchanged. Write through `{origin}`"
            elif flag_unbound and not bound:
                message = head + f"which does not define {write.name} at its top level; write through the module that does"
            else:
                continue
            out.append(Finding(write.path, write.line, RULE, message + marker_hint(MARKER, write.reason)))
        return sorted(out, key=lambda f: (f.path, f.line))

    return tree_check(root, visit, finish, skip=skip_set(skip_dir_names, include_tests=include_tests), use_git=use_git)


def find_global_write_via_reexport_alias(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    flag_unbound: bool = False,
    accept_lines: "Collection[str]" = (),
) -> list[Finding]:
    """Every write to a re-exported ALL_CAPS name through a sibling facade under *root*, sorted by path and line.

    *flag_unbound* also reports a write of a name the sibling does not bind at its top level at all. A line holding one of *accept_lines* (a consumer's own suppression comment) is accepted.
    """
    found: "list[Finding]" = run_check(
        _find_check(
            root,
            skip_dir_names=skip_dir_names,
            include_tests=include_tests,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
            flag_unbound=flag_unbound,
            accept_lines=accept_lines,
        )
    )
    return found


def _assert_check(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    flag_unbound: bool = False,
    accept_lines: "Collection[str]" = (),
) -> FileCheck:
    def report(found: "list[Finding]") -> None:
        if found:
            raise AssertionError(f"{len(found)} {RULE} finding(s):\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(
        root,
        skip_dir_names=skip_dir_names,
        include_tests=include_tests,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
        flag_unbound=flag_unbound,
        accept_lines=accept_lines,
    ).then(report)


@checked_per_file(_assert_check)
def assert_global_write_via_reexport_alias(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    flag_unbound: bool = False,
    accept_lines: "Collection[str]" = (),
) -> None:
    """Fail on any write to a re-exported global through a facade alias."""
    run_check(
        _assert_check(
            root,
            skip_dir_names=skip_dir_names,
            include_tests=include_tests,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
            flag_unbound=flag_unbound,
            accept_lines=accept_lines,
        )
    )
