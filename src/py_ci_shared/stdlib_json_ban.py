"""Opt-in: no module imports the standard-library ``json``; JSON goes through ``orjson`` (or a project shim over it).

stdlib ``json`` was measured 2-3x slower than ``orjson`` on a clinical knowledge-base rebuild's JSONL shape, in several
hot-path call sites nobody had flagged before profiling; the project then banned it everywhere, behind a shim with
``json``-compatible signatures. A single stray ``import json`` puts the slow parser back on a path nothing flags.

This is opt-in: a project that has adopted ``orjson`` calls it; nothing runs it by default. Flagged: ``import json``
(or ``json.decoder``, any alias), ``from json import ...`` (or ``json.*``), ``importlib.import_module("json")`` and
``__import__("json")``. A relative ``from . import json`` names the project's own module and is not flagged.

Exceptions are explicit: *allow* maps a root-relative path or glob (the shim itself, a call site that needs
``json.loads(strict=False)``, which orjson cannot do) to the reason it may import stdlib json. An entry with no reason
fails, and so does an entry that no longer matches any importing file. A line carrying ``# stdlib-json-ok`` is a
per-line opt-out.

Usage::

    from py_ci_shared.stdlib_json_ban import assert_no_stdlib_json

    def test_no_stdlib_json():
        assert_no_stdlib_json(REPO, allow={"autopsia/_json.py": "the orjson shim itself"})
"""

from __future__ import annotations

import ast
import fnmatch
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Optional, Union

from ._core.node_index import nodes_of
from ._core import Finding, ImportAliases, ParsedFile, ScanResult
from ._core.markers import has_marker
from ._core.source import spelled_out
from ._gate_report import report, skip_set, tree_check
from ._core.perfile import FileCheck, checked_per_file, run_check

__all__ = ["RULE", "REFRESH_FLAG", "find_stdlib_json_imports", "assert_no_stdlib_json"]

RULE = "stdlib-json-import"
REFRESH_FLAG = "--refresh-stdlib-json-baseline"
MARKER = "stdlib-json-ok"
_IMPORTERS = frozenset({"importlib.import_module", "__import__"})


def _is_json(module: Optional[str]) -> bool:
    return module is not None and (module == "json" or module.startswith("json."))


def _imports(tree: ast.Module) -> list[tuple[int, str]]:
    aliases = ImportAliases.from_tree(tree, scoped=True)
    out: list[tuple[int, str]] = []
    for node in nodes_of(tree, ast.Import, ast.ImportFrom, ast.Call):
        if isinstance(node, ast.Import):
            out += [(node.lineno, f"import {a.name}" + (f" as {a.asname}" if a.asname else "")) for a in node.names if _is_json(a.name)]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and _is_json(node.module):
            out.append((node.lineno, f"from {node.module} import {', '.join(a.name for a in node.names)}"))
        elif isinstance(node, ast.Call) and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and _is_json(arg.value):
                out += [(node.lineno, f"{name}({arg.value!r})") for name in aliases.qualified_names(node) if name in _IMPORTERS]
    return sorted(out)


def _allowed(rel: str, allow: Iterable[str]) -> Optional[str]:
    return next((pattern for pattern in allow if rel == pattern or fnmatch.fnmatchcase(rel, pattern)), None)


def _file_hits(parsed: ParsedFile) -> list[tuple[int, str]]:
    if "json" not in spelled_out(parsed.source):
        return []  # an import and an import_module("json") literal both spell the module's name
    lines = parsed.lines
    return [(line, text) for line, text in _imports(parsed.tree) if not has_marker(lines, MARKER, line, bare=True)]


def _collect_check(
    root: Union[str, Path], *, allow: Mapping[str, str], skip_dir_names: Iterable[str], include_tests: bool, use_git: Optional[bool]
) -> FileCheck:
    """The check whose ``finish`` returns ``(findings, scan, problems of the allow list)``."""
    findings: list[Finding] = []
    used: set[str] = set()
    patterns = tuple(allow)  # an empty mapping would look like one more thing that the visits collect in

    def visit(parsed: ParsedFile) -> None:
        hits = _file_hits(parsed)
        pattern = _allowed(parsed.rel, patterns)
        if pattern is not None and hits:
            used.add(pattern)
            return
        findings.extend(Finding(parsed.rel, line, RULE, f"imports stdlib json: `{text}`") for line, text in hits)

    def finish(scan: ScanResult) -> tuple[list[Finding], ScanResult, list[str]]:
        problems = sorted(f"allow entry {p!r} has no reason" for p, reason in allow.items() if not str(reason).strip())
        problems += sorted(f"allow entry {p!r} no longer matches a file that imports stdlib json; remove it" for p in allow if p not in used)
        return sorted(findings, key=lambda f: (f.path, f.line)), scan, problems

    return tree_check(root, visit, finish, skip=skip_set(skip_dir_names, include_tests=include_tests), use_git=use_git)


def find_stdlib_json_imports(
    root: Union[str, Path],
    *,
    allow: Optional[Mapping[str, str]] = None,
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = True,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every stdlib ``json`` import under *root* outside *allow*, plus one ``unparsed-file`` finding per unparsable file."""
    found: "tuple[list[Finding], ScanResult, Any]" = run_check(_collect_check(root, allow=allow or {}, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git))
    return found[0] + found[1].unparsed_findings()


def _assert_check(
    root: Union[str, Path],
    *,
    allow: Optional[Mapping[str, str]] = None,
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = True,
    min_files: int = 1,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
    allow_unparsed: bool = False,
) -> FileCheck:
    import pytest

    def verdict(result: "tuple[list[Finding], ScanResult, list[str]]") -> None:
        findings, scan, problems = result
        if problems:
            pytest.fail("stdlib-json-ban:\n    " + "\n    ".join(problems), pytrace=False)
        report(
            findings,
            gate="stdlib-json-ban",
            flag=REFRESH_FLAG,
            guidance="use orjson (or the project's orjson-backed shim) instead of stdlib json; accept an import with `# stdlib-json-ok: <reason>`",
            parsed_count=scan.parsed_count,
            problems=scan.unparsed,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            root=root,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
        )

    return _collect_check(root, allow=allow or {}, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git).then(verdict)


@checked_per_file(_assert_check)
def assert_no_stdlib_json(
    root: Union[str, Path],
    *,
    allow: Optional[Mapping[str, str]] = None,
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = True,
    min_files: int = 1,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
    allow_unparsed: bool = False,
) -> None:
    """Fail on a stdlib ``json`` import (new against *baseline_path* when given), on an *allow* entry without a reason
    or matching nothing, on fewer than *min_files* parsed files, and on any unparsable file."""
    run_check(
        _assert_check(
            root,
            allow=allow,
            skip_dir_names=skip_dir_names,
            include_tests=include_tests,
            min_files=min_files,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
            use_git=use_git,
            allow_unparsed=allow_unparsed,
        )
    )
