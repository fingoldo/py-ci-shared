"""Flags a sensitive library imported through a sibling module, where the gates that match qualified names cannot see it.

Security and hygiene gates resolve a name through the imports of the file they read. ``from ._common import subprocess`` or
``from ._common import datetime`` gives them a local name with no way back to the library, so ``subprocess.run(shell=True)``
or a naive ``datetime.now()`` below that line passes. Import the library in the module that uses it.

Reported: a relative ``from ... import name`` whose target module binds ``name`` by importing one of ``SENSITIVE`` (directly
or through further relative re-exports). Not reported: a name the target module defines itself, a library outside ``SENSITIVE``,
and a package ``__init__.py``, whose job is to re-export. Attribute use through a module object (``_facade.os``) is not followed.

Usage in a consumer's meta test::

    from py_ci_shared.sensitive_reexports import assert_sensitive_reexports

    def test_sensitive_reexports():
        assert_sensitive_reexports("src")
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Optional, Union

from ._core import Baseline, Finding, parse_file, scan_python

__all__ = ["RULE", "SENSITIVE", "assert_sensitive_reexports", "find_sensitive_reexports"]

RULE = "sensitive-reexports"

# Libraries whose calls some gate matches by qualified name.
SENSITIVE = frozenset(
    "cloudpickle datetime dill httpx joblib marshal os pickle random requests shelve shutil socket ssl subprocess tempfile time torch urllib yaml".split()
)


def _top_level(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Statements that bind module names: the body, and the arms of top-level ``if``/``try``/``with`` blocks."""
    for node in body:
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for field in ("body", "orelse", "finalbody", "handlers"):
                yield from _top_level(getattr(node, field, []))


def _target(path: Path, level: int, module: Optional[str]) -> Optional[Path]:
    """The file a relative import of *path* names, or None when it is not a file of this tree."""
    base = path.parent
    for _ in range(level - 1):
        base = base.parent
    for part in (module or "").split("."):
        base = base / part if part else base
    for candidate in (base.with_name(base.name + ".py"), base / "__init__.py") if module else (base / "__init__.py",):
        if candidate.is_file():
            return candidate
    return None


class _Resolver:
    def __init__(self) -> None:
        self._cache: dict[Path, dict[str, str]] = {}

    def sensitive_names(self, path: Path) -> dict[str, str]:  # noqa: C901 - one branch per kind of top-level import
        """``{module name: the sensitive library it stands for}`` for the file at *path*."""
        if path in self._cache:
            return self._cache[path]
        names: dict[str, str] = {}
        self._cache[path] = names  # set before recursing: import cycles end here
        try:
            tree = parse_file(path)
        except (OSError, SyntaxError, ValueError):
            return names
        for node in _top_level(tree.body):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in SENSITIVE:
                        names[alias.asname or root] = alias.name if alias.asname else root
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").split(".")[0] in SENSITIVE:
                for alias in node.names:
                    names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.level > 0:
                target = _target(path, node.level, node.module)
                if target is not None:
                    source = self.sensitive_names(target)
                    for alias in node.names:
                        if alias.name in source:
                            names[alias.asname or alias.name] = source[alias.name]
        return names


def _findings_in(tree: ast.Module, path: Path, rel: str, resolver: _Resolver) -> list[Finding]:
    out: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level == 0:
            continue
        target = _target(path, node.level, node.module)
        if target is None:
            continue
        source = resolver.sensitive_names(target)
        out.extend(
            Finding(rel, node.lineno, RULE, f"{alias.name} is {source[alias.name]} imported through {'.' * node.level}{node.module or ''}")
            for alias in node.names
            if alias.name in source
        )
    return out


def find_sensitive_reexports(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    scan = scan_python(root, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    resolver = _Resolver()
    out: list[Finding] = []
    for parsed in scan:
        if parsed.path.name != "__init__.py":
            out.extend(_findings_in(parsed.tree, parsed.path, parsed.rel, resolver))
    return sorted(out, key=lambda f: (f.path, f.line))


def assert_sensitive_reexports(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_sensitive_reexports(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = "import the library in the module that uses it"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="sensitive_reexports", refresh_command="PY_CI_SHARED_REFRESH=sensitive_reexports")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} sensitive-reexports finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
