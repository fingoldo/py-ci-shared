"""No import reaches into another distribution's private vendored copy of a third package.

``from joblib.externals import cloudpickle`` worked until joblib 1.6.0 stopped vendoring cloudpickle; 35 tests of
mlframe's sklearn-matrix job then failed at import (mlframe 7a8fd1d15). deptry and the declared-dependency checks
cannot see it, because ``joblib`` IS declared: what the code really depends on is ``cloudpickle``, through a path
joblib never promised to keep.

Flagged: ``import``/``from`` of a module path whose second or later segment is a vendoring directory
(``externals``, ``_externals``, ``_vendor``, ``vendor``, ``_vendored``, ``vendored``, ``extern``), plus the
vendoring paths that do not use such a name (``requests.packages``), and ``importlib.import_module``/
``__import__`` of the same with a literal argument. The repo's OWN vendored code is not foreign:
a path whose top-level package is first-party (a package directory at the repo root or under ``src/``, or one named
in *first_party*) is not reported, and neither is a relative import.

Accepted without a marker: the standard fallback that prefers the standalone package, i.e. the vendored import
inside an ``except ImportError`` handler whose ``try`` body imports the standalone module of the same name::

    try:
        import cloudpickle
    except ImportError:
        from joblib.externals import cloudpickle

Any other line stays only with ``# vendored-ok: <reason>``. The fix the gate asks for: import the standalone
distribution and declare it.

Usage::

    from py_ci_shared.vendored_internal_imports import assert_no_vendored_internal_imports

    def test_no_vendored_internal_imports():
        assert_no_vendored_internal_imports(REPO, baseline_path=REPO / "baselines/vendored_internal_imports.json")
"""

from __future__ import annotations

import ast
from ._core.ast_try import TRY_NODES
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ImportAliases, ParsedFile, ScanResult
from ._core import walk as shared_walk
from ._core.markers import has_marker, own_lines
from ._gate_report import report, skip_set
from ._core.vocabulary import IMPORT_ERRORS
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.node_index import nodes_of
from ._gate_report import tree_check

__all__ = ["MARKER", "REFRESH_FLAG", "RULE", "VENDOR_SEGMENTS", "assert_no_vendored_internal_imports", "find_vendored_internal_imports", "vendored_part"]

RULE = "vendored-internal-import"
REFRESH_FLAG = "--refresh-vendored-internal-imports-baseline"
MARKER = "vendored-ok"

#: A module path segment (after the first) that names a directory holding a private copy of another distribution.
VENDOR_SEGMENTS = frozenset({"externals", "_externals", "_vendor", "vendor", "_vendored", "vendored", "extern"})
#: Vendoring paths whose directory is not named like one of :data:`VENDOR_SEGMENTS`.
_VENDOR_PREFIXES = ("requests.packages", "urllib3.packages")
_VENDOR_WORDS = VENDOR_SEGMENTS | {"packages"}  # a finding names one of them
_IMPORT_ERRORS = IMPORT_ERRORS


def vendored_part(module: str) -> Optional[tuple[str, str]]:
    """``(vendoring package path, standalone name)`` when *module* reaches into a vendored copy, else None.

    ``joblib.externals.loky.backend`` -> ``("joblib.externals", "loky")``; ``joblib.externals`` alone -> the standalone name
    is empty (the imported names are the vendored modules)."""
    parts = module.split(".")
    for prefix in _VENDOR_PREFIXES:
        if module == prefix or module.startswith(prefix + "."):
            rest = module[len(prefix) + 1 :]
            return prefix, rest.split(".", 1)[0] if rest else ""
    for i, part in enumerate(parts[1:], start=1):
        if part in VENDOR_SEGMENTS:
            return ".".join(parts[: i + 1]), parts[i + 1] if i + 1 < len(parts) else ""
    return None


def _first_party(root: Path, extra: Iterable[str]) -> frozenset[str]:
    """Top-level package names the repo itself ships: directories with an ``__init__.py`` at the root or under ``src/``."""
    names = set(extra)
    for base in (root, root / "src"):
        if base.is_dir():
            names.update(p.parent.name for p in base.glob("*/__init__.py"))
    return frozenset(names)


def _handler_fallbacks(tree: ast.Module) -> dict[int, set[str]]:
    """``{id(import node): standalone names imported by the enclosing try body}`` for imports inside an ImportError handler."""
    out: dict[int, set[str]] = {}
    for node in nodes_of(tree, *TRY_NODES):
        tried = _imported_modules(node.body)
        for handler in node.handlers:
            if _catches_import_error(handler):
                for sub in (s for stmt in handler.body for s in shared_walk(stmt)):
                    if isinstance(sub, (ast.Import, ast.ImportFrom)):
                        out.setdefault(id(sub), set()).update(tried)
    return out


