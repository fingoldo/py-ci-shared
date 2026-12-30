"""A numba kernel compiled with NaN/inf-assuming ``fastmath`` whose own body produces or tests NaN/inf.

``@njit(fastmath=True)`` (or a flag set containing ``nnan``, ``ninf`` or ``fast``) lets LLVM assume no NaN and no
infinity exists. In a kernel that then asks ``np.isnan(v)`` / ``np.isfinite(v)`` / ``v != v`` or hands back
``np.nan`` as a sentinel, the optimiser may fold the test to a constant or reorder the comparison: a column of NaN
passes the finiteness guard, ``min``/``argmax`` over NaN rows are arbitrary and the result differs between numba
versions and from the numpy twin. Nothing raises; only the selection or score is wrong. mlframe fixed this by hand
in 1768521c7, ed2bdda1a and e1828f6bd.

What is reported: a function that ``njit``/``jit``/``vectorize``/``guvectorize`` of ``numba`` compiles, as its decorator or
called with it (``fast = njit(...)``, ``njit(...)(plain)`` and ``**OPTIONS`` written in the same module are read, and so is
a module that falls back to another ``njit`` when numba is missing), whose ``fastmath`` option is ``True`` or a flag
collection with ``nnan``/``ninf``/``fast``, and whose own body (nested functions included, callees excluded) mentions
``isnan``/``isfinite``/``isinf``, a reducer that skips NaN (``nansum``, ``nanmax``), ``nan``/``inf`` attributes,
``float("nan")``/``float("inf")`` or compares a value with itself (``x != x``, ``a[i] == a[i]``). The flag value may be a
literal, a set/list/tuple literal or a constant naming one. A NaN-safe set such as
``{"nsz", "arcp", "contract", "afn", "reassoc"}`` is the fix and is never reported.

Suppress a reviewed kernel with ``# fastmath-nan-ok: <reason>`` on the decorator or ``def`` line.

Usage in a consumer's meta test::

    from py_ci_shared.njit_fastmath_nan import assert_njit_fastmath_nan

    def test_njit_fastmath_nan():
        assert_njit_fastmath_nan("src", baseline_path=BASELINE_PATH)

``BASELINE_PATH`` is the consumer's own baseline file, kept in the consumer's repository.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Baseline, Finding, ImportAliases
from ._core import walk as shared_walk
from ._core.markers import has_marker, own_lines
from ._core.shared_helpers import value_behind
from ._numba_compiled import compiled_functions
from ._core.shared_helpers import module_constants
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = ["RULE", "SUPPRESSION", "assert_njit_fastmath_nan", "find_njit_fastmath_nan"]

RULE = "njit-fastmath-nan"
SUPPRESSION = "# fastmath-nan-ok:"

_NAN_FLAGS = frozenset({"nnan", "ninf", "fast"})
_NAN_REDUCERS = frozenset(
    f"nan{name}" for name in ("sum", "mean", "min", "max", "std", "var", "prod", "median", "percentile", "quantile", "argmin", "argmax", "cumsum", "cumprod")
)
_NAN_TESTS = frozenset({"isnan", "isfinite", "isinf", "nan", "inf", "NaN", "Inf", "NAN", "INF", "nan_to_num"}) | _NAN_REDUCERS


def _is_full_fastmath(value: ast.AST, constants: dict[str, ast.AST], depth: int = 0) -> bool:
    if isinstance(value, ast.Constant):
        return value.value is True
    if isinstance(value, ast.Name) and depth < 4 and value.id in constants:
        return _is_full_fastmath(constants[value.id], constants, depth + 1)
    if isinstance(value, (ast.Set, ast.List, ast.Tuple)):
        return any(isinstance(e, ast.Constant) and e.value in _NAN_FLAGS for e in value.elts)
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in {"set", "frozenset"} and value.args:
        return _is_full_fastmath(value.args[0], constants, depth + 1)
    return False


def _is_float_literal_call(node: ast.Call) -> bool:
    if not (isinstance(node.func, ast.Name) and node.func.id == "float" and node.args):
        return False
    arg = node.args[0]
    return isinstance(arg, ast.Constant) and str(arg.value).lstrip("+-").lower() in {"nan", "inf", "infinity"}


def _is_self_comparison(node: ast.Compare) -> bool:
    """``x != x``, ``a[i] != a[i]`` and, for ``not (x == x)`` and ``if x == x``, the same with ``==``."""
    if len(node.ops) != 1 or not isinstance(node.ops[0], (ast.NotEq, ast.Eq)):
        return False
    left, right = node.left, node.comparators[0]
    if not isinstance(left, (ast.Name, ast.Subscript, ast.Attribute)) or any(isinstance(part, ast.Call) for part in shared_walk(left)):
        return False
    return ast.dump(left) == ast.dump(right)


def _nan_mention(func: ast.AST, aliases: ImportAliases) -> Optional[ast.AST]:
    for node in shared_walk(func):
        if isinstance(node, ast.Attribute) and node.attr in _NAN_TESTS:
            return node
        # `from numpy import isnan`; a local `inf` is a name like any other.
        if isinstance(node, ast.Name) and aliases.is_imported(node.id) and aliases.is_called(node, _NAN_TESTS):
            return node
        if isinstance(node, ast.Compare) and _is_self_comparison(node):
            return node
        if isinstance(node, ast.Call) and _is_float_literal_call(node):
            return node
    return None


def _findings_in(tree: ast.Module, rel: str, aliases: ImportAliases, lines: list[str]) -> list[Finding]:
    constants = module_constants(tree)
    out: dict[int, Finding] = {}
    for func, options, at in compiled_functions(tree):
        flag = options.get("fastmath")
        if id(func) in out or flag is None or not _is_full_fastmath(value_behind(flag, tree), constants):
            continue
        hit = _nan_mention(func, aliases)
        if hit is None or any(has_marker(lines, SUPPRESSION, *own_lines(place)) for place in (func, at)):
            continue
        out[id(func)] = Finding(
            rel,
            func.lineno,
            RULE,
            f"'{func.name}' is compiled with NaN/inf-assuming fastmath but handles NaN/inf itself (line {getattr(hit, 'lineno', func.lineno)}): "
            "use a NaN-safe flag set (nsz, arcp, contract, afn, reassoc) or drop fastmath",
        )
    return list(out.values())


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    out: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        if "fastmath" in parsed.words:
            out.extend(_findings_in(parsed.tree, parsed.rel, ImportAliases.from_tree(parsed.tree), parsed.lines))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(out, key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_njit_fastmath_nan(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


def _assert_check(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "replace fastmath=True by a NaN-safe flag set ({'nsz','arcp','contract','afn','reassoc'}), or `# fastmath-nan-ok: <reason>`"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="njit_fastmath_nan", refresh_command="PY_CI_SHARED_REFRESH=njit_fastmath_nan")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} njit-fastmath-nan finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_njit_fastmath_nan(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(_assert_check(root, baseline_path=baseline_path, refresh=refresh, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
