"""A function verifies a file by path (sidecar, hash, checksum), then opens the same path again to load it: a time-of-check/time-of-use gap.

Another process can ``os.replace`` the payload between the check and the open, so the bytes that get unpickled or parsed are not the bytes that
were verified and the integrity check the code advertises protects nothing (pyutilz ``safe_load`` hashed one read and unpickled a second; fixed
by reading once, and the same shape survived in two other loaders). Read the bytes ONCE, verify those bytes, load from the same bytes
(``pickle.loads(payload)``).

Reported, per function: a call whose final name matches *verify_name_regex* (default ``verif|sidecar|checksum|check_hash``) with a path expression
(a name or dotted attribute chain) as its first argument, followed by a later call that opens that same expression: ``open``/``gzip.open``/
``np.load``/``pickle.load``-style callees named in *sink_names* given the path as first argument, or a method on the path itself
(``path.read_bytes()``, ``path.open()``). A re-binding of the path between the two calls ends the match.

A size check (a verify-style name containing ``size`` or ``length``) is not verification: it proves a length, not the bytes, so it does not
start a finding (a truncate that is only size-checked is not a TOCTOU on verified content).

Not reported: the sink receiving bytes from an earlier read (``pickle.loads(payload)``), a different path, a sink before the verify call, a verify
function that is itself the sink's only consumer, a size-only check, and a reopen whose line carries ``# reopen-ok: <reason>`` (a reason is required).

Usage::

    from py_ci_shared.verified_then_reopened import assert_verified_then_reopened

    def test_no_verified_then_reopened():
        assert_verified_then_reopened(REPO / "src")
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional, Union

from ._core.node_index import nodes_of
from ._core import Baseline, Finding, walk
from ._core.scopes import functions_around, scope_nodes
from ._core.markers import has_marker, own_lines
from ._core.shared_helpers import final_name as _final
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._core.source import text_lines

__all__ = ["DEFAULT_SINK_NAMES", "DEFAULT_VERIFY_REGEX", "RULE", "assert_verified_then_reopened", "find_reopened_after_verify"]

RULE = "verified-then-reopened"
DEFAULT_VERIFY_REGEX = r"verif|sidecar|checksum|check_hash"
DEFAULT_SINK_NAMES: frozenset = frozenset({"open", "load", "read_bytes", "read_text", "read_pickle", "fromfile", "memmap", "read_csv", "read_parquet"})
_METHOD_SINKS = frozenset({"read_bytes", "read_text", "open"})
_SIZE_CHECK = re.compile(r"size|length", re.IGNORECASE)
_REOPEN_OK = "reopen-ok"


def _expr_key(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _expr_key(node.value)
        return None if base is None else f"{base}.{node.attr}"
    return None


def _pos(node: ast.AST) -> tuple:
    return (getattr(node, "lineno", 0), getattr(node, "col_offset", 0))


def _rebinds(fn: ast.AST, key: str, lo: tuple, hi: tuple) -> bool:
    for node in walk(fn):
        targets: list = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        for t in targets:
            if _expr_key(t) == key and lo < _pos(node) < hi:
                return True
    return False


def _functions(tree: ast.Module) -> Iterable:
    return [n for n in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef)]


def _own_calls(fn: ast.AST) -> list:
    """Calls in *fn* excluding nested function bodies, in source order."""
    return sorted((node for node in scope_nodes(fn) if isinstance(node, ast.Call)), key=_pos)


def _sink_path(call: ast.Call, sinks: frozenset) -> Optional[str]:
    final = _final(call.func)
    if final in sinks and call.args:
        key = _expr_key(call.args[0])
        if key is not None:
            return key
    if final in _METHOD_SINKS and isinstance(call.func, ast.Attribute):
        return _expr_key(call.func.value)
    return None


def _verifies(call: ast.Call, verify: "re.Pattern[str]") -> bool:
    """Whether *call* checks more than the size of what its first argument names."""
    name = _final(call.func) if call.args else None
    return name is not None and verify.search(name) is not None and not _SIZE_CHECK.search(name)


def _findings_in(tree: ast.Module, rel: str, verify: "re.Pattern[str]", sinks: frozenset, source: str) -> list:
    out: list = []
    verifying = [call for call in nodes_of(tree, ast.Call) if _verifies(call, verify)]
    lines = text_lines(source) if verifying else []
    for fn in functions_around(tree, verifying):
        calls = _own_calls(fn)
        for i, vcall in enumerate(calls):
            name = _final(vcall.func)
            if not _verifies(vcall, verify):
                continue
            key = _expr_key(vcall.args[0])
            if key is None:
                continue
            for later in calls[i + 1 :]:
                if later is vcall or _pos(later) <= _pos(vcall) or _sink_path(later, sinks) != key:
                    continue
                if _rebinds(fn, key, _pos(vcall), _pos(later)):
                    break
                if has_marker(lines, _REOPEN_OK, *own_lines(later)):
                    break
                out.append(
                    Finding(
                        rel,
                        later.lineno,
                        RULE,
                        f"{fn.name}: {name}({key}) verifies the path at line {vcall.lineno}, then {_final(later.func)}({key}) opens it again; "
                        "read the bytes once, verify them, and load from those bytes",
                    )
                )
                break
    return out


def _find_check(
    root: Union[str, Path],
    *,
    verify_name_regex: str = DEFAULT_VERIFY_REGEX,
    sink_names: Iterable[str] = DEFAULT_SINK_NAMES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    pattern, sinks = re.compile(verify_name_regex, re.IGNORECASE), frozenset(sink_names)
    out: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        out.extend(_findings_in(parsed.tree, parsed.rel, pattern, sinks, parsed.source))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(out, key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_reopened_after_verify(
    root: Union[str, Path],
    *,
    verify_name_regex: str = DEFAULT_VERIFY_REGEX,
    sink_names: Iterable[str] = DEFAULT_SINK_NAMES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every verify-then-reopen under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(
        _find_check(root, verify_name_regex=verify_name_regex, sink_names=sink_names, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    )


def _assert_check(
    root: Union[str, Path],
    *,
    verify_name_regex: str = DEFAULT_VERIFY_REGEX,
    sink_names: Iterable[str] = DEFAULT_SINK_NAMES,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "read the bytes once, verify those bytes, and load from them; accept one with `# reopen-ok: <reason>`"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="verified_then_reopened", refresh_command="PY_CI_SHARED_REFRESH=verified_then_reopened")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} verified-then-reopened finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(
        root, verify_name_regex=verify_name_regex, sink_names=sink_names, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git
    ).then(report)


@checked_per_file(_assert_check)
def assert_verified_then_reopened(
    root: Union[str, Path],
    *,
    verify_name_regex: str = DEFAULT_VERIFY_REGEX,
    sink_names: Iterable[str] = DEFAULT_SINK_NAMES,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any verify-then-reopen, or with *baseline_path* on any the baseline does not accept."""
    run_check(
        _assert_check(
            root,
            verify_name_regex=verify_name_regex,
            sink_names=sink_names,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
