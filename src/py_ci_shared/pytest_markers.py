"""Shared check: every pytest marker a test suite uses is registered.

Under ``--strict-markers`` an unregistered ``@pytest.mark.<name>`` is a collection-time error; without
it the marker is a silent no-op, so ``-m "not slow"`` keeps running a test whose ``slow`` was misspelled.
Either way the fix is registration, and nothing short of a scan tells you it is missing.

Four consumer repos (production_scrapers, realtime_applications, mlframe, glossum) each carried their
own copy of this check, 99 to 175 lines, all with the same regexes and slightly different builtin sets and
parsers. This module is their union:

* registered = ``[tool.pytest.ini_options].markers`` in pyproject (an ``name(args): text`` entry
  registers ``name``, as pytest itself reads it), the ``markers`` of ``pytest.ini`` / ``tox.ini`` /
  ``setup.cfg`` (dashboard registers there, and a pyproject-only reader called both its markers
  unregistered), plus every ``config.addinivalue_line("markers", ...)``
  in any ``conftest.py`` under the tests directory, plus pytest's builtins and the common plugins';
* used = every ``pytest.mark.<name>`` in any ``.py`` under the tests directory, docstrings included,
  because a snippet in a docstring is copied into a real decorator (mlframe S27).

Usage::

    from py_ci_shared.pytest_markers import assert_markers_registered

    def test_every_used_marker_is_registered():
        assert_markers_registered(REPO_ROOT, expect_registered=("slow", "integration"))
"""

from __future__ import annotations
from ._core.node_index import nodes_of
from ._core.scan import unparsed_listing

import ast
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Union

from ._core import DEFAULT_EXCLUDE, SourceError, UnparsedFilesError, iter_files, read_source, relative_posix
from ._core.node_index import walk as _fast_walk
from ._core.shared_helpers import assigned_names
from ._core.source import spelled_out
from ._toml_compat import tomllib
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = [
    "BUILTIN_MARKERS",
    "assert_markers_registered",
    "conftest_markers",
    "conftest_registrations",
    "find_unregistered_markers",
    "ini_markers",
    "pyproject_markers",
    "registered_markers",
    "toml_markers",
    "used_markers",
]

#: Markers pytest and the plugins these repos use provide without registration.
BUILTIN_MARKERS: frozenset[str] = frozenset(
    {
        "skip",
        "skipif",
        "xfail",
        "parametrize",
        "usefixtures",
        "filterwarnings",
        "tryfirst",
        "trylast",
        "order",  # pytest-order
        "timeout",  # pytest-timeout
        "asyncio",  # pytest-asyncio
        "xdist_group",  # pytest-xdist loadgroup
    }
)

_MARK_RE = re.compile(r"pytest\.mark\.([A-Za-z_][A-Za-z0-9_]*)")


def _marker_name(entry: str) -> str:
    """``"name(arg): text"`` -> ``"name"``; pytest matches the bare name before ``(`` or ``:``."""
    return entry.split(":", 1)[0].split("(", 1)[0].strip()


def _names(raw: object) -> set[str]:
    entries = raw.splitlines() if isinstance(raw, str) else raw if isinstance(raw, list) else []
    return {name for entry in entries if isinstance(entry, str) and (name := _marker_name(entry))}


def pyproject_markers(pyproject: Path) -> set[str]:
    """Marker names registered in ``[tool.pytest.ini_options].markers`` or pytest 9's native ``[tool.pytest].markers``;
    empty if the file is absent."""
    if not pyproject.is_file():
        return set()
    data = tomllib.loads(read_source(pyproject))
    table = data.get("tool", {}).get("pytest", {})
    return _names(table.get("ini_options", {}).get("markers", [])) | _names(table.get("markers", []))


def toml_markers(repo_root: Path) -> set[str]:
    """Marker names registered in pytest 9's ``pytest.toml`` / ``.pytest.toml`` (``[pytest].markers``) at *repo_root*."""
    out: set[str] = set()
    for filename in ("pytest.toml", ".pytest.toml"):
        path = repo_root / filename
        if path.is_file():
            out |= _names(tomllib.loads(read_source(path)).get("pytest", {}).get("markers", []))
    return out


