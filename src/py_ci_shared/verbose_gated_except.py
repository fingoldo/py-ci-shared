"""A broad ``except Exception:`` handler must not swallow the exception silently, or log it only when ``verbose`` is set.

A handler whose only log call sits under ``if verbose:`` is invisible at the library's default ``verbose=0``: every default-config caller gets the silent swallow. The pattern recurred seven times
in one audit of mlframe, and the bare-handler scanners do not see it, because the handler does contain a log call.

Flagged: an ``except Exception:`` (that exact type: bare ``except:`` and narrower types are other rules' business) that never raises and either does nothing (``pass``, ``continue``, a constant) or has no
log call outside an ``if`` whose test names something with ``verbose`` in it. An ``else`` arm of such an ``if`` that logs counts, since then every path logs. A log call is a method on a name that
looks like a logger (``logger``, ``logger_``, ``*_logger``, ``logger_*``, ``log``, ``logging``, ``warnings``, ``<obj>.logger``, ``logging.getLogger(...)``) or a call to one of *log_functions*.

Usage in a consumer's meta test::

    from py_ci_shared.verbose_gated_except import assert_no_verbose_gated_except

    def test_no_verbose_gated_except():
        assert_no_verbose_gated_except("src", baseline_path="the consumer's own baseline file")
"""

from __future__ import annotations

import ast
from collections.abc import Collection
from pathlib import Path
from typing import Optional, Union, cast

from ._core.ast_try import TRY_NODES
from ._core.node_index import nodes_of
from ._core import Baseline, Finding, walk
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from .swallowed_exceptions import is_silent_handler

__all__ = ["DEFAULT_LOG_FUNCTIONS", "RULE", "assert_no_verbose_gated_except", "find_verbose_gated_except"]

RULE = "verbose-gated-except"
DEFAULT_LOG_FUNCTIONS = ("log_throttle",)


def _names_verbose(test: ast.AST) -> bool:
    return any(
        (isinstance(sub, ast.Name) and "verbose" in sub.id.lower()) or (isinstance(sub, ast.Attribute) and "verbose" in sub.attr.lower()) for sub in walk(test)
    )


def _is_log_call(node: ast.AST, log_functions: "frozenset[str]") -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in log_functions
    if not isinstance(func, ast.Attribute):
        return False
    base = func.value
    if isinstance(base, ast.Name):
        stem = base.id.rstrip("_")
        return base.id in ("logging", "warnings", "log") or stem.endswith("logger") or stem.startswith("logger")
    if isinstance(base, ast.Attribute):
        return base.attr == "logger"
    return isinstance(base, ast.Call) and isinstance(base.func, ast.Attribute) and base.func.attr == "getLogger"


def _logs_unconditionally(stmts: "list[ast.stmt]", log_functions: "frozenset[str]") -> bool:
    """True when a statement of *stmts* logs outside every ``if`` that names ``verbose``."""
    for stmt in stmts:
        if isinstance(stmt, ast.Expr) and _is_log_call(stmt.value, log_functions):
            return True
        if isinstance(stmt, ast.If):
            blocks = [stmt.orelse] if _names_verbose(stmt.test) else [stmt.body, stmt.orelse]
        elif isinstance(stmt, TRY_NODES):
            blocks = [stmt.body, *(h.body for h in stmt.handlers)]
        else:
            body = getattr(stmt, "body", None)
            blocks = [body] if isinstance(body, list) else []
        if any(_logs_unconditionally(block, log_functions) for block in blocks):
            return True
    return False


def _is_hidden(handler: ast.ExceptHandler, log_functions: "frozenset[str]") -> bool:
    if not (isinstance(handler.type, ast.Name) and handler.type.id == "Exception"):
        return False
    if any(isinstance(sub, ast.Raise) for sub in walk(handler)):
        return False
    return is_silent_handler(handler) or not _logs_unconditionally(handler.body, log_functions)


def _file_findings(parsed: ParsedFile, log_functions: "frozenset[str]") -> "list[Finding]":
    out: "list[Finding]" = []
    for node in nodes_of(parsed.tree, *TRY_NODES):
        out.extend(
            Finding(parsed.rel, h.lineno, RULE, "`except Exception:` swallows the error silently or logs it only under `verbose`: log it unconditionally (DEBUG is enough) or re-raise")
            for h in cast("ast.Try", node).handlers
            if _is_hidden(h, log_functions)
        )
    return out


def _find_check(
    root: Union[str, Path],
    *,
    exclude_parts: "Collection[str]" = (),
    log_functions: "Collection[str]" = DEFAULT_LOG_FUNCTIONS,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    found: "list[Finding]" = []
    skipped, loggers = frozenset(exclude_parts), frozenset(log_functions)

    def visit(parsed: ParsedFile) -> None:
        if not skipped & set(parsed.rel.split("/")):
            found.extend(_file_findings(parsed, loggers))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(found, key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_verbose_gated_except(
    root: Union[str, Path],
    *,
    exclude_parts: "Collection[str]" = (),
    log_functions: "Collection[str]" = DEFAULT_LOG_FUNCTIONS,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every hidden broad handler under *root*, sorted by path and line; *exclude_parts* are path components to skip.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*).
    """
    found: "list[Finding]" = run_check(
        _find_check(root, exclude_parts=exclude_parts, log_functions=log_functions, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    )
    return found


def _assert_check(
    root: Union[str, Path],
    *,
    exclude_parts: "Collection[str]" = (),
    log_functions: "Collection[str]" = DEFAULT_LOG_FUNCTIONS,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: "list[Finding]") -> None:
        guidance = "log unconditionally (even at DEBUG) or re-raise"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="verbose_gated_except", refresh_command="PY_CI_SHARED_REFRESH=verbose_gated_except")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} broad handler(s) hide the error at the default verbosity; {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    check = _find_check(root, exclude_parts=exclude_parts, log_functions=log_functions, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    return check.then(report)


@checked_per_file(_assert_check)
def assert_no_verbose_gated_except(
    root: Union[str, Path],
    *,
    exclude_parts: "Collection[str]" = (),
    log_functions: "Collection[str]" = DEFAULT_LOG_FUNCTIONS,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any hidden broad handler, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(
        _assert_check(
            root,
            exclude_parts=exclude_parts,
            log_functions=log_functions,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
