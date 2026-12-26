"""``value or fallback`` on a setting whose falsy values are meaningful: ``max_tokens=0``, ``timeout=0``, ``seed=0``.

``or`` treats every falsy value as "not given". For most names that is fine; for a declared list of settings it is not:
``0`` is a real seed, ``0`` or ``-1`` a real ``n_jobs``, and for ``max_tokens`` the value ``0`` is the sentinel meaning
"the model's full ceiling". pyutilz's derived request timeout read the size as ``body.get("max_tokens") or
body.get("max_completion_tokens") or 0``, so the recommended way to ask for the full budget also switched the
size-derived timeout off, and a long generation died at the 240 s name default while the model was still working.

The rule is scoped by NAME, not by shape (``optional_truthiness`` covers annotated parameters; pyutilz's
``default_via_or`` covers the general shape with heuristics): an operand of ``or`` that reads a declared setting --
``x.max_tokens``, ``cfg["seed"]``, ``d.get("timeout")``, ``getattr(o, "limit", ...)``, or a bare name -- is reported
unless every operand after it is a falsy constant (``x.seed or 0`` maps 0 to 0, so it changes nothing). A line
carrying ``# falsy-ok: <reason>`` is exempt. Fix with ``x if x is not None else fallback``.
"""

from __future__ import annotations

import ast
from ._core.unparse import unparse_stable
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional, Union

from ._core import DEFAULT_EXCLUDE, Finding, ScanResult
from ._core.node_index import walk as _fast_walk
from ._core.markers import has_marker, own_lines
from ._gate_run import enforce_findings
from ._text_ratchet import is_test_path
from ._core.vocabulary import TEST_DIR_NAMES
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile

__all__ = ["DEFAULT_SENTINEL_NAMES", "REFRESH_FLAG", "assert_no_sentinel_or_fallback", "find_sentinel_or_fallback", "sentinel_read"]

REFRESH_FLAG = "--refresh-sentinel-or-fallback-baseline"
GATE = "sentinel-or-fallback"
RULE = "sentinel-or-fallback"
#: Settings whose falsy values are values: token budgets, timeouts, seeds, worker counts, limits, sampling knobs.
DEFAULT_SENTINEL_NAMES = frozenset(
    {"max_tokens", "max_completion_tokens", "max_output_tokens", "max_new_tokens", "timeout", "seed", "random_state", "n_jobs", "limit"}
    | {"num_workers", "n_estimators", "max_depth", "learning_rate", "top_n", "min_samples"}
    | {"temperature", "top_k", "top_p", "max_retries", "retries", "max_rows", "n_samples", "offset"}
)
_DEFAULT_EXCLUDE = TEST_DIR_NAMES | {"testing"}
_MARKER = "falsy-ok"


_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_UNIT_SUFFIX = re.compile(r"_(?:s|sec|secs|seconds|ms|millis|milliseconds|minutes)$")


def _canon(name: object) -> str:
    """``maxTokens`` / ``MAX_TOKENS`` -> ``max_tokens``; ``timeout_s`` -> ``timeout``."""
    return _UNIT_SUFFIX.sub("", _CAMEL.sub("_", str(name)).lower())


def _in(name: object, names: frozenset[str]) -> bool:
    return str(name) in names or _canon(name) in names


def sentinel_read(node: ast.expr, names: frozenset[str]) -> Optional[str]:
    """The declared setting *node* reads (``x.seed``, ``d["seed"]``, ``d.get("seed")``, ``getattr(x, "seed")``, ``seed``,
    ``(seed := x.seed)``). Names match case-insensitively, as camelCase and without a unit suffix (``maxTokens``, ``timeout_s``)."""
    if isinstance(node, ast.NamedExpr):
        return sentinel_read(node.value, names) or sentinel_read(node.target, names)
    if isinstance(node, ast.Name):
        return node.id if _in(node.id, names) else None
    if isinstance(node, ast.Attribute):
        return node.attr if _in(node.attr, names) else None
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and _in(node.slice.value, names):
        return str(node.slice.value)
    if isinstance(node, ast.Call) and node.args:
        key = None
        if isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            key = node.args[0]
        elif isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2:
            key = node.args[1]
        if isinstance(key, ast.Constant) and _in(key.value, names):
            return str(key.value)
    return None


