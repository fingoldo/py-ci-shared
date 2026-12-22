"""A GPU code path reads the card it runs on: no shared-memory byte counts, assumed device values or SM / L2 multipliers tuned on one card.

``_HIST_SMEM_BYTES = 40 * 1024``, ``props.get("MultiProcessorCount", 16)`` or ``grid = sms * 8`` are numbers measured on one consumer card. On a part with 228 KB of shared memory a
block, 132 SMs or 50 MB of L2 they leave most of the chip idle, and on a smaller part they over-subscribe it. The value has to come from the device (an attribute, the occupancy API) or
from the kernel tuning cache, which measures it on the card at hand.

* ``cuda-shared-bytes-literal``: a name spelled ``*SMEM*`` / ``*SHMEM*`` / ``*SHARED*`` bound to an integer literal of 4 KB or more (``48 * 1024``, ``0xC000``, ``49152 - 2048`` fold),
  and any integer expression folding to 49152 (the 48 KB static limit) elsewhere. Read ``MaxSharedMemoryPerBlockOptin`` and size the block from it.
* ``cuda-non-optin-shared-read``: a read of ``MaxSharedMemoryPerBlock`` / ``sharedMemPerBlock`` / ``max_shared_memory_per_block`` (a string key or an attribute). That value is 48 KB on
  every card since sm_30; dynamic shared memory up to ``MaxSharedMemoryPerBlockOptin`` (99 KB on sm_80/86, 227 KB on sm_90) needs the opt-in read and the kernel attribute
  ``max_dynamic_shared_size_bytes``. A kernel whose shared memory is static only is capped at 48 KB and is marked so.
* ``cuda-assumed-hardware``: ``.get("<device attribute>", <non-zero literal>)``, ``getattr(props, "<device attribute>", <non-zero literal>)`` or ``<read of a device attribute> or
  <literal>``: a card that cannot report the value gets the numbers of another card. Fail open to a value that cannot over-subscribe (0 / 1) and log it, or raise.
* ``cuda-hw-ratio-literal``: a numeric literal multiplying or dividing an SM count or an L2 size (``sms * 8``, ``l2 // 4``, ``0.2 * l2_bytes``), and a module constant named
  ``*PER_SM*`` / ``*WAVES*`` / ``*_SHARE`` / ``*BLOCKS_PER*`` / ``*L2_FRACTION*`` bound to a numeric literal that such an expression uses. Resident blocks per SM come from the
  occupancy API; waves and L2 shares are tuning axes of the kernel tuning cache.

Not reported: modules that do not mention CUDA (``cupy`` / ``cuda`` / ``__global__`` / ``numba``), a ``0`` / ``1`` default (it cannot over-subscribe), a literal ``1`` multiplier, and
names of the opt-in reads themselves.

Suppression: ``# hw-ok: <reason>`` on any line of the statement (for a compound statement, of its header). The reason is the review: "KTC pre-sweep fallback of <kernel>",
"static shared memory, 48 KB is the hardware cap", "occupancy API fallback". An empty reason does not suppress.

Usage in a consumer's meta test::

    from py_ci_shared.cuda_hw_tuned_literals import assert_cuda_hw_tuned_literals

    def test_gpu_code_reads_the_card():
        assert_cuda_hw_tuned_literals("src", min_files=50)
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Optional, Union

from ._core import Baseline, Finding, scan_python, walk
from ._core.unparse import unparse_stable
from .cuda_launch_geometry import _int_literal

__all__ = [
    "MARKER",
    "RULE_ASSUMED",
    "RULE_NON_OPTIN",
    "RULE_RATIO",
    "RULE_SHARED",
    "assert_cuda_hw_tuned_literals",
    "find_cuda_hw_tuned_literals",
]

RULE_SHARED = "cuda-shared-bytes-literal"
RULE_NON_OPTIN = "cuda-non-optin-shared-read"
RULE_ASSUMED = "cuda-assumed-hardware"
RULE_RATIO = "cuda-hw-ratio-literal"
MARKER = "hw-ok:"

_CUDA_TEXT = re.compile(r"cupy|cuda|__global__|numba", re.IGNORECASE)
_SHARED_NAME = re.compile(r"SMEM|SHMEM|SHARED", re.IGNORECASE)
_MIN_SHARED_BYTES = 4096
#: Above this a ``*SHARED*`` name is not shared memory (no card has more than 228 KB a block): "shared legs", host buffers shared between stages.
_MAX_SHARED_BYTES = 262144
_STATIC_SHARED_LIMIT = 49152
_NON_OPTIN = {"maxsharedmemoryperblock", "sharedmemperblock", "max_shared_memory_per_block", "cudadevattrmaxsharedmemoryperblock"}
_HW_KEY = re.compile(
    r"multi_?processor_?count|^sm_?count$|^num_?sms$|l2_?cache_?size|^l2_?bytes$|max_?shared_?memory|shared_?mem_?per_?block|^shared_per_block$|"
    r"max_?threads_?per_?multi_?processor|^max_threads_per_sm$|regs_?per_?(block|multiprocessor)|max_?registers_?per|max_?blocks_?per_?multi_?processor",
    re.IGNORECASE,
)
_SM_NAME = re.compile(r"(^|_)(sms?|n_?sms?|num_?sms|multiprocessors?)(_|$)|sm_?count|multi_?processor", re.IGNORECASE)
_L2_NAME = re.compile(r"(^|_)l2(_|$)|l2_?(bytes|size|cache)|l2cachesize", re.IGNORECASE)
#: ``l2`` in a regulariser's name (``l2_penalty``, ``l2_reg``) is a norm, not the cache.
_NOT_HW = re.compile(r"penalty|_reg|norm|loss|lambda|alpha|weight", re.IGNORECASE)
#: A count or size name, not a ratio over one (``_BLOCKS_PER_SM`` is reported by the ratio rule).
_RATIO_NAME = re.compile(r"PER_?SM|PER_|SHARE|FRACTION|MULT|WAVES", re.IGNORECASE)
_RATIO_CONST = re.compile(r"PER_SM|WAVES|_SHARE$|^SHARE$|BLOCKS_PER|L2_?FRACTION|SM_MULT", re.IGNORECASE)
_COMPOUND = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)


def _number(node: ast.AST) -> "Optional[float]":
    """The number a node is made of alone (an integer expression of literals, or a float constant); ``None`` otherwise."""
    value = _int_literal(node)
    if value is not None:
        return float(value)
    if isinstance(node, ast.Constant) and isinstance(node.value, float):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _number(node.operand)
        return None if inner is None else -inner
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.LShift):
        left, right = _int_literal(node.left), _int_literal(node.right)
        return float(left << right) if left is not None and right is not None and 0 <= right < 64 else None
    return None


def _spelled(node: ast.AST) -> "list[str]":
    """Names, attributes and string keys a node spells (``props["MultiProcessorCount"]`` gives the key)."""
    out: "list[str]" = []
    for sub in walk(node):
        if isinstance(sub, ast.Name):
            out.append(sub.id)
        elif isinstance(sub, ast.Attribute):
            out.append(sub.attr)
        elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            out.append(sub.value)
    return out


def _is_hw(node: ast.AST) -> bool:
    """Whether the expression reads an SM count or an L2 size (by the names, attributes or keys it spells)."""
    return any((_SM_NAME.search(s) or _L2_NAME.search(s) or _HW_KEY.search(s)) and not _NOT_HW.search(s) for s in _spelled(node))


def _units(tree: ast.Module) -> "Iterator[tuple[int, int, ast.AST]]":
    """``(first line, last line, expression root)`` of every simple statement, and of the header expressions of a compound one (its span ends before its body)."""
    for stmt in walk(tree):
        if not isinstance(stmt, ast.stmt):
            continue
        if isinstance(stmt, _COMPOUND):
            body = getattr(stmt, "body", None) or []
            last = (body[0].lineno - 1) if body else stmt.lineno
            for field in ("test", "iter", "target", "items", "decorator_list", "args", "returns", "bases", "keywords"):
                value = getattr(stmt, field, None)
                for part in value if isinstance(value, list) else [value]:
                    if isinstance(part, ast.AST):
                        yield stmt.lineno, max(stmt.lineno, last), part
            continue
        yield stmt.lineno, getattr(stmt, "end_lineno", None) or stmt.lineno, stmt


def _marked(lines: "list[str]", first: int, last: int) -> bool:
    for number in range(max(first, 1), min(last, len(lines)) + 1):
        line = lines[number - 1]
        if "#" not in line:
            continue
        tail = line[line.index("#") :]
        position = tail.find(MARKER)
        if position >= 0 and tail[position + len(MARKER) :].strip():
            return True
    return False


def _targets(stmt: ast.AST) -> "list[str]":
    if isinstance(stmt, ast.Assign):
        return [t.id for t in stmt.targets if isinstance(t, ast.Name)]
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
        return [stmt.target.id]
    return []


def _assigned_value(stmt: ast.AST) -> "Optional[ast.AST]":
    return stmt.value if isinstance(stmt, (ast.Assign, ast.AnnAssign)) else None


def _literal_operands(root: ast.AST) -> "set[int]":
    """Ids of the factors of every literal-only product: ``48 * 1024`` inside ``48 * 1024 * 1024`` scales to a 48 MB size, not the 48 KB limit
    (an offset or a share of the limit, ``49152 - 2048`` or ``49152 // 4``, still derives from it)."""
    return {id(part) for sub in walk(root) if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.Mult) and _int_literal(sub) is not None for part in (sub.left, sub.right)}