#: ini files pytest reads its ``markers`` from, with the section each uses.
_INI_SECTIONS: tuple[tuple[str, str], ...] = (("pytest.ini", "pytest"), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest"))


def ini_markers(repo_root: Path) -> set[str]:
    """Marker names registered in ``pytest.ini``, ``tox.ini`` or ``setup.cfg`` at *repo_root*.

    pytest splits the ``markers`` value into lines and registers each one, continuation lines included; only a line
    whose name is an identifier can match a ``pytest.mark.<name>``, so the rest are dropped.
    """
    import configparser

    out: set[str] = set()
    for filename, section in _INI_SECTIONS:
        path = repo_root / filename
        if not path.is_file():
            continue
        text = read_source(path)
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string(text, source=str(path))
        except (configparser.DuplicateOptionError, configparser.DuplicateSectionError) as exc:
            if exc.section == section:
                raise ValueError(f"{path}: {exc}; pytest cannot load this section either") from exc
            parser = configparser.ConfigParser(interpolation=None, strict=False)  # a duplicate in another tool's section
            parser.read_string(text, source=str(path))
        except configparser.Error as exc:
            raise ValueError(f"{path} is not a readable ini file, so its pytest markers are unknown: {exc}") from exc
        if parser.has_option(section, "markers"):
            for line in parser.get(section, "markers").splitlines():
                name = _marker_name(line)
                if name.isidentifier():
                    out.add(name)
    return out


def _string_values(node: ast.AST, constants: "dict[str, list[str]]", loops: "dict[str, list[str]]") -> "list[str] | None":
    """Literal strings an ``addinivalue_line`` argument can take: a constant, a module-level string (or tuple/list
    of strings) bound to a name, the loop variable of a ``for`` over literals, or the constant head of an f-string
    / ``%`` / ``+`` expression that holds the marker name. ``None`` when it cannot be resolved."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.Name):
        return loops.get(node.id) or constants.get(node.id)
    if isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant) and isinstance(node.values[0].value, str):
        head = node.values[0].value
        return [head] if (":" in head or "(" in head) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mod, ast.Add)):
        left = _string_values(node.left, constants, loops)
        heads = [v for v in left or () if ":" in v or "(" in v]
        return heads or None
    return None


def _literal_strings(node: ast.AST) -> "list[str] | None":
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        values = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return values if len(values) == len(node.elts) else None
    return None


def conftest_registrations(tree: ast.Module) -> "tuple[set[str], list[int]]":
    """``(marker names, lines of registrations that could not be resolved)`` for one conftest module."""
    constants = _module_string_constants(tree)
    loops = _literal_loop_variables(tree, constants)
    names: set[str] = set()
    unresolved: list[int] = []
    for node in _fast_walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "addinivalue_line"):
            continue
        if len(node.args) < 2:
            continue
        found = _registered_markers(node, constants, loops)
        if found is None:
            unresolved.append(node.lineno)
        else:
            names |= found
    return names, unresolved


def _module_string_constants(tree: ast.Module) -> "dict[str, list[str]]":
    """Module-level ``NAME = <string or tuple/list/set of strings>`` bindings."""
    constants: dict[str, list[str]] = {}
    for statement in tree.body:
        for name, value in assigned_names(statement):
            values = _literal_strings(value)
            if values is not None:
                constants[name] = values
    return constants


def _literal_loop_variables(tree: ast.Module, constants: "dict[str, list[str]]") -> "dict[str, list[str]]":
    """Loop variables of ``for`` statements iterating over literal strings (or a constant naming them)."""
    loops: dict[str, list[str]] = {}
    for node in nodes_of(tree, ast.For):
        if isinstance(node.target, ast.Name):
            values = _literal_strings(node.iter)
            if values is None and isinstance(node.iter, ast.Name):
                values = constants.get(node.iter.id)
            if values is not None:
                loops[node.target.id] = values
    return loops


def _registered_markers(call: ast.Call, constants: "dict[str, list[str]]", loops: "dict[str, list[str]]") -> "set[str] | None":
    """Marker names one ``addinivalue_line`` call registers (empty when it targets another ini key);
    ``None`` when the call cannot be resolved."""
    first = _string_values(call.args[0], constants, loops)
    if first != ["markers"]:
        return None if first is None else set()
    values = _string_values(call.args[1], constants, loops)
    if values is None:
        return None
    found = {name for value in values if (name := _marker_name(value)).isidentifier()}
    return found or None


def _conftests(tests_dir: Path, repo_root: "Path | None") -> list[Path]:
    found = list(iter_files(tests_dir, ("conftest.py",), exclude=DEFAULT_EXCLUDE)) if tests_dir.is_dir() else []
    if repo_root is not None and (repo_root / "conftest.py").is_file():
        found.append(repo_root / "conftest.py")
    return sorted({p.resolve(): p for p in found}.values())


#: What one conftest.py registers: ``(names, lines of the registrations that cannot be read statically)``, or why the file could not be read.
_Registrations = Union[str, "tuple[set[str], list[int]]"]


def _conftest_check(tests_dir: Path, repo_root: "Path | None") -> FileCheck:
    """The check whose ``finish`` returns ``[(conftest, what it registers)]``."""
    conftests = _conftests(tests_dir, repo_root)
    read: "dict[Path, _Registrations]" = {}

    def visit(parsed: ParsedFile) -> None:
        read[parsed.path] = conftest_registrations(parsed.tree)

    def finish(scan: ScanResult) -> "list[tuple[Path, _Registrations]]":
        for p in scan.unparsed:
            read[p.path] = f"{p.path}:{p.line}: {p.kind}: {p.message}"
        return [(conftest, read[conftest]) for conftest in conftests]

    return FileCheck(conftests, visit, finish, min_files=0)


def _markers_of(read: "list[tuple[Path, _Registrations]]", unresolved: "list[str] | None", allow_unparsed: bool) -> set[str]:
    out: set[str] = set()
    problems: list[str] = []
    for conftest, what in read:
        if isinstance(what, str):
            problems.append(what)
            continue
        names, lines = what
        out |= names
        if unresolved is not None:
            unresolved.extend(f"{conftest}:{line}" for line in lines)
    if problems and not allow_unparsed:
        raise UnparsedFilesError(unparsed_listing(problems, consequence="so their marker registrations are unknown"))
    return out


def conftest_markers(tests_dir: Path, *, repo_root: "Path | None" = None, unresolved: "list[str] | None" = None, allow_unparsed: bool = False) -> set[str]:
    """Marker names registered through ``config.addinivalue_line("markers", ...)`` in any conftest under *tests_dir*
    (and *repo_root*'s own ``conftest.py`` when given). Registrations whose value cannot be resolved statically are
    appended to *unresolved* as ``path:line``. Raises ``UnparsedFilesError`` on an unparsable conftest unless
    *allow_unparsed* (which skips it)."""
    return _markers_of(run_check(_conftest_check(tests_dir, repo_root)), unresolved, allow_unparsed)


def used_markers(tests_dir: Path, repo_root: Path, *, exclude: Iterable[Path] = (), allow_unparsed: bool = False) -> dict[str, list[str]]:
    """``{marker: [files that name it]}`` for every ``pytest.mark.<name>`` under *tests_dir*."""
    skip = {p.resolve() for p in exclude}
    seen: dict[str, list[str]] = {}
    problems: list[str] = []
    for path in iter_files(tests_dir, ("*.py",), exclude=DEFAULT_EXCLUDE):
        if path.resolve() in skip:
            continue
        try:
            text = read_source(path)
        except SourceError as exc:
            problems.append(str(exc))
            continue
        for name in sorted(set(_MARK_RE.findall(spelled_out(text)))):
            seen.setdefault(name, []).append(relative_posix(path, repo_root))
    if problems and not allow_unparsed:
        raise UnparsedFilesError("test file(s) could not be read, so their markers are unknown:\n  " + "\n  ".join(problems))
    return seen


def _registered(repo_root: Path, read: "list[tuple[Path, _Registrations]]", *, unresolved: "list[str] | None", allow_unparsed: bool) -> set[str]:
    return pyproject_markers(repo_root / "pyproject.toml") | toml_markers(repo_root) | ini_markers(repo_root) | _markers_of(read, unresolved, allow_unparsed)


def registered_markers(repo_root: Path, *, tests_dir: "Path | None" = None, unresolved: "list[str] | None" = None, allow_unparsed: bool = False) -> set[str]:
    """Every marker the repo registers: pyproject (both tables), ``pytest.toml``, the ini files, and the conftests under
    the tests directory plus the root ``conftest.py``."""
    tests = tests_dir or repo_root / "tests"
    return _registered(repo_root, run_check(_conftest_check(tests, repo_root)), unresolved=unresolved, allow_unparsed=allow_unparsed)


def _unregistered(
    tests: Path, repo_root: Path, registered: set[str], extra_registered: Iterable[str], exclude: Iterable[Path], allow_unparsed: bool
) -> dict[str, list[str]]:
    registered = registered | BUILTIN_MARKERS | set(extra_registered)
    used = used_markers(tests, repo_root, exclude=exclude, allow_unparsed=allow_unparsed)
    return {name: files for name, files in used.items() if name not in registered}


def find_unregistered_markers(
    repo_root: Path,
    *,
    tests_dir: "Path | None" = None,
    extra_registered: Iterable[str] = (),
    exclude: Iterable[Path] = (),
    allow_unparsed: bool = False,
) -> dict[str, list[str]]:
    """Markers used under the tests directory that nothing registers, with the files naming each."""
    tests = tests_dir or repo_root / "tests"
    registered = registered_markers(repo_root, tests_dir=tests, allow_unparsed=allow_unparsed)
    return _unregistered(tests, repo_root, registered, extra_registered, exclude, allow_unparsed)


def _assert_check(
    repo_root: Path,
    *,
    tests_dir: "Path | None" = None,
    extra_registered: Iterable[str] = (),
    expect_registered: Iterable[str] = (),
    exclude: Iterable[Path] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    import pytest

    tests = tests_dir or repo_root / "tests"
    exclude = list(exclude)
    skip = {p.resolve() for p in exclude}
    scanned = len([p for p in iter_files(tests, ("*.py",), exclude=DEFAULT_EXCLUDE) if p.resolve() not in skip])
    if scanned < min_files:
        pytest.fail(f"only {scanned} test file(s) found under {tests}; expected at least {min_files}. The scan lost its subject.")

    def report(read: "list[tuple[Path, _Registrations]]") -> None:
        unresolved: list[str] = []
        registered = _registered(repo_root, read, unresolved=unresolved, allow_unparsed=allow_unparsed)
        missing = sorted(set(expect_registered) - registered)
        if missing:
            pytest.fail(f"expected registered marker(s) not found by the parser: {missing} -- pyproject or conftest moved, or the parser broke")
        every = _registered(repo_root, read, unresolved=None, allow_unparsed=allow_unparsed)
        unregistered = _unregistered(tests, repo_root, every, extra_registered, exclude, allow_unparsed)
        if unregistered:
            pytest.fail(
                "Unregistered pytest markers (an error under --strict-markers, a silent no-op without it):\n"
                + "\n".join(f"  {name}: {files[:5]}" for name, files in sorted(unregistered.items()))
                + "\nRegister them in pyproject.toml [tool.pytest.ini_options].markers or a conftest pytest_configure."
                + (
                    "\nThese addinivalue_line registrations could not be read statically and may register some of them "
                    "(use literal strings, or pass the names in extra_registered):\n  " + "\n  ".join(unresolved)
                    if unresolved
                    else ""
                )
            )

    return _conftest_check(tests, repo_root).then(report)


@checked_per_file(_assert_check)
def assert_markers_registered(
    repo_root: Path,
    *,
    tests_dir: "Path | None" = None,
    extra_registered: Iterable[str] = (),
    expect_registered: Iterable[str] = (),
    exclude: Iterable[Path] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on an unregistered marker, on a registration the parsers could not see, and on fewer than ``min_files``
    Python files under the tests directory (a scan that lost its subject).

    ``expect_registered`` names markers the caller KNOWS it registers. If the parsers miss one of them
    (a pyproject schema move, a conftest refactor), the check would otherwise report a clean tree while
    reading nothing -- each local copy guarded that with a smoke test of its own; this is that guard.
    """
    run_check(
        _assert_check(
            repo_root,
            tests_dir=tests_dir,
            extra_registered=extra_registered,
            expect_registered=expect_registered,
            exclude=exclude,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
        )
    )
