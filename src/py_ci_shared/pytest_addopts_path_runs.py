"""A hook or CI step that names test paths, and runs none of them because ``addopts`` still deselects them.

``addopts`` is prepended to EVERY pytest invocation, including a pre-commit hook or workflow step that names test files
by path. In a project whose ``addopts`` carries ``-m 'not integration'``, a hook written as
``pytest integration/test_x.py`` selects nothing: the marker expression still applies, and only a ``-m`` on the
command line replaces it. The first fix written for the shipped case (naming four never-run integration tests in a
hook) would have looked like a fix and run nothing. pytest's exit status 5 does not save it when the same command
also names other paths that do select something.

This builds on :mod:`py_ci_shared.marker_runner_coverage` (its ``runners``/``marked_tests``/``expression_selects``/
``keyword_selects``, which parse commands and evaluate ``-m``/``-k`` with pytest's grammar) and on
:func:`py_ci_shared.gate_config_honesty.gate_commands` (every pre-commit hook and workflow ``run:`` step). For each
runner, each PATH it names is checked on its own: when the path reaches at least one test and the runner's effective
``-m``/``-k`` (its own, or the one inherited from ``addopts`` unless the command resets it with ``-o addopts=``)
deselects every one of them, that is a finding. A path that reaches no test at all is left to
``ci_test_dir_reachability``.

Usage::

    from py_ci_shared.pytest_addopts_path_runs import assert_path_runs_select_tests

    def test_path_naming_runners_select_something():
        assert_path_runs_select_tests(PACKAGE_ROOT, repo_root=REPO_ROOT)
"""

from __future__ import annotations

import ast
import configparser
import posixpath
import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union

from ._core.packed import FactLog, LateDict
from ._core import Finding, SourceProblem, read_source, relative_posix
from ._gate_report import report
from .marker_runner_coverage import Runner, expression_selects, keyword_selects, runners
from .marker_runner_coverage import FileMarks, file_marks_of
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._core.documents import toml_of

__all__ = ["RULE", "REFRESH_FLAG", "read_addopts", "find_path_runs_selecting_nothing", "assert_path_runs_select_tests"]

RULE = "path-run-selects-nothing"
REFRESH_FLAG = "--refresh-addopts-path-runs-baseline"
_RESETS_ADDOPTS = re.compile(r"""(?:-o|--override-ini)[=\s]+['"]?addopts=""")
_IDENT = re.compile(r"[A-Za-z_][\w.\-\[\]]*")


