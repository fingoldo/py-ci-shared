"""Three CUDA device idioms that are each one line, each with a documented replacement, and each a regression to catch the moment it is written.

* ``cuda-literal-device-id`` (hard): ``gpu_capability_summary(0)``, ``cp.cuda.Device(0)``, ``getDeviceProperties(0)``, ``setDevice(0)``, ``select_device(0)``
with an integer literal as the device,
  by position or as ``device=`` / ``device_id=``.
  The launch geometry is derived from the device the kernel runs on; a literal 0 reads another card's limits on a multi-GPU host. A name that is bound once,
  to a literal (``card = 0``),
  is that literal; any other name, a call (``launch_device_id()``) and ``get_current_device()`` are not reported.

* ``cuda-cupy-small-power`` (hard): ``cp.power(x, e)`` / ``xp.power(x, e)`` with an exponent of 2, 3, -1, -2 or -3 (a literal such as ``2`` or ``2.0``,
positional or keyword). CUDA.md 19.7: the
  product (``x * x``) is the same value with fewer instructions and an exact rounding; ``power`` is kept for every other exponent and for an integer array,
  whose dtype is not visible here: mark
  that call ``# power-ok: integer dtype``. ``x ** 2`` on a cupy array is not statically typed and is not reported.

* ``cuda-direct-device-sort`` (hard): ``cp.sort(a, axis=0)`` / ``cp.argsort(a, 0)`` written directly. CUDA.md 16: above roughly 80000 rows the library sort
along axis 0 is
  slower than the wrapper ``device_argsort`` / ``device_sort``. The row count is not known statically, so every device sort whose axis is the literal 0 is
  reported unless it is marked; the bodies of
  the wrappers themselves are exempt. A 1-D sort (no ``axis``) and ``axis=1`` (the contiguous direction) are not reported.

Suppression: ``# <word>-ok: <reason>`` on the first or last line of the call, with ``device-ok`` for the device id, ``power-ok`` for the power, ``sort-ok`` for the sort. A marker with an
empty reason does not suppress. The gate is hard: a finding fails the build.

Usage in a consumer's meta test::

    from py_ci_shared.cuda_device_idioms import assert_cuda_device_idioms

    def test_cuda_device_idioms():
        assert_cuda_device_idioms("src", min_files=50)
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ImportAliases, nodes_of, scan_python
from ._core.markers import marker_hint, marker_reason, own_lines
from ._core.shared_helpers import argument, constant_of

__all__ = [
    "RULE_DEVICE_ID",
    "RULE_DIRECT_SORT",
    "RULE_SMALL_POWER",
    "assert_cuda_device_idioms",
    "find_cuda_device_idioms",
]

RULE_DEVICE_ID = "cuda-literal-device-id"
RULE_SMALL_POWER = "cuda-cupy-small-power"
RULE_DIRECT_SORT = "cuda-direct-device-sort"

_DEVICE_CALLS = frozenset({"gpu_capability_summary", "Device", "getDeviceProperties", "setDevice", "set_device", "select_device"})
_SMALL_POWERS = frozenset({2, 3, -1, -2, -3})
_ARRAY_MODULES = frozenset({"cp", "cupy", "xp"})
_WRAPPERS = frozenset({"device_argsort", "device_sort"})
_MARKERS = {RULE_DEVICE_ID: "device-ok", RULE_SMALL_POWER: "power-ok", RULE_DIRECT_SORT: "sort-ok"}
_GUIDANCE = {
    RULE_DEVICE_ID: "take the device from the launch (launch_device_id()) rather than a literal, or mark `# device-ok: <reason>`",
    RULE_SMALL_POWER: "write the product (x * x, x * x * x, 1.0 / x) as CUDA.md 19.7 says, or mark `# power-ok: <reason>` (an integer array keeps power)",
    RULE_DIRECT_SORT: "use device_argsort / device_sort (CUDA.md 16), or mark `# sort-ok: <reason>` with the row count it is bounded by",
}


def _int(node: ast.AST) -> Optional[int]:
    """The integer a literal node holds, including a negated literal (``-3``); ``None`` otherwise (a bool is not an integer here)."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, int):
        return -node.operand.value if not isinstance(node.operand.value, bool) else None
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    return None


