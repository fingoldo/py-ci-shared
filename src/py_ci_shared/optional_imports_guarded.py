"""A module-level import of a package that is only an optional extra must be guarded, or ``import package`` breaks.

``pip install mypkg`` installs ``[project.dependencies]`` and nothing else; every other library lives in an extra
(``pip install mypkg[db]``). A module that does ``import zstandard`` at the top of the file, where ``zstandard`` is only
in the ``db`` extra, makes every importer of that module fail with a bare ``ModuleNotFoundError: No module named
'zstandard'`` for a user who did not ask for the extra, even when the code path in use never touches it. In the shipped
case ``zstandard`` (``db`` extra), ``catboost`` and ``lightgbm`` (``boosting``) and ``properscoring`` (``calibration``)
were imported at module level in modules the base package imports, so ``import mlframe.training`` failed on a core-only
install while the full-extras CI passed::

    import zstandard                      # <- reported: only in the `db` extra

    try:
        import catboost
    except ImportError:                   # accepted: guarded
        catboost = None

    def load():
        import zstandard                  # accepted: lazy, runs only on the code path that needs it

A module-level import (also inside ``if``/``with``/class bodies, which run at import) of a third-party top-level package
is accepted when any of these holds:

* its distribution is in ``[project.dependencies]`` (environment markers included);
* it sits in a ``try`` whose handlers catch ``ImportError``/``ModuleNotFoundError`` (or ``Exception``, ``BaseException``,
  a bare ``except``), or under ``with contextlib.suppress(ImportError)``;
* it does not run where only ``[project.dependencies]`` is installed: under ``if TYPE_CHECKING:``, under ``if <flag>:`` where
  ``<flag>`` tells that an optional package is there (``_HAS_CATBOOST``, set in a ``try``, by ``find_spec`` or by a function, in
  this file or in another one of the project), behind ``pytest.importorskip``, or in the handler of an import that a core
  dependency serves. A flag for a core dependency is always true, so an import behind it does run;
* it is inside a function body (lazy by construction) or under ``if __name__ == "__main__":``;
* a line of the statement carries ``# optional-import-ok: <reason>``;
* the module's path contains an ``ignore`` fragment (``_benchmarks``, ``_vendored``, ``benchmarks`` and ``profiling`` by
  default: scripts and vendored code nobody imports), or an ``extra_namespaces`` fragment that lists the import name
  (``{"training/neural": ["torch", "lightning"]}``: a subpackage that IS an extra's implementation).

The distribution of an import name comes from ``name_map`` (``{"sklearn": "scikit-learn"}``), the built-in table of the
usual mismatches (``yaml`` -> ``pyyaml``, ``PIL`` -> ``pillow``), the normalised import name, and last the metadata of the
declared distributions installed in the running interpreter. An import whose distribution is declared nowhere in
``pyproject.toml`` (not a dependency, not in any extra) is reported too, as undeclared, unless ``flag_undeclared=False``;
list its distribution in ``name_map`` when the project gets it transitively (``{"llvmlite": "numba"}``). A sibling file next
to the importing one (a script run as ``python dir/script.py``) is first-party. A folder without an ``__init__.py`` is not,
when it is called like the import of a declared distribution (``docker/`` with the Dockerfile): Python prefers the package.

By default every module under the packages is judged. ``reachable_from=["mypkg"]`` narrows that to the modules that
``import mypkg`` pulls in through module-level first-party imports: the files a core-only user actually loads, which is where
a bare extra import breaks them, while a subpackage dedicated to an extra (``mypkg.llm`` importing ``httpx``) that nothing in
the base import reaches is left alone.

``root`` is the repo root (its ``pyproject.toml`` is read, or the one named by ``pyproject``, which must be named
``pyproject.toml``). ``packages`` names the package directories to scan, relative to ``root``; by default each ``src/<pkg>``
and each top-level directory with an ``__init__.py`` other than tests, docs, scripts and the like.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Baseline, CorpusError, Finding, ParsedFile, ScanResult, UnparsedFilesError
from ._core.source import resolve_cached
from ._core.gate_contract import check_scan
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.shared_helpers import normalize_distribution_name as norm
from ._import_graph import Declared, Loader, ModuleIndex, Needed, Sources, packed_loads, read_declared
from ._import_names import distributions, installed_top_levels

__all__ = [
    "DEFAULT_IGNORE",
    "RULE",
    "assert_optional_imports_guarded",
    "find_unguarded_optional_imports",
]

RULE = "optional-import-unguarded"
DEFAULT_IGNORE = ("/_benchmarks/", "/benchmarks/", "/profiling/", "/_vendored/")
_NOT_PACKAGES = frozenset(
    {"tests", "test", "testing", "docs", "doc", "scripts", "script", "examples", "example", "benchmarks", "build", "dist", "tools", "notebooks", "node_modules"}
)


def _package_dirs(root: Path, packages: Optional[Sequence[Union[str, Path]]]) -> list[Path]:
    if packages is not None:
        return [Path(p) if Path(p).is_absolute() else root / p for p in packages]
    found: list[Path] = []
    for base in (root / "src", root):
        if base.is_dir():
            found.extend(
                sorted(
                    child
                    for child in base.iterdir()
                    if child.is_dir() and (child / "__init__.py").is_file() and not child.name.startswith((".", "_")) and child.name not in _NOT_PACKAGES
                )
            )
    return found


def _candidates(module: str, declared: Declared, table: Mapping[str, Any]) -> list[str]:
    """The distributions that can provide *module*; the metadata of this interpreter is asked last, for a declared one that is called otherwise."""
    found = distributions(module, table, declared.known)
    top = module.partition(".")[0]
    if found == [norm(top)] and found[0] not in declared.known:
        found += [name for name in installed_top_levels(declared.known).get(top, ()) if name not in found]
    return found


def _reachable(base: Path, loader: Loader, modules: Sequence[str]) -> frozenset[Path]:
    """The files that importing each of *modules* loads through module-level first-party imports."""
    starts: list[Path] = []
    for dotted in modules:
        files = loader.index.resolve(dotted)
        if not files:
            raise CorpusError(f"reachable_from names {dotted!r}, which is not a module under {base}")
        starts.extend(files)
    return frozenset(loader.load(starts).parents)


def _find_check(
    root: Union[str, Path],
    *,
    packages: Optional[Sequence[Union[str, Path]]] = None,
    pyproject: Optional[Union[str, Path]] = None,
    name_map: Optional[Mapping[str, Any]] = None,
    ignore: Iterable[str] = DEFAULT_IGNORE,
    extra_namespaces: Optional[Mapping[str, Iterable[str]]] = None,
    reachable_from: Optional[Sequence[str]] = None,
    flag_undeclared: bool = True,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    base = Path(root)
    toml = Path(pyproject) if pyproject is not None else base / "pyproject.toml"
    declared = read_declared(base, toml)
    pkgs = _package_dirs(base, packages)
    if not pkgs:
        raise CorpusError(f"no package directory found under {base} (looked for src/<pkg> and top-level directories with __init__.py); pass packages=")
    skipped = tuple(ignore)
    table = dict(name_map or {})
    namespaces = {fragment: frozenset(names) for fragment, names in (extra_namespaces or {}).items()}
    unread: list[str] = []
    taken: "dict[Path, bytes]" = {}

    def visit(parsed: ParsedFile) -> None:
        path = resolve_cached(parsed.path)
        loads = packed_loads(path, parsed.source, parsed.tree)
        if loads is not None:
            taken[path] = loads

    def finish(scan: ScanResult) -> list[Finding]:
        check_scan(scan, min_files=min_files, allow_unparsed=allow_unparsed)
        loader, sources = _core_only(base, pkgs, declared, table, unread)
        for path, loads in taken.items():
            sources.seed(path, loads)
        reached = _reachable(base, loader, reachable_from) if reachable_from is not None else None
        findings: list[Finding] = []
        for parsed in scan.files:
            path = resolve_cached(parsed.path)
            if any(fragment in f"/{parsed.rel}" for fragment in skipped) or (reached is not None and path not in reached):
                continue
            allowed = frozenset({declared.project.replace("-", "_")}).union(*(names for fragment, names in namespaces.items() if fragment in parsed.rel))
            needs = [need for need in loader.steps(path)[0] if need.module.partition(".")[0] not in allowed]
            findings.extend(_module_findings(parsed.rel, needs, declared, table, flag_undeclared))
        if unread and not allow_unparsed:
            raise UnparsedFilesError(f"{len(unread)} file(s) that the packages load could not be read:\n  " + "\n  ".join(unread))
        return sorted(findings, key=lambda f: (f.path, f.line, f.message))

    return FileCheck(pkgs, visit, finish, rel_root=base, min_files=min_files, use_git=use_git, keep_files=True)


@checked_per_file(_find_check)
def find_unguarded_optional_imports(
    root: Union[str, Path],
    *,
    packages: Optional[Sequence[Union[str, Path]]] = None,
    pyproject: Optional[Union[str, Path]] = None,
    name_map: Optional[Mapping[str, Any]] = None,
    ignore: Iterable[str] = DEFAULT_IGNORE,
    extra_namespaces: Optional[Mapping[str, Iterable[str]]] = None,
    reachable_from: Optional[Sequence[str]] = None,
    flag_undeclared: bool = True,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every module-level import of a non-core third-party package that no guard covers, sorted by path and line.

    Raises ``CorpusError`` when no package directory is found, ``EmptyScanError`` below *min_files* parsed modules and
    ``UnparsedFilesError`` for a module (or the pyproject) that cannot be read, unless *allow_unparsed* for the modules.
    """
    return run_check(
        _find_check(
            root,
            packages=packages,
            pyproject=pyproject,
            name_map=name_map,
            ignore=ignore,
            extra_namespaces=extra_namespaces,
            reachable_from=reachable_from,
            flag_undeclared=flag_undeclared,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )


def _core_only(base: Path, pkgs: Sequence[Path], declared: Declared, table: Mapping[str, Any], unread: list[str]) -> tuple[Loader, Sources]:
    """Loads the modules of the project where only its core dependencies are installed, on any Python and system."""

    def is_core(module: str) -> bool:
        return any(name in declared.core for name in _candidates(module, declared, table))

    def is_declared(top: str) -> bool:
        return any(name in declared.known for name in distributions(top, table, declared.known))

    index = ModuleIndex([base, base / "src", *(p.parent for p in pkgs)], is_declared)
    sources = Sources(index, lambda path, exc: unread.append(f"{path}: {exc.kind}: {exc.message}"))
    return Loader(sources, index, is_core, exact=False), sources


def _module_findings(rel: str, needs: Sequence[Needed], declared: Declared, table: Mapping[str, Any], flag_undeclared: bool) -> list[Finding]:
    out: list[Finding] = []
    for need in needs:
        candidates = _candidates(need.module, declared, table)
        if any(c in declared.core for c in candidates):
            continue
        in_extras = [c for c in candidates if c in declared.every_extra]
        if in_extras:
            extras = ", ".join(repr(e) for e in declared.extras_of(in_extras[0]))
            why = f"distribution {in_extras[0]!r} is only in the {extras} extra"
        elif flag_undeclared:
            why = f"distribution {candidates[0]!r} is declared nowhere in pyproject.toml"
        else:
            continue
        message = (
            f"module-level import of {need.module.partition('.')[0]!r}: {why}, so importing this module fails with ModuleNotFoundError for a user who did not "
            "install it. Import it inside the function that needs it, guard it with try/except ImportError, or mark the line "
            "`# optional-import-ok: <reason>`"
        )
        out.append(Finding(rel, need.line, RULE, message))
    return out


def _assert_check(
    root: Union[str, Path],
    *,
    packages: Optional[Sequence[Union[str, Path]]] = None,
    pyproject: Optional[Union[str, Path]] = None,
    name_map: Optional[Mapping[str, Any]] = None,
    ignore: Iterable[str] = DEFAULT_IGNORE,
    extra_namespaces: Optional[Mapping[str, Iterable[str]]] = None,
    reachable_from: Optional[Sequence[str]] = None,
    flag_undeclared: bool = True,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: list[Finding]) -> None:
        guidance = "import it lazily, guard it with try/except ImportError, or mark the line `# optional-import-ok: <reason>`"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="optional_imports_guarded", refresh_command="PY_CI_SHARED_REFRESH=optional_imports_guarded")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(
                f"{len(found)} module-level import(s) of an optional package without a guard; {guidance}:\n  " + "\n  ".join(f.render() for f in found)
            )

    return _find_check(
        root,
        packages=packages,
        pyproject=pyproject,
        name_map=name_map,
        ignore=ignore,
        extra_namespaces=extra_namespaces,
        reachable_from=reachable_from,
        flag_undeclared=flag_undeclared,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    ).then(report)


@checked_per_file(_assert_check)
def assert_optional_imports_guarded(
    root: Union[str, Path],
    *,
    packages: Optional[Sequence[Union[str, Path]]] = None,
    pyproject: Optional[Union[str, Path]] = None,
    name_map: Optional[Mapping[str, Any]] = None,
    ignore: Iterable[str] = DEFAULT_IGNORE,
    extra_namespaces: Optional[Mapping[str, Iterable[str]]] = None,
    reachable_from: Optional[Sequence[str]] = None,
    flag_undeclared: bool = True,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any unguarded module-level optional import, or with *baseline_path* on any the baseline does not accept."""
    run_check(
        _assert_check(
            root,
            packages=packages,
            pyproject=pyproject,
            name_map=name_map,
            ignore=ignore,
            extra_namespaces=extra_namespaces,
            reachable_from=reachable_from,
            flag_undeclared=flag_undeclared,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
