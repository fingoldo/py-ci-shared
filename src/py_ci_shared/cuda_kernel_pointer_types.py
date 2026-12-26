"""CUDA kernel pointer parameters are type-templated, not a bare ``double*`` / ``float*``: a float32 buffer bound to a ``double*`` is read past its end.

Kernel source kept in a Python string (``cupy.RawKernel``/``RawModule``/``ElementwiseKernel``/``ReductionKernel``, or a constant named ``*_SRC``/``*_KERNEL``/``*_CODE`` holding
``__global__``) declares its pointer types in C. When the host hands such a kernel a buffer of another element type, the kernel reads or writes the wrong number of bytes:

* ``cuda-bare-double-pointer`` (hard): a ``__global__`` function with a ``double*`` parameter (also ``double2*``/``double4*``, a ``double x[]`` array parameter, and a
  ``typedef``/``#define``/``using`` alias of ``double`` declared in the same string) and no ``{REAL}`` placeholder among its parameters. A ``__launch_bounds__(N)`` /
  ``__maxnreg__(N)`` attribute before or after ``void`` does not hide the kernel (53-T1: such kernels were skipped silently). A float32 array bound to
  ``const double* x`` is read twice past its end: wrong values, and an illegal memory access when the array ends a mapped region, which poisons the CUDA context for the rest of the
  process (the next thrust call aborts the interpreter). Template the value type (``{REAL}`` for values, ``{ACC}`` for sums and statistics, one compiled module per type, the type chosen
  from the launched buffer dtype), or state why the kernel is float64 on purpose.
* ``cuda-bare-float-pointer`` (advisory): the same for ``float*``. A float64 buffer bound to ``float*`` is read as half its data (wrong values, no out-of-bounds read), so it is reported
  only with ``include_advisory``. Measured on mlframe (2026-11-16): 14 hits, all 14 deliberate float32 kernels (53-T13), so the rule is narrowed to the case with no float32 evidence:
  a kernel whose name says it (``f32``, ``fp32``, ``float``) and every kernel of a module whose source mentions ``float32`` are left out. What remains is a ``float*`` kernel in a
  module that never says ``float32``. The hard double rule is not narrowed.
* ``cuda-type-probe-not-launched`` (hard): a function that picks the kernel type with ``"float" if X.dtype == ... else "double"`` where ``X`` is never a launch argument by name in the
  module. Probing the dtype of an array that is cast before the launch compiles a ``double`` kernel for float32 buffers, the same out-of-bounds read the template exists to prevent. The
  launch can sit in another method than the probe, so launch arguments are collected module-wide.

Suppression: ``// dtype-ok: <reason>`` on the kernel signature line (or the one above) inside the kernel string, or ``# dtype-ok: <reason>`` on the first or last line of the Python statement
holding the string or on the probe line. The reason must not be empty (53-T9: a bare ``// dtype-ok:`` does not suppress). The reason is the review: why the buffer is always the declared type (a measured no-gain, a timestamp that needs float64, a dtype-specific
sibling of a float32 kernel selected by the launched buffer). C comments are not scanned for signatures.

Usage in a consumer's meta test::

    from py_ci_shared.cuda_kernel_pointer_types import assert_cuda_kernel_pointer_types

    def test_cuda_kernel_pointer_types():
        assert_cuda_kernel_pointer_types("src", min_files=50, baseline_path="the consumer's own baseline file")
"""

from __future__ import annotations

import ast
from ._core.unparse import unparse_stable
import re
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Baseline, Finding, ImportAliases, nodes_of
from ._core.markers import has_marker, own_lines
from ._core.source import spelled_out
from ._cuda_units import KernelUnit, strip_comments, kernel_units, kernel_marked
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = ["MARKER", "RULE_DOUBLE", "RULE_FLOAT", "RULE_PROBE", "assert_cuda_kernel_pointer_types", "find_cuda_kernel_pointer_types"]

RULE_DOUBLE = "cuda-bare-double-pointer"
RULE_FLOAT = "cuda-bare-float-pointer"
RULE_PROBE = "cuda-type-probe-not-launched"
MARKER = "dtype-ok:"
_ATTR = r"(?:__launch_bounds__|__maxnreg__|__cluster_dims__)\s*\((?:[^()]|\([^()]*\))*\)"
# ``__global__ [attrs] [qualifiers] void [attrs] name(params) {``: the bound sits before or after ``void`` (CUDA accepts both), and the real name follows it (53-T1)
_KERNEL = re.compile(rf"__global__(?:\s+{_ATTR}|\s+\w+)*?\s+void(?:\s+{_ATTR})*\s+(\w+)\s*\((.*?)\)\s*\{{", re.DOTALL)
_TEMPLATED = ("{REAL}",)
_F32_NAME = re.compile(r"(?i)f32|fp32|float")
_ALIAS = r"(?:typedef\s+{ctype}\s+(\w+)\s*;|#\s*define\s+(\w+)\s+{ctype}\s*(?:\n|$)|using\s+(\w+)\s*=\s*{ctype}\s*;)"


def _pointer_pattern(code: str, ctype: str) -> "re.Pattern[str]":
    """A parameter that is ``ctype*`` / ``ctype const*`` / ``ctypeN*`` / ``ctype name[]``.

    It is spelled with *ctype* itself or with a ``typedef`` / ``#define`` / ``using`` alias of it declared in *code* (53-T10).
    """
    spellings = [ctype + "[234]?"]
    for found in re.finditer(_ALIAS.format(ctype=ctype), code):
        spellings.extend(re.escape(name) for name in found.groups() if name)
    word = "(?:" + "|".join(spellings) + ")"
    return re.compile(rf"\b{word}(?:\s+const)?\s*\*|\b{word}\s+(?:const\s+)?\w+\s*\[\s*\]")