def _is_array_function(call: ast.Call, functions: "frozenset[str]", aliases: ImportAliases) -> bool:
    """*call* calls one of *functions* of cupy, however it was imported (``cp.sort``, ``from cupy import sort``, ``from ._gpu import cp``), or of an ``xp``
    handed in."""
    parts = [name.rpartition(".") for name in aliases.qualified_names(call.func)]
    return any(module.rpartition(".")[2] in _ARRAY_MODULES and name in functions for module, _, name in parts)


def _value_of(expr: Optional[ast.expr], tree: ast.AST) -> Optional[ast.AST]:
    """*expr*, or the constant it names (``axis = 0`` above ``cp.sort(x, axis=axis)``)."""
    return constant_of(expr, tree) or expr


def _device_id_hit(call: ast.Call, aliases: ImportAliases, tree: ast.AST) -> bool:
    device = _value_of(argument(call, 0, "device", "device_id"), tree) if aliases.is_called(call, _DEVICE_CALLS) else None
    return device is not None and _int(device) is not None


def _power_hit(call: ast.Call, aliases: ImportAliases, tree: ast.AST) -> bool:
    exponent = _value_of(argument(call, 1, "exponent"), tree) if _is_array_function(call, frozenset({"power"}), aliases) else None
    if isinstance(exponent, ast.UnaryOp) and isinstance(exponent.op, ast.USub):
        sign, exponent = -1, exponent.operand
    else:
        sign = 1
    value = exponent.value if isinstance(exponent, ast.Constant) else None
    return isinstance(value, (int, float)) and not isinstance(value, bool) and sign * value in _SMALL_POWERS


def _sort_hit(call: ast.Call, aliases: ImportAliases, tree: ast.AST) -> bool:
    axis = _value_of(argument(call, 1, "axis"), tree) if _is_array_function(call, frozenset({"sort", "argsort"}), aliases) else None
    return axis is not None and _int(axis) == 0


_RULES = (
    (RULE_DEVICE_ID, _device_id_hit),
    (RULE_SMALL_POWER, _power_hit),
    (RULE_DIRECT_SORT, _sort_hit),
)


def _findings_in(tree: ast.Module, rel: str, lines: "list[str]") -> "list[Finding]":
    wrapper_calls: "set[int]" = set()
    for fn in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        if fn.name in _WRAPPERS:
            wrapper_calls.update(id(c) for c in nodes_of(fn, ast.Call))
    out: "list[Finding]" = []
    aliases = ImportAliases.from_tree(tree)
    for call in nodes_of(tree, ast.Call):
        for rule, hit in _RULES:
            if not hit(call, aliases, tree) or (rule == RULE_DIRECT_SORT and id(call) in wrapper_calls):
                continue
            reason = marker_reason(lines, _MARKERS[rule], *own_lines(call))
            if reason:
                continue
            lacking = marker_hint(_MARKERS[rule], reason) if reason == "" else ""
            out.append(Finding(rel, call.lineno, rule, f"{_describe(aliases.called(call) or 'call', rule)}: {_GUIDANCE[rule]}{lacking}"))
    return out


def _describe(name: str, rule: str) -> str:
    return {
        RULE_DEVICE_ID: f"{name}(<literal device>)",
        RULE_SMALL_POWER: f"power with a small integer exponent ({name})",
        RULE_DIRECT_SORT: f"direct axis-0 device {name}",
    }[rule]


def find_cuda_device_idioms(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every literal device id, small-integer cupy power and direct axis-0 device sort under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*).
    """
    scan = scan_python(root, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    out: "list[Finding]" = []
    for parsed in scan:
        out.extend(_findings_in(parsed.tree, parsed.rel, parsed.lines))
    return sorted(out, key=lambda f: (f.path, f.line, f.rule))


def assert_cuda_device_idioms(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding: this gate is hard, there is no baseline and no advisory mode."""
    found = find_cuda_device_idioms(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    if found:
        raise AssertionError(f"{len(found)} CUDA device idiom(s) to fix or mark:\n  " + "\n  ".join(f.render() for f in found))
