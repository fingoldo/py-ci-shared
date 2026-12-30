"""CUDA warp intrinsics: legacy unmasked forms that are undefined on sm_70 and later, and the mask rules of the ``_sync`` family.

Kernel source kept in a Python string (``cupy.RawKernel``/``RawModule``/``ElementwiseKernel``/``ReductionKernel``, or a constant named ``*_SRC``/``*_KERNEL``/``*_CODE`` holding
``__global__``) is checked for:

* ``cuda-legacy-shfl`` (hard): ``__shfl``, ``__shfl_up``, ``__shfl_down``, ``__shfl_xor`` without ``_sync``. MEASURED (audit 2026-11-16, finding 54-T2, NVRTC 12.9, no launch): the
  call compiles for ``compute_61`` and is ``identifier "__shfl_down" is undefined`` for ``compute_70``. A kernel written and tested on a Pascal development host therefore breaks, at
  NVRTC compile time, on the first sm_70+ machine; consumers run CPU-only CI, so nothing else sees it. Use the ``_sync`` form with an explicit mask.
* ``cuda-legacy-vote`` (advisory): ``__ballot``, ``__any``, ``__all`` without ``_sync``. MEASURED: deprecated since CUDA 9 but still compiles for ``compute_70`` on NVRTC 12.9, so
  this is a deprecation, not a failure today.
* ``cuda-full-mask-in-divergent-branch`` (hard): a ``_sync`` intrinsic (``__shfl*_sync``, ``__ballot_sync``, ``__any_sync``, ``__all_sync``, ``__uni_sync``, ``__match_*_sync``,
  ``__reduce_*_sync``) whose mask is the full-warp literal (``0xffffffff[u]``, ``~0u``, a ``#define``/``const unsigned`` bound to one) inside an ``if`` (or its ``else``) whose
  condition depends on ``threadIdx`` at lane granularity: the lanes named by the mask do not all execute the call. NVIDIA-DOCUMENTED (programming guide, "Using CUDA Warp-Level
  Primitives"), not measured here.
* ``cuda-activemask-as-mask`` (advisory): ``__activemask()`` (or a variable bound to it) passed as the mask. The NVIDIA blog says it reports the lanes that happen to be
  converged now, so it does not establish that the intended lanes participate. Third-party guidance: advisory.

Thread dependence is a scoped, flow-aware taint (see ``_Walker``), shared with ``cuda_barrier_divergence``: ``threadIdx`` is dependent,
``blockIdx``/``blockDim``/``gridDim``, kernel parameters and constants are not, and a ``.x``/``.y``/``.z`` member access is never a variable use (the
``blockIdx.y`` case that fooled the audit's first prototype). ``threadIdx.x >> 5`` and ``threadIdx.x / 32`` are warp-uniform (so are ``>> 6``, ``/ 64`` and ``/
warpSize``, with a suffix or a cast, and on a variable that still holds exactly ``threadIdx.x``): a condition built only from them does not diverge lanes of one
warp and is not reported by the mask rule. The same split of anything else is no warp index: ``(tid + 7) >> 5``, ``tid * 3 / 32``, ``codes[tid] >> 5``. Limits,
all in the direction of a miss: values loaded from memory at a block-uniform address, results of atomics, ``break``/``continue`` and conditions hidden in
function-like macros are treated as uniform; the mask rule looks at ``if`` only, not at loops.

Suppression: ``// warp-ok: <reason>`` on the offending line, the line above it or the line (or the one above) of the ``if`` that makes the call divergent, inside the kernel string;
``# warp-ok: <reason>`` on the first or last line of the Python statement holding the string. An empty reason does not suppress.

Usage in a consumer's meta test::

    from py_ci_shared.cuda_warp_intrinsics import assert_cuda_warp_intrinsics

    def test_cuda_warp_intrinsics():
        assert_cuda_warp_intrinsics("src", min_files=50, baseline_path="the consumer's own baseline file")
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Optional, Union

from ._core import Baseline, Finding
from ._cuda_units import KernelUnit, kernel_marked, statement_marked
from ._core.gate_scan import findings_under
from ._core.scan import by_message
from functools import partial
from ._cuda_walk import THREAD, KernelCall, KernelFunc, _Prepared, _code_tokens, findings_of_kernels, _prepare, prepare_unit, line_offset, walk_functions

__all__ = [
    "MARKER",
    "RULE_ACTIVEMASK",
    "RULE_FULL_MASK",
    "RULE_SHFL",
    "RULE_VOTE",
    "assert_cuda_warp_intrinsics",
    "find_cuda_warp_intrinsics",
]

RULE_SHFL = "cuda-legacy-shfl"
RULE_VOTE = "cuda-legacy-vote"
RULE_FULL_MASK = "cuda-full-mask-in-divergent-branch"
RULE_ACTIVEMASK = "cuda-activemask-as-mask"
MARKER = "warp-ok:"

# ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------
# A small C reader: tokens, statements, and a scoped thread-dependence taint. Shared with cuda_barrier_divergence.
# ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------


# ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------

_LEGACY_SHFL = re.compile(r"__shfl(?:_up|_down|_xor)?\b")
_LEGACY_VOTE = re.compile(r"__(?:ballot|any|all)\b")
_SYNC_INTRINSIC = re.compile(r"__(?:shfl(?:_up|_down|_xor)?|ballot|any|all|uni|match_any|match_all|reduce_\w+)_sync\Z")
_FULL_LITERAL = re.compile(r"\(*(?:0[xX][fF]{8}[uUlL]*|~0[uUlL]*|4294967295[uUlL]*)\)*\Z")
_ACTIVEMASK_NAMES = re.compile(r"(\w+)\s*=\s*__activemask\s*\(\s*\)")
_FULL_NAMES = re.compile(r"(\w+)\s*=\s*\(*(?:0[xX][fF]{8}[uUlL]*|~0[uUlL]*|4294967295[uUlL]*)\)*\s*;")


def _full_mask_names(prep: _Prepared, body_text: str) -> set[str]:
    names = {m.group(1) for m in _FULL_NAMES.finditer(body_text)}
    names |= {name for name, rhs in prep.macro_text.items() if _FULL_LITERAL.match(rhs.replace(" ", ""))}
    return names


def _legacy_hits(code: str, include_advisory: bool) -> list[tuple[str, int, str]]:
    """``(rule, offset, message)`` of every legacy unmasked intrinsic call in the kernel text."""
    out: list[tuple[str, int, str]] = []
    for match in _LEGACY_SHFL.finditer(code):
        if code[match.end() :].lstrip().startswith("("):
            text = (
                f"legacy `{match.group()}` has no `_sync` form: it compiles for sm_61 and is undefined for sm_70 and later (NVRTC error); "
                f"use `{match.group()}_sync(0xffffffffu, ...)` with the participating-lane mask"
            )
            out.append((RULE_SHFL, match.start(), text))
    votes = [m for m in _LEGACY_VOTE.finditer(code if include_advisory else "") if code[m.end() :].lstrip().startswith("(")]
    out.extend((RULE_VOTE, m.start(), f"deprecated `{m.group()}` (CUDA 9): use `{m.group()}_sync(mask, ...)` with an explicit mask") for m in votes)
    return out


def _unit_findings(unit: KernelUnit, rel: str, py_lines: list[str], include_advisory: bool) -> list[Finding]:
    if statement_marked(unit, py_lines, MARKER):
        return []
    code = _prepare(unit.text)
    prep = prepare_unit(unit.text)
    out: list[Finding] = []

    def add(rule: str, off: int, message: str, *also: int) -> None:
        line = line_offset(prep, off)
        if any(kernel_marked(unit, (), MARKER, n) for n in (line, *also)):
            return
        out.append(Finding(rel, unit.line + line, rule, message))

    for rule, off, message in _legacy_hits(code, include_advisory):
        add(rule, off, message)
    toks = _code_tokens(prep)
    active_names = {m.group(1) for m in _ACTIVEMASK_NAMES.finditer(code)}

    def make(func: KernelFunc) -> Callable[[KernelCall], None]:
        body_text = code[toks[func.start].off : toks[func.end].off] if func.start < func.end else ""
        full_names = _full_mask_names(prep, body_text)

        def on_call(call: KernelCall) -> None:
            if not _SYNC_INTRINSIC.match(call.name) or not call.args:
                return
            mask = "".join(t.text for t in call.args[0])
            divergent = [c for c in call.ctrl if c[0] == THREAD and c[2] in ("if", "else")]
            if divergent and (_FULL_LITERAL.match(mask) or mask in full_names):
                cond_off = divergent[-1][1]
                add(
                    RULE_FULL_MASK,
                    call.off,
                    f"`{call.name}` with the full mask `{mask}` sits inside an `if` whose condition depends on threadIdx (line {unit.line + line_offset(prep, cond_off)}): "
                    "lanes named in the mask do not all execute it, which is undefined; compute the mask of the participating lanes (e.g. `__ballot_sync` before the branch) or hoist the call out of the branch",
                    line_offset(prep, cond_off),
                )
            if include_advisory and ("__activemask" in mask or mask in active_names):
                add(
                    RULE_ACTIVEMASK,
                    call.off,
                    f"`{call.name}` takes `__activemask()` as its mask: it is the set of lanes converged now, not the lanes that must take part; name the participating lanes explicitly",
                )

        return on_call

    walk_functions(prep, ("__global__", "__device__"), make)
    return out


def find_cuda_warp_intrinsics(
    root: Union[str, Path],
    *,
    include_advisory: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every legacy warp intrinsic and every ``_sync`` mask error in a CUDA kernel string under *root*, sorted by path and line.

    Hard rules always; ``cuda-legacy-vote`` and ``cuda-activemask-as-mask`` only with *include_advisory*. Raises ``EmptyScanError`` when fewer than *min_files* files parsed and
    ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return findings_under(root, partial(findings_of_kernels, unit_findings=_unit_findings, include_advisory=include_advisory), order=by_message, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, unique=True)


def assert_cuda_warp_intrinsics(
    root: Union[str, Path],
    *,
    include_advisory: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any legacy ``__shfl*`` or full-warp mask inside a thread-dependent branch (and on the advisory rules with *include_advisory*).

    With *baseline_path*, fail only on findings the baseline does not accept.
    """
    found = find_cuda_warp_intrinsics(root, include_advisory=include_advisory, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = "use the `_sync` intrinsics with a mask of exactly the participating lanes, never called from a thread-dependent branch with a full mask; `// warp-ok: <reason>` when the launch makes it safe"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="cuda_warp_intrinsics", refresh_command="PY_CI_SHARED_REFRESH=cuda_warp_intrinsics")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} CUDA warp-intrinsic finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