def _param_names(params: str, pattern: "re.Pattern[str]") -> list[str]:
    """The names of the parameters of one kernel signature that match *pattern* (``const double* __restrict__ x`` gives ``x``)."""
    names = []
    for part in params.split(","):
        if pattern.search(part):
            words = re.findall(r"\w+", re.sub(r"__restrict__|\bconst\b", " ", part))
            names.append(words[-1] if words else "?")
    return names


def _unit_findings(unit: KernelUnit, rel: str, py_lines: list[str], include_float: bool, float32_module: bool = False) -> list[Finding]:
    code = strip_comments(unit.text)
    out: list[Finding] = []
    for match in _KERNEL.finditer(code):
        name, params = match.group(1), match.group(2)
        if any(token in params for token in _TEMPLATED):
            continue
        offset = code.count("\n", 0, match.start())
        for rule, ctype in ((RULE_DOUBLE, "double"), (RULE_FLOAT, "float")):
            if rule == RULE_FLOAT and (not include_float or _F32_NAME.search(name) or float32_module):
                continue
            pattern = _pointer_pattern(code, ctype)
            names = _param_names(params, pattern)
            if names and not kernel_marked(unit, py_lines, MARKER, offset):
                out.append(
                    Finding(
                        rel,
                        unit.line + offset,
                        rule,
                        f"kernel `{name}` takes `{ctype}*` parameter(s) {', '.join(names)} with no `{{REAL}}` template: a buffer of another element type is read past its end or as the wrong values; "
                        "template the value type or mark `// dtype-ok: <reason>`",
                    )
                )
    return out


def _probe_findings(tree: ast.Module, rel: str, py_lines: list[str]) -> list[Finding]:
    """``"float" if X.dtype == <float32> else "double"`` selectors whose ``X`` the module never passes to a launch tuple by name."""
    named = {
        unparse_stable(el)
        for call in nodes_of(tree, ast.Call)
        for arg in call.args
        if isinstance(arg, ast.Tuple)
        for el in arg.elts
        if isinstance(el, (ast.Name, ast.Attribute))
    }
    out: list[Finding] = []
    for fn in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        for node in nodes_of(fn, ast.IfExp):
            if not (
                isinstance(node, ast.IfExp)
                and isinstance(node.test, ast.Compare)
                and isinstance(node.test.left, ast.Attribute)
                and node.test.left.attr == "dtype"
                and isinstance(node.body, ast.Constant)
                and node.body.value == "float"
                and isinstance(node.orelse, ast.Constant)
                and node.orelse.value == "double"
            ):
                continue
            probed = unparse_stable(node.test.left.value)
            if probed in named or has_marker(py_lines, MARKER, *own_lines(node)):
                continue
            out.append(
                Finding(
                    rel,
                    node.lineno,
                    RULE_PROBE,
                    f"in `{fn.name}` the kernel type follows `{probed}.dtype` but `{probed}` is never a launch argument by name: probe the buffer that is launched, not an array cast before the launch",
                )
            )
    return out


def _can_find(source: str) -> bool:
    """Whether the text can hold either finding: a kernel signature needs ``__global__`` in a string, a type probe needs ``dtype``, ``"float"`` and ``"double"``."""
    return "__global__" in source or ("dtype" in source and "float" in source and "double" in source)


def _find_check(
    root: Union[str, Path],
    *,
    include_advisory: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    out: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        text = spelled_out(parsed.source)
        if not _can_find(text):
            return
        py_lines = parsed.lines
        aliases = ImportAliases.from_tree(parsed.tree)
        float32_module = "float32" in text  # the module says it deals in float32 buffers: its `float*` kernels are deliberate (53-T13)
        for unit in kernel_units(parsed.tree, aliases):
            out.extend(_unit_findings(unit, parsed.rel, py_lines, include_advisory, float32_module))
        out.extend(_probe_findings(parsed.tree, parsed.rel, py_lines))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(out, key=lambda f: (f.path, f.line, f.rule))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_cuda_kernel_pointer_types(
    root: Union[str, Path],
    *,
    include_advisory: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every untemplated pointer parameter in a CUDA kernel string and every kernel-type probe off the launched buffer under *root*.

    Sorted by path and line. Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed
    (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(root, include_advisory=include_advisory, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


def _assert_check(
    root: Union[str, Path],
    *,
    include_advisory: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "template the value type on {REAL} (sums and statistics on {ACC}) and compile one module per type from the launched buffer dtype; `// dtype-ok: <reason>` when float64 is deliberate"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="cuda_kernel_pointer_types", refresh_command="PY_CI_SHARED_REFRESH=cuda_kernel_pointer_types")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} CUDA kernel pointer-type finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, include_advisory=include_advisory, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_cuda_kernel_pointer_types(
    root: Union[str, Path],
    *,
    include_advisory: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any untemplated ``double*`` kernel parameter or off-buffer type probe (and on ``float*`` with *include_advisory*).

    With *baseline_path*, fail only on findings the baseline does not accept.
    """
    run_check(
        _assert_check(
            root,
            include_advisory=include_advisory,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
