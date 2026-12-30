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
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, Optional, Union

from ._core.node_index import nodes_of
from ._core import Baseline, Finding, ParsedFile, parse_file
from ._core.folders import Listing
from ._core.perfile import collected_over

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


class _Relative(NamedTuple):
    """One ``from ..module import name as alias``."""

    line: int
    level: int
    module: str
    names: list[tuple[str, str]]  # (name, what the file calls it)


def _relative(node: ast.ImportFrom) -> _Relative:
    return _Relative(node.lineno, node.level, node.module or "", [(alias.name, alias.asname or alias.name) for alias in node.names])


@dataclass(frozen=True)
class _File:
    """What one file imports. Where a relative import leads is a question about other files, so it is asked when all of them are known."""

    path: Path
    rel: str
    bound: list[Union[_Relative, dict[str, str]]]  # in source order: a relative import, or the sensitive names bound straight from a library
    relatives: list[_Relative]  # at any depth


def _bound(tree: ast.Module) -> list[Union[_Relative, dict[str, str]]]:
    found = [_relative(node) if isinstance(node, ast.ImportFrom) and node.level > 0 else _imported(node) for node in _top_level(tree.body)]
    return [one for one in found if one]


def _file_of(parsed: ParsedFile) -> _File:
    return _File(parsed.path, parsed.rel, _bound(parsed.tree), [_relative(node) for node in nodes_of(parsed.tree, ast.ImportFrom) if node.level > 0])


def _target(path: Path, level: int, module: str, listing: Listing) -> Optional[Path]:
    """The file a relative import of *path* names, or None when it is not a file of this tree."""
    base = path.parent
    for _ in range(level - 1):
        base = base.parent
    for part in module.split("."):
        base = base / part if part else base
    for candidate in (base.with_name(base.name + ".py"), base / "__init__.py") if module else (base / "__init__.py",):
        if listing.kind(os.fspath(candidate)) == "file":
            return candidate
    return None


class _Resolver:
    def __init__(self, files: list[_File]) -> None:
        self._cache: dict[Path, dict[str, str]] = {}
        self._bound = {file.path: file.bound for file in files}
        self._listing = Listing()

    def target(self, path: Path, relative: _Relative) -> Optional[Path]:
        return _target(path, relative.level, relative.module, self._listing)

    def sensitive_names(self, path: Path) -> dict[str, str]:
        """``{module name: the sensitive library it stands for}`` for the file at *path*."""
        if path in self._cache:
            return self._cache[path]
        names: dict[str, str] = {}
        self._cache[path] = names  # set before recursing: import cycles end here
        for bound in self._bound_in(path):
            names.update(self._relayed(path, bound) if isinstance(bound, _Relative) else bound)
        return names

    def _bound_in(self, path: Path) -> list[Union[_Relative, dict[str, str]]]:
        if path not in self._bound:  # an import can lead to a file that the corpus leaves out
            try:
                self._bound[path] = _bound(parse_file(path))
            except (OSError, SyntaxError, ValueError):  # best-effort: the scan already fails the gate for a file it cannot parse
                self._bound[path] = []
        return self._bound[path]

    def _relayed(self, path: Path, relative: _Relative) -> dict[str, str]:
        """The sensitive names that a relative import takes over from its target."""
        target = self.target(path, relative)
        source = self.sensitive_names(target) if target is not None else {}
        return {local: source[name] for name, local in relative.names if name in source}


def _imported(node: ast.stmt) -> dict[str, str]:
    """The sensitive names that a statement imports straight from a library."""
    if isinstance(node, ast.Import):
        roots = [(alias, alias.name.split(".")[0]) for alias in node.names]
        return {alias.asname or root: alias.name if alias.asname else root for alias, root in roots if root in SENSITIVE}
    if isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").split(".")[0] in SENSITIVE:
        return {alias.asname or alias.name: f"{node.module}.{alias.name}" for alias in node.names}
    return {}


def _findings_in(file: _File, resolver: _Resolver) -> list[Finding]:
    out: list[Finding] = []
    for relative in file.relatives:
        target = resolver.target(file.path, relative)
        if target is None:
            continue
        source = resolver.sensitive_names(target)
        out.extend(
            Finding(file.rel, relative.line, RULE, f"{name} is {source[name]} imported through {'.' * relative.level}{relative.module}")
            for name, _ in relative.names
            if name in source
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
    files, scan = collected_over(root, lambda parsed: [_file_of(parsed)], min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    resolver = _Resolver(files)
    out = [finding for file in files if file.path.name != "__init__.py" for finding in _findings_in(file, resolver)]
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
