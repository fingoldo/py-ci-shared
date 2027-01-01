"""A Python repository runs every module of this package, or says why not.

``adoption_matrix`` lists what a repository runs. What it leaves out stands nowhere: a new gate is then used by the one repository it was written for, and
nobody decides about it in the others. :func:`assert_python_gates_are_run_or_declined` compares the registry of the installed package with the repository. A new
module makes it fail with the name and the summary of the module, and the reader connects it or writes the reason.

A module counts as *run* when Python code imports it, when a command in Python code names it (the text ``"py_ci_shared.<module>"`` as a word of its own), when a
line of a hook configuration, a workflow or a shell script names it, or when ``[tool.py_ci_shared]`` of ``pyproject.toml`` enables it. A comment or a
docstring that mentions it runs nothing and does not count. What the pytest plugin runs by itself (:data:`RUN_BY_THE_PLUGIN`) counts as run.

Everything else is *declined*. A reason is a text, or a :class:`Declined` that names the files or the packages without which the module has nothing to say: the
day such a file or import appears, the reason is over and the gate fails. A declined module that is run after all, or that does not exist, fails too.

:func:`assert_code_audit_scanners_are_run_or_declined` asks the same about the scanners of ``py_ci_shared.code_audit``; they are declined by their name without ``scan_``.

Usage in a consumer's meta test::

    from py_ci_shared.python_gates_adopted import Declined, assert_python_gates_are_run_or_declined

    DECLINED = {
        "nginx_served_files": Declined("no nginx configuration in this repository", files=("*.conf.template", "nginx*.conf")),
        "schema_snapshot_parity": Declined("no database server", imports=("sqlalchemy", "psycopg2")),
        "adoption_matrix": "a report over all consumers, run in py-ci-shared itself",
    }

    def test_every_shared_gate_is_run_or_declined():
        assert_python_gates_are_run_or_declined(ROOT, DECLINED)
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union

from ._core import iter_files, read_source
from ._core.node_index import nodes_of
from ._core.perfile import FileCheck, checked_per_file, listed_check, run_check
from ._core.scan import ParsedFile, ScanResult
from ._core.visit_cache import facts_of_files
from .adoption_matrix import _config_modules, _precommit_modules
from .registry import GATES, GateSpec

__all__ = [
    "Declined",
    "RUN_BY_THE_PLUGIN",
    "assert_code_audit_scanners_are_run_or_declined",
    "assert_python_gates_are_run_or_declined",
    "find_undecided_python_gates",
    "find_undecided_scanners",
]

#: The pytest plugin of this package adds these to every run by itself; ``gate_rules`` reports a repository that switches the plugin off.
RUN_BY_THE_PLUGIN = frozenset({"gate_rules"})
_MIN_REASON_WORDS = 3
_PACKAGE = "py_ci_shared"
_DOTTED = re.compile(r"py_ci_shared\.([A-Za-z]\w*)(?:\.\w+)*")
_NAMED = re.compile(r"(?<!tool\.)\bpy_ci_shared[./]([A-Za-z]\w*)")
_TOOL_RUN = re.compile(r"\bpy-ci-shared\s+(?:run|refresh|tool)\s+([A-Za-z]\w*)")
_SCANNER = re.compile(r"scan_\w+")
_CONFIG_FILES = (".pre-commit-config.yaml", ".github/workflows/*.yml", ".github/workflows/*.yaml", "*.sh", ".githooks/*")


@dataclass(frozen=True)
class Declined:
    """Why a module is not run, and what would end the reason: a file that fits one of *files*, or an import of one of the top-level packages *imports*."""

    reason: str
    files: tuple[str, ...] = ()
    imports: tuple[str, ...] = ()


_Reasons = Mapping[str, Union[str, Declined]]


@dataclass(frozen=True)
class _Seen:
    """What the Python files of a repository import and name: modules and scanners of this package, and ``package -> first file that imports it``."""

    modules: frozenset[str]
    scanners: frozenset[str]
    packages: Mapping[str, str]


def _reason(entry: Union[str, Declined, None]) -> str:
    return (entry.reason if isinstance(entry, Declined) else entry or "").strip()


def _imports_of(tree: ast.Module) -> Iterator[tuple[str, list[str]]]:
    """``(module, names)`` of every absolute import of a file; an ``import a.b`` has no names."""
    for node in nodes_of(tree, ast.Import, ast.ImportFrom):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, []
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module, [alias.name for alias in node.names]


def _names_in_code(tree: ast.Module) -> Iterator[tuple[str, str]]:
    """The modules and scanners that the code of a file names outside an import: ``ca.scan_x``, ``"scan_x"``, ``[sys.executable, "-m", "py_ci_shared.x"]``."""
    for node in nodes_of(tree, ast.Attribute):
        if isinstance(node, ast.Attribute) and node.attr.startswith("scan_"):
            yield "scanner", node.attr
    for constant in nodes_of(tree, ast.Constant):
        if isinstance(constant.value, str):
            if found := _DOTTED.fullmatch(constant.value):
                yield "module", found.group(1)
            elif _SCANNER.fullmatch(constant.value):
                yield "scanner", constant.value


def _told_by(parsed: ParsedFile) -> list[tuple[str, str, str]]:
    """``(kind, name, file)`` for what one file imports and names."""
    told: set[tuple[str, str]] = set()
    for module, names in _imports_of(parsed.tree):
        top, _, rest = module.partition(".")
        told.add(("package", top))
        if top == _PACKAGE:
            told.update(("module", name) for name in ([rest.split(".")[0]] if rest else names))
            told.update(("scanner", name) for name in names if name.startswith("scan_"))
    if _PACKAGE in parsed.source:
        told.update(_names_in_code(parsed.tree))
    return [(kind, name, parsed.rel) for kind, name in sorted(told)]


def _seen(told: Iterable[tuple[str, str, str]]) -> _Seen:
    """What the facts of all files come to."""
    of_kind: dict[str, dict[str, str]] = {"module": {}, "scanner": {}, "package": {}}
    for kind, name, rel in told:
        of_kind[kind].setdefault(name, rel)
    return _Seen(frozenset(of_kind["module"]), frozenset(of_kind["scanner"]), of_kind["package"])


def _told_by_configuration(path: Path) -> "tuple[list[str], str]":
    """The modules that the file *path* names outside a comment, and its text when the hooks in it have to be looked up."""
    text = "\n".join(line.split(" #", 1)[0] for line in read_source(path).split("\n") if not line.lstrip().startswith("#"))
    return [*_NAMED.findall(text), *_TOOL_RUN.findall(text)], text if path.name == ".pre-commit-config.yaml" else ""


def _named_in_configuration(root: Path, known: frozenset[str]) -> frozenset[str]:
    """The modules that a hook, a workflow, a shell script or ``pyproject.toml`` names outside a comment."""
    named: set[str] = set()
    for names, hooks in facts_of_files(list(iter_files(root, _CONFIG_FILES)), _told_by_configuration, root):
        named.update(names)
        named.update(_precommit_modules(hooks, set(known)) if hooks else ())
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        named.update(_config_modules(pyproject))
    return frozenset(named)


def _problems_of_reasons(root: Path, declined: _Reasons, names: "frozenset[str]", used: "frozenset[str]", seen: _Seen, what: str) -> list[str]:
    """One line for each reason that has no use: of something unknown, of something that is run, or whose subject has appeared."""
    problems = []
    for name, entry in declined.items():
        if name not in names:
            problems.append(f"{name} is declined and is no {what}: remove the line")
        elif name in used:
            problems.append(f"{name} is declined and is run: remove the line")
        elif isinstance(entry, Declined):
            there = [f"{seen.packages[package]} imports {package}" for package in entry.imports if package in seen.packages]
            there += [f"{path.relative_to(root).as_posix()} is there" for path in (iter_files(root, entry.files)[:1] if entry.files else [])]
            problems.extend(f"{name} is declined ({entry.reason}), but {fact}: connect it, or write another reason" for fact in there)
    return problems


def _undecided(name: str, summary: str, declined: _Reasons) -> Optional[str]:
    """The line about something that is not run, None when a reason of at least three words declines it."""
    reason = _reason(declined.get(name))
    if len(reason.split()) >= _MIN_REASON_WORDS:
        return None
    if reason:
        return f"{name} is declined with {reason!r}, which says nothing: write the reason"
    return f"{name} is neither run nor declined: {summary}"


def _walk(root: Union[str, Path], judge: Callable[[_Seen], list[str]], min_files: int, allow_unparsed: bool, use_git: Optional[bool]) -> FileCheck:
    """A check that takes the facts of every Python file and hands them to *judge*."""

    def finish(told: list[Any], scan: ScanResult) -> list[str]:
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return judge(_seen(told))

    return listed_check(root, _told_by, finish, min_files=min_files, use_git=use_git)  # type: ignore[arg-type]  # one folder is a list of one


def _gates_check(
    repo_root: Union[str, Path],
    declined: Optional[_Reasons] = None,
    *,
    gates: Iterable[GateSpec] = GATES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    root, reasons, specs = Path(repo_root), declined or {}, list(gates)

    def finish(seen: _Seen) -> list[str]:
        names = frozenset(gate.name for gate in specs)
        used = seen.modules | _named_in_configuration(root, names) | RUN_BY_THE_PLUGIN
        lines = [_undecided(gate.name, gate.summary, reasons) for gate in specs if "python" in gate.applies_to and gate.name not in used]
        return [line for line in lines if line] + _problems_of_reasons(root, reasons, names, used, seen, "module of this package")

    return _walk(root, finish, min_files, allow_unparsed, use_git)


@checked_per_file(_gates_check)
def find_undecided_python_gates(
    repo_root: Union[str, Path],
    declined: Optional[_Reasons] = None,
    *,
    gates: Iterable[GateSpec] = GATES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[str]:
    """One line for each module that *repo_root* neither runs nor declines, and for each reason in *declined* that has no use."""
    found: list[str] = run_check(_gates_check(repo_root, declined, gates=gates, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
    return found


def _scanner_names() -> dict[str, str]:
    """``scan_x -> first line of its docstring`` for every scanner of ``code_audit``."""
    from . import code_audit

    return {name: (getattr(code_audit, name).__doc__ or "").strip().split("\n")[0] for name in dir(code_audit) if name.startswith("scan_")}


def _scanners_check(
    repo_root: Union[str, Path],
    declined: Optional[_Reasons] = None,
    *,
    scanners: Optional[Mapping[str, str]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    root, reasons = Path(repo_root), declined or {}
    known = {name[len("scan_") :]: text for name, text in (scanners or _scanner_names()).items()}

    def finish(seen: _Seen) -> list[str]:
        used = frozenset(name for name in known if f"scan_{name}" in seen.scanners)
        lines = [_undecided(name, text, reasons) for name, text in known.items() if name not in used]
        return [f"scanner {line}" for line in lines if line] + _problems_of_reasons(root, reasons, frozenset(known), used, seen, "scanner of code_audit")

    return _walk(root, finish, min_files, allow_unparsed, use_git)


@checked_per_file(_scanners_check)
def find_undecided_scanners(
    repo_root: Union[str, Path],
    declined: Optional[_Reasons] = None,
    *,
    scanners: Optional[Mapping[str, str]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[str]:
    """One line for each scanner of ``code_audit`` that is neither run nor declined, and for each reason that has no use."""
    found: list[str] = run_check(_scanners_check(repo_root, declined, scanners=scanners, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
    return found


def _report(problems: Sequence[str]) -> None:
    if problems:
        raise AssertionError(
            f"modules of py-ci-shared without a decision ({len(problems)}). Connect each in a meta test, or decline it with a reason in the list of this repository:\n  "
            + "\n  ".join(problems)
        )


def _assert_gates_check(repo_root: Union[str, Path], declined: Optional[_Reasons] = None, **options: Any) -> FileCheck:
    return _gates_check(repo_root, declined, **options).then(_report)


@checked_per_file(_assert_gates_check)
def assert_python_gates_are_run_or_declined(
    repo_root: Union[str, Path],
    declined: Optional[_Reasons] = None,
    *,
    gates: Iterable[GateSpec] = GATES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a module of this package that *repo_root* neither runs nor declines, and on a reason that has no use."""
    run_check(_assert_gates_check(repo_root, declined, gates=gates, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


def _assert_scanners_check(repo_root: Union[str, Path], declined: Optional[_Reasons] = None, **options: Any) -> FileCheck:
    return _scanners_check(repo_root, declined, **options).then(_report)


@checked_per_file(_assert_scanners_check)
def assert_code_audit_scanners_are_run_or_declined(
    repo_root: Union[str, Path],
    declined: Optional[_Reasons] = None,
    *,
    scanners: Optional[Mapping[str, str]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a scanner of ``code_audit`` that *repo_root* neither runs nor declines, and on a reason that has no use."""
    run_check(_assert_scanners_check(repo_root, declined, scanners=scanners, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
