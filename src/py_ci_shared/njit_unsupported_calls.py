"""A call inside a compiled kernel body that one numba/torch.jit build accepts and another rejects.

``np.median`` inside an ``@njit`` function compiled on a developer machine and raised ``TypingError`` on the Linux CI
numba, cascading into dozens of failures; ``typing.cast`` is no runtime operation numba can type; ``logging`` and
``warnings.warn`` are not available in nopython mode. The defect is invisible until the kernel is first called on
the failing build. mlframe kept this as a local meta-test (``test_no_njit_unsupported_numpy_reduction``,
``test_no_cast_in_compiled_functions``); this gate shares it.

What is reported: a call, in the body of a function that ``numba.njit``/``jit``/``vectorize``/``guvectorize``/``cfunc``
or ``torch.jit.script`` compiles, as its decorator or called with it (also ``fast = njit(...)`` with ``@fast``, and an
``njit`` that falls back to another module when numba is missing), whose resolved name is in :data:`DEFAULT_UNSUPPORTED`
(``typing.cast``, ``numpy.median``, ``numpy.nanmedian``, ``warnings.warn``) or that is a method call on a logger
(``logger``/``log``/``logging``/``_logger`` receivers). Pass *extra* (``{"qualified.name": reason}``) to add repo
specific entries, or *unsupported* to replace the table (a pinned numba that supports ``np.median`` drops it).
Suppress a reviewed call with ``# njit-ok: <reason>``.

Usage in a consumer's meta test::

    from py_ci_shared.njit_unsupported_calls import assert_njit_unsupported_calls

    def test_njit_unsupported_calls():
        assert_njit_unsupported_calls("src")
"""

from __future__ import annotations

import ast
from ._core.unparse import unparse_stable
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Baseline, Finding, ImportAliases
from ._core import walk as shared_walk
from ._core.markers import has_marker, own_lines
from ._numba_compiled import compiled_functions
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = ["DEFAULT_UNSUPPORTED", "RULE", "SUPPRESSION", "assert_njit_unsupported_calls", "find_njit_unsupported_calls"]

RULE = "njit-unsupported-call"
SUPPRESSION = "# njit-ok:"

DEFAULT_UNSUPPORTED: Mapping[str, str] = {
    "typing.cast": "typing.cast is not a typed operation in nopython mode",
    "numpy.median": "np.median raised TypingError on the CI numba build",
    "numpy.nanmedian": "np.nanmedian raised TypingError on the CI numba build",
    "warnings.warn": "warnings.warn is unavailable in nopython mode",
}
_LOGGER_NAMES = frozenset({"logger", "log", "logging", "_logger", "_log", "LOGGER"})
_LOGGER_METHODS = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "log"})


def _is_logger_call(call: ast.Call) -> bool:
    func = call.func
    return isinstance(func, ast.Attribute) and func.attr in _LOGGER_METHODS and isinstance(func.value, ast.Name) and func.value.id in _LOGGER_NAMES


def _findings_in(tree: ast.Module, rel: str, aliases: ImportAliases, lines: list[str], table: Mapping[str, str]) -> list[Finding]:
    out: list[Finding] = []
    seen: set[int] = set()
    for func, _, _ in compiled_functions(tree):
        for call in (n for n in shared_walk(func) if isinstance(n, ast.Call)):
            names = aliases.qualified_names(call)
            name = next((n for n in reversed(names) if n in table), names[-1] if names else "")
            reason = table.get(name) or ("logging inside a compiled kernel is unavailable" if _is_logger_call(call) else None)
            if reason is None or call.lineno in seen:
                continue
            seen.add(call.lineno)
            if has_marker(lines, SUPPRESSION, *own_lines(call)):
                continue
            shown = name or unparse_stable(call.func)
            out.append(Finding(rel, call.lineno, RULE, f"'{shown}' inside compiled '{func.name}': {reason}"))
    return out


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    unsupported: Optional[Mapping[str, str]] = None,
    extra: Optional[Mapping[str, str]] = None,
) -> FileCheck:
    table = {**(DEFAULT_UNSUPPORTED if unsupported is None else unsupported), **(extra or {})}
    out: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        out.extend(_findings_in(parsed.tree, parsed.rel, ImportAliases.from_tree(parsed.tree), parsed.lines, table))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(out, key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_njit_unsupported_calls(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    unsupported: Optional[Mapping[str, str]] = None,
    extra: Optional[Mapping[str, str]] = None,
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, unsupported=unsupported, extra=extra))


def _assert_check(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    unsupported: Optional[Mapping[str, str]] = None,
    extra: Optional[Mapping[str, str]] = None,
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "move the call out of the compiled kernel (or replace it with a hand-written loop), or `# njit-ok: <reason>`"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="njit_unsupported_calls", refresh_command="PY_CI_SHARED_REFRESH=njit_unsupported_calls")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} njit-unsupported-call finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, unsupported=unsupported, extra=extra).then(report)


@checked_per_file(_assert_check)
def assert_njit_unsupported_calls(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    unsupported: Optional[Mapping[str, str]] = None,
    extra: Optional[Mapping[str, str]] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(
        _assert_check(
            root,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
            unsupported=unsupported,
            extra=extra,
        )
    )
