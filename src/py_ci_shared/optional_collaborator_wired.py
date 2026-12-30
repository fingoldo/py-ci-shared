"""A ``*_memo`` / ``*_cache`` / ``*_fn`` parameter with a ``None`` default that no production call site ever passes.

A performance or injection hook is added with a default and unit-tested with a value; production never passes it, so the slow default path runs
for months (a ``split_buyer_info`` memo set existed, was tested, and neither production caller handed it over). The parameter is READ, so
``unread_function_params`` stays silent; what is missing is a non-``None`` argument at the call sites.

Reported, per function: a parameter whose name matches *param_regex* (default ``(_memo|_cache|_fn)$``) with a default of ``None``, when the
function has at least one non-test call site in the scanned corpus and EVERY such call omits the parameter or passes the literal ``None``.
Calls are matched by the callee's final name (``f(...)``, ``obj.f(...)``) and bound positionally and by keyword (``self``/``cls`` skipped for a
method).

Not reported: a function with no non-test call site (``uncalled_functions`` owns that); a call using ``*args``/``**kwargs`` (unknown, counts as
wired); a function name defined more than once in the corpus (calls cannot be attributed); test files unless *include_tests*; a ``def`` line
carrying ``# unwired-ok: <reason>`` (on the line or above).

Usage::

    from py_ci_shared.optional_collaborator_wired import assert_optional_collaborator_wired

    def test_optional_collaborators_are_wired():
        assert_optional_collaborator_wired(REPO / "src")
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path
from typing import Any, Optional, Union

from ._core.packed import FactLog
from ._core.node_index import nodes_of
from ._core import Baseline, Finding
from ._core.markers import has_marker, own_lines
from ._core.shared_helpers import is_test_path as _is_test_path
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = ["RULE", "assert_optional_collaborator_wired", "find_unwired_optional_collaborators"]

RULE = "optional-collaborator-unwired"
MARKER = "unwired-ok"
DEFAULT_PARAM_REGEX = r"(_memo|_cache|_fn)$"


def _callee(func: ast.AST) -> Optional[str]:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _none_default_params(fn: Any, regex: "re.Pattern[str]", is_method: bool) -> dict:
    """``{param: positional index in a call}`` for each matching parameter whose default is the literal ``None``."""
    a = fn.args
    positional = [*a.posonlyargs, *a.args]
    defaults: dict = {}
    for arg, default in zip(positional[len(positional) - len(a.defaults) :], a.defaults):
        defaults[arg.arg] = default
    for arg, kw_default in zip(a.kwonlyargs, a.kw_defaults):
        if kw_default is not None:
            defaults[arg.arg] = kw_default
    offset = 1 if is_method and positional and positional[0].arg in {"self", "cls"} else 0
    out: dict = {}
    for name, default in defaults.items():
        if regex.search(name) and isinstance(default, ast.Constant) and default.value is None:
            index = next((i - offset for i, p in enumerate(positional) if p.arg == name), None)
            out[name] = index
    return out


#: What a call passes: ``None`` when it spreads ``*args``/``**kwargs``, else which keywords (the first of each name) and positions are not the literal None.
_Passed = Optional[tuple[tuple[tuple[str, bool], ...], tuple[bool, ...]]]


def _is_not_none(value: ast.expr) -> bool:
    return not (isinstance(value, ast.Constant) and value.value is None)


def _passed_by(call: ast.Call) -> "_Passed":
    if not call.args and not call.keywords:
        return (), ()
    if any(isinstance(a, ast.Starred) for a in call.args) or any(kw.arg is None for kw in call.keywords):
        return None
    return tuple((str(kw.arg), _is_not_none(kw.value)) for kw in call.keywords), tuple(_is_not_none(a) for a in call.args)


def _passes_value(call: "_Passed", param: str, index: Optional[int]) -> bool:
    """The call supplies a non-None value for *param* (or might: it uses ``*args``/``**kwargs``)."""
    if call is None:
        return True
    keywords, positional = call
    for name, given in keywords:
        if name == param:
            return given
    return index is not None and 0 <= index < len(positional) and positional[index]


#: One definition: ``(file, name of the function, line, {parameter: position} of its None-default collaborators, marked as deliberately unwired)``.
_Definition = tuple[str, str, int, "dict[str, Optional[int]]", bool]


def _index(
    parsed: ParsedFile, regex: "re.Pattern[str]", defs: "dict[str, list[_Definition]]", seen: "dict[_Passed, _Passed]", calls: "Counter[tuple[str, _Passed]]") -> None:
    """Add the functions and calls of one file to *defs* and *calls*, each keyed by final name. Calls that pass the same are counted, and *seen* is the one
    copy of each spelling: a repository has a few thousand of them for hundreds of thousands of calls."""
    classes = {id(m) for c in nodes_of(parsed.tree, ast.ClassDef) for m in c.body}
    lines = parsed.lines
    for node in nodes_of(parsed.tree, ast.FunctionDef, ast.AsyncFunctionDef):
        params = _none_default_params(node, regex, id(node) in classes)
        marked = bool(params) and has_marker(lines, MARKER, *own_lines(node))
        defs.setdefault(node.name, []).append((parsed.rel, node.name, node.lineno, params, marked))
    passed = [(name, _passed_by(call)) for call in nodes_of(parsed.tree, ast.Call) if (name := _callee(call.func)) is not None]
    calls.update([(name, seen.setdefault(what, what)) for name, what in passed])


def _find_check(
    root: Union[str, Path],
    *,
    param_regex: str = DEFAULT_PARAM_REGEX,
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    regex = re.compile(param_regex)
    defined: "FactLog[dict[str, list[_Definition]]]" = FactLog()
    called: "FactLog[Counter[tuple[str, _Passed]]]" = FactLog()

    def visit(parsed: ParsedFile) -> None:
        if include_tests or not _is_test_path(parsed.rel):
            defs: "dict[str, list[_Definition]]" = {}
            calls: "Counter[tuple[str, _Passed]]" = Counter()
            _index(parsed, regex, defs, {}, calls)
            defined.append(defs)
            called.append(calls)

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        defs: "dict[str, list[_Definition]]" = {}
        for of_file in defined:
            for name, entries in of_file.items():
                defs.setdefault(name, []).extend(entries)
        # the calls of a function without such a parameter say nothing
        asked = {name for name, entries in defs.items() if any(params and not marked for *_, params, marked in entries)}
        calls: "dict[str, Counter[_Passed]]" = {}
        for counted in called:
            for (name, passed), count in counted.items():
                if name in asked:
                    calls.setdefault(name, Counter())[passed] += count
        return _unwired(defs, calls)

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def _unwired(defs: "dict[str, list[_Definition]]", calls: "dict[str, Counter[_Passed]]") -> list[Finding]:
    out: list[Finding] = []
    for name, entries in defs.items():
        if len(entries) != 1:
            continue
        rel, fn_name, line, params, marked = entries[0]
        site_calls = calls.get(name)
        if not params or not site_calls or marked:
            continue
        for param, index in params.items():
            if not any(_passes_value(c, param, index) for c in site_calls):
                out.append(
                    Finding(
                        rel,
                        line,
                        RULE,
                        f"{fn_name}: parameter {param}=None is never passed a value by any of its {sum(site_calls.values())} non-test call(s); "
                        "wire it at the call site or remove it",
                    )
                )
    return sorted(out, key=lambda f: (f.path, f.line, f.message))


def find_unwired_optional_collaborators(
    root: Union[str, Path],
    *,
    param_regex: str = DEFAULT_PARAM_REGEX,
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every optional collaborator no production call passes, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(
        _find_check(root, param_regex=param_regex, include_tests=include_tests, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    )


def _assert_check(
    root: Union[str, Path],
    *,
    param_regex: str = DEFAULT_PARAM_REGEX,
    include_tests: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: "list[Finding]") -> None:
        guidance = "pass the memo/cache/hook at a production call site, or delete the parameter; accept one with `# unwired-ok: <reason>`"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="optional_collaborator_wired", refresh_command="PY_CI_SHARED_REFRESH=optional_collaborator_wired")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} optional-collaborator-unwired finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, param_regex=param_regex, include_tests=include_tests, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(
        report
    )


@checked_per_file(_assert_check)
def assert_optional_collaborator_wired(
    root: Union[str, Path],
    *,
    param_regex: str = DEFAULT_PARAM_REGEX,
    include_tests: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any unwired optional collaborator, or with *baseline_path* on any the baseline does not accept."""
    run_check(
        _assert_check(
            root,
            param_regex=param_regex,
            include_tests=include_tests,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
