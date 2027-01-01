"""A package the tests skip on is installed by some CI job that runs pytest.

``pytest.importorskip("zstandard")`` turns a missing package into a green "skipped". When no job installs the package, the tests behind it run nowhere,
and the code they cover can break unnoticed. The pyutilz audit of 2026-12-22 found two packages in no extra, requirements file or workflow (the tests of
one of them guarded a P0 finding).

Reported, one finding per package, at its first use in a test file (``test_*.py``, ``conftest.py`` or a file under a ``tests`` directory):
``pytest.importorskip("x")``, ``importlib.util.find_spec("x")`` and a module-level ``try: import x`` that catches ``ImportError``, when no pytest run of
any workflow job installs a distribution that provides ``x``. Not reported: stdlib and first-party names, and what *allow* lists with its reason
(a platform package, an extra CI leaves out on purpose); an entry of *allow* that no finding needs is itself a finding. What a job installs is read as by
:mod:`py_ci_shared.ci_install_covers_conftest`; a job whose install forms cannot be read counts as not providing the package, and the finding says so.
What an installed distribution requires counts as installed too, as far as the interpreter that runs the gate knows it; this can only remove findings.

Usage in a consumer's meta test::

    from py_ci_shared.ci_installs_skipped_imports import assert_ci_installs_skipped_imports

    def test_every_skipped_package_is_installed_somewhere():
        assert_ci_installs_skipped_imports(REPO, allow={"wmi": "exists on Windows only and no job runs there"})
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from importlib import metadata
from pathlib import Path
from typing import Any, Optional, Union

from ._core.node_index import nodes_of
from ._core.source import resolve_cached
from ._ci_install_parts import Repo, norm, table
from ._ci_jobs import read_jobs
from ._ci_markers import is_stdlib
from ._core.ast_try import TRY_NODES
from ._core import Finding, ImportAliases, ParsedFile
from ._core.folders import Folders
from ._core.perfile import collected_over
from ._import_names import distributions
from .ci_install_covers_conftest import _installed, _pytest_runs

__all__ = ["RULE", "assert_ci_installs_skipped_imports", "find_ci_installs_skipped_imports"]

RULE = "ci-installs-skipped-imports"
_SKIPPERS = frozenset({"pytest.importorskip", "importlib.util.find_spec"})
_IMPORT_ERRORS = frozenset({"ImportError", "ModuleNotFoundError"})


def _is_test_file(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    return parts[-1] == "conftest.py" or parts[-1].startswith("test_") or "tests" in parts[:-1]


def _catches_import_error(node: ast.Try) -> bool:
    names = {sub.id for handler in node.handlers if handler.type is not None for sub in nodes_of(handler.type, ast.Name) if isinstance(sub, ast.Name)}
    return bool(names & _IMPORT_ERRORS)


def _guarded_names(tree: ast.Module, aliases: ImportAliases) -> Iterator[tuple[str, int]]:
    """``(module name, line)`` for every package this file can do without."""
    for node in nodes_of(tree, ast.Call):
        if node.args and aliases.qualified_name(node.func) in _SKIPPERS:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                yield first.value, node.lineno
    for statement in tree.body:
        if isinstance(statement, TRY_NODES) and _catches_import_error(statement):
            for inner in statement.body:
                if isinstance(inner, ast.Import):
                    yield from ((alias.name, inner.lineno) for alias in inner.names)
                elif isinstance(inner, ast.ImportFrom) and inner.module and not inner.level:
                    yield inner.module, inner.lineno


def _skipped_on(parsed: ParsedFile) -> "list[tuple[str, int, str]]":
    """``(file, line, module)`` for every package that a test file can do without."""
    if not _is_test_file(parsed.rel):
        return []
    return [(parsed.rel, line, module) for module, line in _guarded_names(parsed.tree, ImportAliases.from_tree(parsed.tree))]


def _with_requirements(dists: set[str]) -> set[str]:
    """*dists* and what they require, as far as the running interpreter has them: a job gets those too. Requirements of an extra are left out."""
    found, waiting = set(dists), list(dists)
    while waiting:
        try:
            requirements = metadata.requires(waiting.pop()) or []
        except metadata.PackageNotFoundError:
            continue
        for requirement in requirements:
            name = re.match(r"[A-Za-z0-9._-]+", requirement)
            if name and "extra ==" not in requirement and norm(name.group()) not in found:
                found.add(norm(name.group()))
                waiting.append(norm(name.group()))
    return found


def _installed_by_some_job(repo: Repo) -> tuple[set[str], list[str]]:
    """The distributions any pytest run of any job has, and the install forms that could not be read."""
    jobs, _read = read_jobs(repo)
    installed: set[str] = set()
    unread: list[str] = []
    for run in _pytest_runs(jobs):
        installed |= _installed(run).dists
        unread.extend(run.provided.unresolved)
    return _with_requirements(installed), list(dict.fromkeys(unread))


def _first_party(repo: Repo, near: Path, extra: tuple[str, ...], disk: Folders) -> set[str]:
    """Top-level names importable from the checkout for a file in *near*: that folder and every folder above it (and their ``src``), and each project's own name."""
    names = set(extra)
    for level in repo.upwards(near):
        project = table(repo.pyproject(level), "project").get("name")
        if isinstance(project, str):
            names.add(project.replace("-", "_"))
        for folder in (level, level / "src"):
            listed = disk.listed(folder)
            names.update(Path(name).stem for name in (*listed.files, *listed.folders) if not name.startswith("."))
    return names