def _shared_findings(root: ast.AST, rel: str) -> "list[Finding]":
    out: "list[Finding]" = []
    value = _assigned_value(root)
    names = [n for n in _targets(root) if _SHARED_NAME.search(n)]
    folded = _int_literal(value) if value is not None else None
    if isinstance(root, ast.stmt) and names and folded is not None and _MIN_SHARED_BYTES <= folded <= _MAX_SHARED_BYTES:
        out.append(Finding(rel, root.lineno, RULE_SHARED, f"{names[0]} = {folded} sizes shared memory (bytes, cells or values) for one card: derive it from MaxSharedMemoryPerBlockOptin"))
        return out
    inner = _literal_operands(root)
    for sub in walk(root):
        if isinstance(sub, (ast.BinOp, ast.Constant)) and id(sub) not in inner and _int_literal(sub) == _STATIC_SHARED_LIMIT:
            out.append(Finding(rel, sub.lineno, RULE_SHARED, "49152 is the 48 KB static shared-memory limit: read MaxSharedMemoryPerBlockOptin for dynamic shared memory"))
            break
    return out


def _non_optin_findings(root: ast.AST, rel: str) -> "list[Finding]":
    for sub in walk(root):
        spelled = sub.attr if isinstance(sub, ast.Attribute) else sub.value if isinstance(sub, ast.Constant) and isinstance(sub.value, str) else None
        if isinstance(sub, ast.expr) and spelled is not None and spelled.lower() in _NON_OPTIN:
            message = f"{spelled} is 48 KB on every card: read MaxSharedMemoryPerBlockOptin (and set max_dynamic_shared_size_bytes) or mark a static-only kernel"
            return [Finding(rel, sub.lineno, RULE_NON_OPTIN, message)]
    return []