def _falsy_constant(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and not node.value


def _find_check(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    names: Iterable[str] = DEFAULT_SENTINEL_NAMES,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    use_git: Optional[bool] = None,
) -> FileCheck:
    wanted = frozenset(names)
    parts = frozenset(exclude_parts)
    skip_test_modules = bool({"tests", "test"} & parts)  # exclude_parts=() opts tests back in
    findings: list[Finding] = []

    def visit(f: ParsedFile) -> None:
        if skip_test_modules and is_test_path(f.rel):
            return  # a test module at the root is as much a test as one under tests/
        lines = f.lines
        for node in _fast_walk(f.tree):
            if isinstance(node, ast.IfExp):
                read = sentinel_read(node.test, wanted)
                if (
                    read is not None
                    and ast.dump(node.test) == ast.dump(node.body)
                    and not _falsy_constant(node.orelse)
                    and not has_marker(lines, _MARKER, *own_lines(node))
                ):
                    findings.append(Finding(f.rel, node.lineno, RULE, f"`{unparse_stable(node)}` replaces a falsy {read} (0 is a value for it)"))
                continue
            if not (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or)):
                continue
            if has_marker(lines, _MARKER, *own_lines(node)):
                continue
            for i, operand in enumerate(node.values[:-1]):
                name = sentinel_read(operand, wanted)
                rest = node.values[i + 1 :]
                if name is None or all(_falsy_constant(r) for r in rest):
                    continue
                message = f"`{unparse_stable(operand)} or {unparse_stable(rest[0])}` replaces a falsy {name} (0 is a value for it)"
                findings.append(Finding(f.rel, node.lineno, RULE, message))

    def finish(scan: ScanResult) -> "tuple[list[Finding], ScanResult]":
        findings.sort(key=lambda x: (x.path, x.line))
        return findings, scan

    return FileCheck(root, visit, finish, keep_files=True, exclude=DEFAULT_EXCLUDE | parts, use_git=use_git)


def find_sentinel_or_fallback(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    names: Iterable[str] = DEFAULT_SENTINEL_NAMES,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    use_git: Optional[bool] = None,
) -> tuple[list[Finding], ScanResult]:
    """``(findings, scan)``: one finding per ``or`` operand that reads a declared setting and can be replaced."""
    return run_check(_find_check(root, names=names, exclude_parts=exclude_parts, use_git=use_git))


def _assert_check(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    names: Iterable[str] = DEFAULT_SENTINEL_NAMES,
    baseline_path: Optional[Union[str, Path]] = None,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(result: Any) -> "None":
        findings, scan = result
        if allow_unparsed:
            scan.unparsed = []
        enforce_findings(
            findings,
            scan,
            gate=GATE,
            flag=REFRESH_FLAG,
            min_files=min_files,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
            guidance="test for absence (`x if x is not None else fallback`); mark a deliberate one `# falsy-ok: <reason>`",
        )

    return _find_check(root, names=names, exclude_parts=exclude_parts, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_no_sentinel_or_fallback(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    names: Iterable[str] = DEFAULT_SENTINEL_NAMES,
    baseline_path: Optional[Union[str, Path]] = None,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a finding not accepted by *baseline_path*. Missing baseline fails; refresh with ``REFRESH_FLAG`` or
    ``PY_CI_SHARED_REFRESH=sentinel-or-fallback``."""
    run_check(
        _assert_check(
            root,
            names=names,
            baseline_path=baseline_path,
            exclude_parts=exclude_parts,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            refresh=refresh,
            request=request,
            use_git=use_git,
        )
    )