def find_ci_installs_skipped_imports(
    root: Union[str, Path],
    *,
    allow: Optional[Mapping[str, str]] = None,
    aliases: Optional[Mapping[str, Any]] = None,
    first_party: tuple[str, ...] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every finding for the repo at *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    allowed = {name: reason for name, reason in (allow or {}).items() if str(reason).strip()}
    skipped, scan = collected_over(root, _skipped_on, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    base = Path(root)
    repo, disk = Repo(base.resolve()), Folders()
    installed, unread = _installed_by_some_job(repo)
    seen: dict[str, tuple[str, int, str]] = {}
    local: dict[Path, set[str]] = {}  # by the folder of the test file
    for rel, line, module in sorted(skipped, key=lambda item: item[0]):
        folder = resolve_cached(base / rel).parent
        if folder not in local:
            local[folder] = _first_party(repo, folder, first_party, disk)
        top = module.split(".")[0]
        if top and top not in local[folder] and not is_stdlib(top):
            seen.setdefault(top, (rel, line, module))
    out: list[Finding] = []
    needed: set[str] = set()
    for top, (rel, line, module) in seen.items():
        dists = distributions(module, dict(aliases or {}), installed)
        if any(dist in installed for dist in dists):
            continue
        if top in allowed:
            needed.add(top)
            continue
        note = f" (install forms that could not be read: {'; '.join(unread)})" if unread else ""
        message = f"the tests skip without {top!r}, and no CI job that runs pytest installs {dists[0]!r}, so what they cover is checked nowhere{note}"
        out.append(Finding(rel, line, RULE, message))
    out.extend(Finding(".", 1, RULE, f"allow lists {name!r}, but no finding needs it: remove the entry") for name in sorted(set(allowed) - needed))
    return sorted(out, key=lambda f: (f.path, f.line, f.message))


def assert_ci_installs_skipped_imports(
    root: Union[str, Path],
    *,
    allow: Optional[Mapping[str, str]] = None,
    aliases: Optional[Mapping[str, Any]] = None,
    first_party: tuple[str, ...] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any package the tests skip on that no CI job installs."""
    found = find_ci_installs_skipped_imports(
        root, allow=allow, aliases=aliases, first_party=first_party, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git
    )
    if found:
        guidance = "install the package in a job that runs pytest, or list it in allow with the reason CI leaves it out"
        raise AssertionError(f"{len(found)} {RULE} finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