def _default_is_assumed(default: ast.AST) -> bool:
    value = _number(default)
    return value is not None and value not in (0.0, 1.0)


def _hw_name(name: str) -> bool:
    """Whether a variable name holds an SM count or an L2 size (``sms``, ``n_sm``, ``_SM_COUNT``, ``l2``, ``l2_bytes``)."""
    return bool((_SM_NAME.search(name) or _L2_NAME.search(name)) and not _NOT_HW.search(name) and not _RATIO_NAME.search(name))


def _lookup_default_key(call: ast.Call) -> "Optional[str]":
    """The device attribute of ``.get("<attr>", <literal>)`` / ``getattr(o, "<attr>", <literal>)`` with an assumed default, else ``None``."""
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr == "get" and len(call.args) >= 2:
        key_node, default = call.args[0], call.args[1]
    elif isinstance(func, ast.Name) and func.id == "getattr" and len(call.args) >= 3:
        key_node, default = call.args[1], call.args[2]
    else:
        return None
    if isinstance(key_node, ast.Constant) and isinstance(key_node.value, str) and _HW_KEY.search(key_node.value) and _default_is_assumed(default):
        return key_node.value
    return None


def _or_default_key(node: ast.BoolOp) -> "Optional[str]":
    """The device attribute of ``<read of it> or <literal>`` with an assumed literal, else ``None``."""
    if not isinstance(node.op, ast.Or) or len(node.values) < 2 or not _default_is_assumed(node.values[-1]):
        return None
    return next((s for v in node.values[:-1] for s in _spelled(v) if _HW_KEY.search(s)), None)


def _append_default_key(call: ast.Call) -> "Optional[str]":
    """The holder of ``<sm count / l2 holder>.append(<literal>)`` (a cached device value seeded with another card's), else ``None``."""
    if not (isinstance(call.func, ast.Attribute) and call.func.attr == "append" and len(call.args) == 1):
        return None
    holder = call.func.value
    name = holder.id if isinstance(holder, ast.Name) else holder.attr if isinstance(holder, ast.Attribute) else ""
    return name if _hw_name(name) and _default_is_assumed(call.args[0]) else None


def _assumed_findings(root: ast.AST, rel: str) -> "list[Finding]":
    out: "list[Finding]" = []
    value = _assigned_value(root)
    hw_targets = [n for n in _targets(root) if _hw_name(n)]
    folded = _number(value) if value is not None else None
    if isinstance(root, ast.stmt) and value is not None and hw_targets and folded is not None and folded == int(folded) and folded not in (0.0, 1.0):
        out.append(Finding(rel, root.lineno, RULE_ASSUMED, f"{hw_targets[0]} = {unparse_stable(value)} assumes a card: read the device, or fall back to 0 / 1 and log it"))
    for sub in walk(root):
        if isinstance(sub, ast.Call):
            key = _lookup_default_key(sub) or _append_default_key(sub)
        elif isinstance(sub, ast.BoolOp):
            key = _or_default_key(sub)
        else:
            continue
        if key is not None:
            out.append(Finding(rel, sub.lineno, RULE_ASSUMED, f"a card that cannot report {key} gets another card's value: fall back to 0 / 1 and log it, or raise"))
    return out