def read_addopts(package_root: Union[str, Path]) -> str:
    """``addopts`` from the package's ``pyproject.toml`` (string or list), ``pytest.ini``, ``tox.ini`` or ``setup.cfg``."""

    root = Path(package_root)
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        options = toml_of(read_source(pyproject)).get("tool", {}).get("pytest", {}).get("ini_options", {})
        if "addopts" in options:
            raw = options["addopts"]
            return " ".join(raw) if isinstance(raw, list) else str(raw)
    for name, section in (("pytest.ini", "pytest"), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
        path = root / name
        if path.is_file():
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(read_source(path))
            if parser.has_option(section, "addopts"):
                return " ".join(parser.get(section, "addopts").split())
    return ""


@dataclass(frozen=True)
class _Test:
    file: str
    name: str
    markers: frozenset[str]


def _test_names(body: Sequence[ast.stmt], prefix: str = "") -> list[str]:
    out: list[str] = []
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            out.append(prefix + node.name)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            out += _test_names(node.body, f"{prefix}{node.name}::")
    return out


def _add_markers(names: "MutableMapping[tuple[str, str], set[str]]", marks: "Iterable[FileMarks]", package_root: Path, identifiers: Iterable[str]) -> None:
    wanted = frozenset(identifiers)
    for path, _, tests in marks:  # the markers of a test hold those of its module
        rel = relative_posix(path, package_root)
        for name, markers in tests:
            if not wanted.isdisjoint(markers) and (rel, name) in names:
                names[(rel, name)] |= wanted & markers


def _collect_tests_check(package_root: Path, tests_dirs: Sequence[str], identifiers: Iterable[str]) -> FileCheck:
    """The check whose ``finish`` returns ``(tests with the markers asked about, unparsed files, parsed count)``; each tests directory is a corpus of its own."""
    dirs = [package_root / d for d in tests_dirs if (package_root / d).is_dir()]
    identifiers = sorted(set(identifiers))
    names: "LateDict[tuple[str, str], set[str]]" = LateDict()
    parts: "list[tuple[FactLog[FileMarks], list[ScanResult]]]" = []

    def corpus(tests_dir: Path) -> FileCheck:
        marks: "FactLog[FileMarks]" = FactLog()
        scans: "list[ScanResult]" = []
        parts.append((marks, scans))

        def visit(f: ParsedFile) -> None:
            rel = relative_posix(f.path, package_root)
            for name in _test_names(f.tree.body):
                names[(rel, name)] = set()
            marks.append(file_marks_of(f))

        return FileCheck(tests_dir, visit, scans.append, min_files=0, patterns=("test_*.py", "*_test.py"))

    def finish(_scan: ScanResult) -> "tuple[list[_Test], list[SourceProblem], int]":
        problems: list[SourceProblem] = []
        parsed = 0
        for _marks, scans in parts:
            problems += [SourceProblem(p.path, relative_posix(p.path, package_root), p.line, p.kind, p.message) for p in scans[0].unparsed]
            parsed += scans[0].parsed_count
        # The parsed files keep their markers when another file is broken: that file is already a problem of its own, and
        # dropping every marker would report clean files as deselected (audit 2026-10-03 WF-11).
        for marks, _scans in parts:
            _add_markers(names, marks, package_root, identifiers)
        return [_Test(f, n, frozenset(m)) for (f, n), m in sorted(names.items())], problems, parsed

    corpora = tuple(corpus(tests_dir) for tests_dir in dirs)
    return FileCheck([], lambda parsed: None, finish, min_files=0, also=corpora)


class _Tests:
    """All tests by file, to find those that a path reaches without asking each of them."""

    def __init__(self, tests: Iterable[_Test]) -> None:
        self._tests = sorted(tests, key=lambda test: test.file)
        self._files = [test.file for test in self._tests]

    def reached_by(self, path: str) -> list[_Test]:
        """The tests that pytest collects for *path*: a node id, a file or a folder."""
        if path in (".", ""):
            return self._tests
        file, _, node = path.partition("::")
        found = self._tests[bisect_left(self._files, file) : bisect_right(self._files, file)]
        if "::" in path:
            return [test for test in found if test.name == node or test.name.startswith(node + "::")]
        below = self._tests[bisect_left(self._files, file + "/") : bisect_left(self._files, file + chr(ord("/") + 1))]
        return found + below


def _package_relative(path: str, cwd: str, package_rel: str) -> Optional[str]:
    """*path* as the runner names it, relative to the package root; ``None`` when it points outside the package."""
    node = ""
    if "::" in path:
        path, node = path.split("::", 1)
    full = posixpath.normpath(posixpath.join(cwd, path)) if cwd else posixpath.normpath(path)
    if cwd and package_rel:
        if full == package_rel:
            full = "."
        elif full.startswith(package_rel + "/"):
            full = full[len(package_rel) + 1 :]
        else:
            return None
    return f"{full}::{node}" if node else full


def _runners_for(commands: Mapping[str, tuple[str, str]], addopts: str) -> list[tuple[Runner, bool]]:
    """``(runner, inherits_addopts)``; a command that resets addopts (``-o addopts=``) inherits nothing."""
    out: list[tuple[Runner, bool]] = []
    for label, (command, _) in commands.items():
        reset = bool(_RESETS_ADDOPTS.search(command))
        out += [(r, not reset) for r in runners([(label, command)], addopts="" if reset else addopts)]
    return out


def _source_of(label: str) -> str:
    if label.startswith("pre-commit::"):
        return ".pre-commit-config.yaml"
    return ".github/workflows/" + label.split("::", 1)[0]


def _findings(tests: list[_Test], pairs: list[tuple[Runner, bool]], package_rel: str, addopts_expr: Optional[str]) -> list[Finding]:
    out: list[Finding] = []
    by_file = _Tests(tests)
    for runner, inherits in pairs:
        for raw in runner.paths:
            path = _package_relative(raw, runner.cwd, package_rel)
            if path is None:
                continue
            reached = by_file.reached_by(path)
            if not reached:
                continue
            try:
                selected = any(
                    expression_selects(runner.expression, t.markers) and keyword_selects(runner.keyword, [*t.file.split("/"), *t.name.split("::"), *t.markers])
                    for t in reached
                )
            except ValueError:
                continue  # an expression pytest rejects is reported by marker_runner_coverage
            if selected:
                continue
            origin = "inherited from addopts" if inherits and runner.expression == addopts_expr and addopts_expr else "its own"
            why = f"-m {runner.expression!r} ({origin})" if runner.expression else f"-k {runner.keyword!r}"
            out.append(Finding(_source_of(runner.label), 1, RULE, f"{runner.label}: `{raw}` reaches {len(reached)} test(s) and {why} deselects every one"))
    return out


def _collect_check(
    package_root: Union[str, Path],
    *,
    repo_root: Optional[Union[str, Path]],
    tests_dirs: Sequence[str],
    precommit_path: Optional[Union[str, Path]],
    workflows: Optional[Iterable[Union[str, Path]]],
    addopts: Optional[str],
    commands: Optional[Mapping[str, tuple[str, str]]],
) -> FileCheck:
    from .gate_config_honesty import gate_commands

    pkg = Path(package_root)
    repo = Path(repo_root) if repo_root is not None else pkg
    package_rel = relative_posix(pkg, repo) if pkg != repo else ""
    package_rel = "" if package_rel == "." else package_rel
    opts = read_addopts(pkg) if addopts is None else addopts
    if commands is None:
        pc = Path(precommit_path) if precommit_path is not None else repo / ".pre-commit-config.yaml"
        wfs = [Path(w) for w in workflows] if workflows is not None else sorted((repo / ".github" / "workflows").glob("*.y*ml"))
        commands = dict(gate_commands(pc if pc.is_file() else None, [], scope=package_rel or None))
        for wf in wfs:
            # A workflow whose top-level `defaults.run.working-directory` is the package names it once, outside any
            # step; every step of such a workflow runs in the package, so the whole file is in scope.
            in_scope = not package_rel or package_rel in read_source(wf)
            commands.update(gate_commands(None, [wf], scope=None if in_scope else package_rel))
    pairs = _runners_for(commands, opts)
    addopts_expr = runners([("addopts", "pytest")], addopts=opts)[0].expression if opts else None
    identifiers = {i for r, _ in pairs for e in (r.expression, r.keyword) if e for i in _IDENT.findall(e)} - {"and", "or", "not"}

    def judge(result: "tuple[list[_Test], list[SourceProblem], int]") -> "tuple[list[Finding], int, list[SourceProblem]]":
        tests, problems, parsed = result
        return sorted(_findings(tests, pairs, package_rel, addopts_expr), key=lambda f: f.message), parsed, problems

    return _collect_tests_check(pkg, tests_dirs, identifiers).then(judge)


def find_path_runs_selecting_nothing(
    package_root: Union[str, Path],
    *,
    repo_root: Optional[Union[str, Path]] = None,
    tests_dirs: Sequence[str] = ("tests",),
    precommit_path: Optional[Union[str, Path]] = None,
    workflows: Optional[Iterable[Union[str, Path]]] = None,
    addopts: Optional[str] = None,
    commands: Optional[Mapping[str, tuple[str, str]]] = None,
) -> list[Finding]:
    """Every (runner, named path) whose tests are all deselected, plus one ``unparsed-file`` finding per test file
    that could not be parsed. *commands* (``{label: (command, name)}``) replaces the pre-commit/workflow discovery;
    *addopts* replaces reading the package config. In a monorepo pass the *repo_root* holding the hooks and workflows."""
    found: "tuple[list[Finding], Any, list[SourceProblem]]" = run_check(
        _collect_check(
            package_root, repo_root=repo_root, tests_dirs=tests_dirs, precommit_path=precommit_path, workflows=workflows, addopts=addopts, commands=commands
        )
    )
    return found[0] + [p.to_finding() for p in found[2]]


def _assert_check(
    package_root: Union[str, Path],
    *,
    repo_root: Optional[Union[str, Path]] = None,
    tests_dirs: Sequence[str] = ("tests",),
    precommit_path: Optional[Union[str, Path]] = None,
    workflows: Optional[Iterable[Union[str, Path]]] = None,
    addopts: Optional[str] = None,
    commands: Optional[Mapping[str, tuple[str, str]]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
) -> FileCheck:
    def verdict(result: "tuple[list[Finding], int, list[SourceProblem]]") -> None:
        findings, parsed, problems = result
        report(
            findings,
            gate="pytest-addopts-path-runs",
            flag=REFRESH_FLAG,
            guidance="a runner that wants a deselected tier must pass its own -m (the last -m wins) as well as the paths",
            parsed_count=parsed,
            problems=[] if allow_unparsed else problems,
            min_files=min_files,
            root=package_root,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
        )

    return _collect_check(
        package_root, repo_root=repo_root, tests_dirs=tests_dirs, precommit_path=precommit_path, workflows=workflows, addopts=addopts, commands=commands
    ).then(verdict)


@checked_per_file(_assert_check)
def assert_path_runs_select_tests(
    package_root: Union[str, Path],
    *,
    repo_root: Optional[Union[str, Path]] = None,
    tests_dirs: Sequence[str] = ("tests",),
    precommit_path: Optional[Union[str, Path]] = None,
    workflows: Optional[Iterable[Union[str, Path]]] = None,
    addopts: Optional[str] = None,
    commands: Optional[Mapping[str, tuple[str, str]]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
) -> None:
    """Fail on a path-naming runner that selects none of the tests it names (new against *baseline_path* when given),
    on fewer than *min_files* parsed test files, and on any unparsable test file."""
    run_check(
        _assert_check(
            package_root,
            repo_root=repo_root,
            tests_dirs=tests_dirs,
            precommit_path=precommit_path,
            workflows=workflows,
            addopts=addopts,
            commands=commands,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
        )
    )