def _imported_modules(body: list[ast.stmt]) -> set[str]:
    """Modules the statements import absolutely (``import x`` -> ``x``, ``from x import y`` -> ``x``)."""
    out: set[str] = set()
    for sub in (s for stmt in body for s in shared_walk(stmt)):
        if isinstance(sub, ast.Import):
            out.update(a.name for a in sub.names)
        elif isinstance(sub, ast.ImportFrom) and sub.level == 0 and sub.module:
            out.add(sub.module)
    return out


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    caught = handler.type
    types = caught.elts if isinstance(caught, ast.Tuple) else [caught] if caught is not None else []
    return any(isinstance(t, ast.Name) and t.id in _IMPORT_ERRORS for t in types)


def _imports(tree: ast.Module) -> list[tuple[ast.AST, int, str, list[str]]]:
    """``(node, line, module path, standalone candidates)`` for every absolute import (or literal dynamic import)."""
    aliases = ImportAliases.from_tree(tree)
    out: list[tuple[ast.AST, int, str, list[str]]] = []
    for node in nodes_of(tree, ast.Import, ast.ImportFrom, ast.Call):
        if isinstance(node, ast.Import):
            out += [(node, node.lineno, a.name, []) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out.append((node, node.lineno, node.module, [a.name for a in node.names]))
        elif isinstance(node, ast.Call) and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and aliases.qualified_name(node.func) in ("importlib.import_module", "__import__"):
                out.append((node, node.lineno, arg.value, []))
    return out


def _file_findings(parsed: ParsedFile, first_party: frozenset[str]) -> list[Finding]:
    if _VENDOR_WORDS.isdisjoint(parsed.words):
        return []
    lines = parsed.lines
    fallbacks = _handler_fallbacks(parsed.tree)
    out: list[Finding] = []
    for node, line, module, names in _imports(parsed.tree):
        hit = vendored_part(module)
        if hit is None or module.split(".", 1)[0] in first_party or has_marker(lines, MARKER, *own_lines(node)):
            continue
        vendor, standalone = hit
        standalone_names = [standalone] if standalone else names
        if standalone_names and all(n in fallbacks.get(id(node), set()) for n in standalone_names):
            continue  # the vendored copy is the fallback of a standalone import
        shown = ", ".join(standalone_names) or "the vendored package"
        out.append(
            Finding(
                parsed.rel,
                line,
                RULE,
                f"imports `{module}`, a private copy vendored inside `{vendor}`: import the standalone distribution ({shown}) and declare it",
            )
        )
    return out


def _collect_check(
    root: Union[str, Path], *, first_party: Iterable[str], skip_dir_names: Iterable[str], include_tests: bool, use_git: Optional[bool]
) -> FileCheck:
    own = _first_party(Path(root), first_party)
    findings: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        findings.extend(_file_findings(parsed, own))

    def finish(scan: ScanResult) -> "tuple[list[Finding], ScanResult]":
        return sorted(findings, key=lambda f: (f.path, f.line)), scan

    return tree_check(root, visit, finish, skip=skip_set(skip_dir_names, include_tests=include_tests), use_git=use_git)


def _find_check(
    root: Union[str, Path],
    *,
    first_party: Iterable[str] = (),
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = True,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def verdict(result: "tuple[list[Finding], ScanResult]") -> "list[Finding]":
        findings, scan = result
        return findings + scan.unparsed_findings()

    return _collect_check(root, first_party=first_party, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git).then(verdict)


def find_vendored_internal_imports(
    root: Union[str, Path],
    *,
    first_party: Iterable[str] = (),
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = True,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every import of a foreign vendored path under *root*, plus one ``unparsed-file`` finding per unparsable file."""
    return run_check(_find_check(root, first_party=first_party, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git))


def _assert_check(
    root: Union[str, Path],
    *,
    first_party: Iterable[str] = (),
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = True,
    min_files: int = 1,
    allow_unparsed: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def verdict(result: Any) -> "None":
        findings, scan = result
        report(
            findings,
            gate="vendored-internal-imports",
            flag=REFRESH_FLAG,
            guidance=f"import the standalone package and declare it, or mark a guarded line `# {MARKER}: <reason>`",
            parsed_count=scan.parsed_count,
            problems=scan.unparsed,
            min_files=min_files,
            root=root,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
            allow_unparsed=allow_unparsed,
        )

    return _collect_check(root, first_party=first_party, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git).then(verdict)


@checked_per_file(_assert_check)
def assert_no_vendored_internal_imports(
    root: Union[str, Path],
    *,
    first_party: Iterable[str] = (),
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = True,
    min_files: int = 1,
    allow_unparsed: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on an import of a foreign vendored path (new against *baseline_path* when given), on fewer than *min_files*
    parsed files, and on an unparsable file unless *allow_unparsed*."""
    run_check(
        _assert_check(
            root,
            first_party=first_party,
            skip_dir_names=skip_dir_names,
            include_tests=include_tests,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
            use_git=use_git,
        )
    )