def _ratio_operands(binop: ast.BinOp) -> "Optional[tuple[ast.AST, ast.AST]]":
    """``(literal side, other side)`` of a ``* / //`` with a numeric literal on one side, else ``None``."""
    if not isinstance(binop.op, (ast.Mult, ast.Div, ast.FloorDiv)):
        return None
    for lit, other in ((binop.left, binop.right), (binop.right, binop.left)):
        value = _number(lit)
        if value is not None and value not in (0.0, 1.0) and _number(other) is None:
            return lit, other
    return None


def _unsigned(node: ast.AST) -> ast.AST:
    """``node`` without the unary minus or plus signs around it."""
    while isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        node = node.operand
    return node


def _ratio_findings(root: ast.AST, rel: str, ratio_consts: "dict[str, float]", used: "set[str]") -> "list[Finding]":
    out: "list[Finding]" = []
    for sub in walk(root):
        if not isinstance(sub, ast.BinOp) or not isinstance(sub.op, (ast.Mult, ast.Div, ast.FloorDiv)):
            continue
        for side, other in ((sub.left, sub.right), (sub.right, sub.left)):
            factor = _unsigned(side)  # the ceiling idiom ``-(-BLOCKS_PER_SM * sms // n)`` negates the constant
            if isinstance(factor, ast.Name) and factor.id in ratio_consts and _is_hw(other):
                used.add(factor.id)
        pair = _ratio_operands(sub)
        if pair is not None and _is_hw(pair[1]) and not any(isinstance(n, ast.BinOp) and _ratio_operands(n) for n in walk(pair[1]) if n is not pair[1]):
            message = f"the literal {unparse_stable(pair[0])} scales a device value ({unparse_stable(pair[1])[:60]}): take blocks per SM from the occupancy API, waves and L2 shares from the tuning cache"
            out.append(Finding(rel, sub.lineno, RULE_RATIO, message))
            break
    return out


def _findings_in(tree: ast.Module, rel: str, lines: "list[str]") -> "list[Finding]":
    ratio_consts: "dict[str, float]" = {}
    const_lines: "dict[str, int]" = {}
    for stmt in tree.body:
        value = _assigned_value(stmt)
        if value is None or _number(value) is None:
            continue
        for name in _targets(stmt):
            if _RATIO_CONST.search(name):
                ratio_consts[name] = float(_number(value) or 0.0)
                const_lines[name] = stmt.lineno
    found: "list[Finding]" = []
    used: "set[str]" = set()
    for first, last, root in _units(tree):
        if _marked(lines, first, last):
            continue
        # one finding a line, the most specific first: the opt-in read, then the assumed value, the byte literal, the ratio
        found.extend(_non_optin_findings(root, rel))
        found.extend(_assumed_findings(root, rel))
        found.extend(_shared_findings(root, rel))
        found.extend(_ratio_findings(root, rel, ratio_consts, used))
    for name in sorted(used):
        line = const_lines[name]
        if not _marked(lines, line, line):
            message = f"the module constant {name} = {ratio_consts[name]:g} scales a device value: take it from the occupancy API or the tuning cache"
            found.append(Finding(rel, line, RULE_RATIO, message))
    unique: "dict[int, Finding]" = {}
    for finding in found:
        unique.setdefault(finding.line, finding)
    return list(unique.values())


def find_cuda_hw_tuned_literals(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every hardware-tuned literal in the CUDA-mentioning modules under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*).
    """
    scan = scan_python(root, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    out: "list[Finding]" = []
    for parsed in scan:
        source = parsed.source
        if not _CUDA_TEXT.search(source):
            continue
        out.extend(_findings_in(parsed.tree, parsed.rel, source.splitlines()))
    return sorted(out, key=lambda f: (f.path, f.line, f.rule))


def assert_cuda_hw_tuned_literals(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any hardware-tuned literal in GPU code, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_cuda_hw_tuned_literals(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = "read the value from the device (MaxSharedMemoryPerBlockOptin, the occupancy API) or the kernel tuning cache, or mark `# hw-ok: <reason>`"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="cuda_hw_tuned_literals", refresh_command="PY_CI_SHARED_REFRESH=cuda_hw_tuned_literals")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} hardware-tuned GPU literal(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
