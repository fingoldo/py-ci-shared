"""CUDA kernel source strings must use explicit 64-bit integer types for element indices and offsets.

Kernel source kept in a Python string (``cupy.RawKernel``/``RawModule``/``ElementwiseKernel``/``ReductionKernel``, or a
constant named ``*_SRC``/``*_KERNEL``/``*_CODE`` holding ``__global__``) is C, and C integer widths depend on the platform:

* ``cuda-platform-long`` (hard): the C type ``long``, signed or ``unsigned``. NVRTC on Windows (LLP64) compiles ``long`` as
  4 bytes, so ``const float* row = X + (long)i * n_cols;`` and ``long off = (long)level * width;`` silently wrap once the
  array passes 2**31 elements: an illegal memory address or garbage output, while the same kernel is correct on Linux and
  on every small test array. Spell it ``long long``, ``size_t`` or ``int64_t``. ``long long``, ``unsigned long long`` and
  ``long double`` are not reported. Strings built by f-string or ``+`` of literals count (a ``{placeholder}`` is opaque),
  and a module constant passed to a cupy kernel class counts whatever its name.
* ``cuda-int-index-product`` (advisory): ``int idx = n_rows * n_cols;``, an ``int`` initialised by a product of two
  non-literal operands, where the variable's name reads as an index or offset (``idx``, ``index``, ``off``, ``pos``,
  ``row``, ``col``, ``ptr``, ``addr``, ``base``, ``stride``, ``start``, ``gid``, ``elem``, ``slot``). The product is
  computed in 32 bits, so it overflows at 2**31 elements. Cast one operand (``(long long)n_rows * n_cols``) or declare
  the variable wide. Not reported: the standard grid index ``blockIdx.x * blockDim.x + threadIdx.x``, a product with a
  64-bit cast in it, a product inside a subscript (``int v = a[i * n + j]``), and a variable named for a size or a bin
  count (``int joint_size = nbx * nby;`` is bounded by shared memory, not by the array length). Known false positive:
  an index-named variable whose factors are both small and bounded; suppress it.

The same advisory rule covers a WIDE variable (``size_t idx = n * m;``, ``long long off = rows * cols;``) whose initialiser multiplies two operands that are
both declared ``int``/``unsigned``/``int32_t`` in the kernel or are grid builtins (``size_t pos = blockIdx.x * n_cols;``): the product is formed in 32 bits and only
then widened (finding 53-T10). A wide cast, a literal, a wide operand or a size-named variable keeps it quiet.

Suppression: ``// width-ok: <reason>`` on the offending line (or the line above it) inside the kernel string, or
``# width-ok: <reason>`` on the first or last line of the Python statement holding the string. The reason must not be empty
(finding 53-T9: a bare ``// width-ok:`` does not suppress). C comments and the content of string literals are not scanned, so a
``long`` in prose or in ``printf("a long way")`` is not a finding (53-T10).

Usage in a consumer's meta test::

    from py_ci_shared.cuda_kernel_integer_width import assert_cuda_kernel_integer_width

    def test_cuda_kernels_use_64bit_types():
        assert_cuda_kernel_integer_width("src", min_files=50)
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Baseline, Finding, ImportAliases
from ._core.source import spelled_out, text_lines
from ._cuda_units import _KERNEL_CLASSES, KernelUnit, strip_comments, kernel_units, kernel_marked
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = ["RULE_LONG", "RULE_PRODUCT", "MARKER", "assert_cuda_kernel_integer_width", "find_cuda_kernel_integer_width"]

RULE_LONG = "cuda-platform-long"
RULE_PRODUCT = "cuda-int-index-product"
MARKER = "width-ok:"
_KERNEL_WORDS = ("__global__", *sorted(_KERNEL_CLASSES))
_LONG_WORD = re.compile(r"\blong\b")
_LONG_PAIR = re.compile(r"\blong\s+(?:long|double)\b")
_INDEX_NAME = re.compile(r"(?i)idx|index|off|pos|row|col|ptr|addr|base|stride|start|gid|elem|slot")
_INT_INIT = re.compile(r"\bint\s+(\w+)\s*=\s*([^;{}]*);")
_WIDE_INIT = re.compile(r"\b((?:unsigned\s+)?(?:long\s+long|size_t|int64_t|uint64_t|ptrdiff_t|ssize_t))\s+(\w+)\s*=\s*([^;{}]*);")
_INT_TYPE = r"(?:unsigned\s+)?(?:int|int32_t|uint32_t)"
_INT_NAME = re.compile(rf"\b{_INT_TYPE}\s+(?:const\s+)?(?:__restrict__\s+)?(\w+)")
_INT_LIST = re.compile(rf"\b{_INT_TYPE}\s+(\w+(?:\s*=[^,;(){{}}]*)?(?:\s*,\s*\w+(?:\s*=[^,;(){{}}]*)?)*)\s*;")
_WIDE_CAST = re.compile(r"\(\s*(?:unsigned\s+)?(?:long\s+long|size_t|int64_t|uint64_t|ptrdiff_t|ssize_t|std::size_t)\s*\)")
_GRID_BUILTINS = ("threadIdx", "blockIdx", "blockDim", "gridDim")
_LEFT_OPERAND = re.compile(r"([\w.]+|\)|\])\s*$")
_RIGHT_OPERAND = re.compile(r"^\s*([\w.]+|\()")


def _split_products(expr: str) -> Iterator[tuple[str, str]]:
    """``(left operand, right operand)`` for each binary ``*`` in *expr* (``**`` and a leading dereference excluded)."""
    for match in re.finditer(r"\*", expr):
        start = match.start()
        if expr[start - 1 : start] == "*" or expr[start + 1 : start + 2] == "*":
            continue
        left, right = _LEFT_OPERAND.search(expr[:start]), _RIGHT_OPERAND.match(expr[start + 1 :])
        if left and right:
            yield left.group(1), right.group(1)


def _is_literal(operand: str) -> bool:
    return operand[0].isdigit()


def _builtin_only(operand: str) -> bool:
    return operand.startswith(_GRID_BUILTINS)


def _outside_brackets(expr: str) -> str:
    """*expr* with every ``[...]`` subscript emptied: a product inside an index is not the value the variable holds."""
    out, depth = [], 0
    for char in expr:
        if char == "[":
            depth += 1
            out.append(char)
        elif char == "]":
            depth = max(0, depth - 1)
            out.append(char)
        elif depth == 0:
            out.append(char)
    return "".join(out)


def _declarators(expr: str) -> list[str]:
    """Split ``a = 1, b = x * y`` initialisers at top-level commas (the first declarator's ``name =`` is already cut off)."""
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    for char in expr:
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return [part.split("=", 1)[1] if i and "=" in part else part for i, part in enumerate(parts)]


def _declared(first_name: str, expr: str) -> list[tuple[str, str]]:
    """``(name, initialiser)`` for each declarator of ``int first_name = expr;`` (``int a = 1, b = x * y;`` has two)."""
    parts = _declarators(expr)
    names = [first_name]
    for part in re.split(r",(?![^()\[\]]*[)\]])", expr)[1:]:
        found = re.match(r"\s*(\w+)\s*=", part)
        names.append(found.group(1) if found else "")
    return list(zip(names, parts))


def _declarator_product(expr: str) -> bool:
    """Does an initialiser multiply two non-literal operands, outside any subscript and with no 64-bit cast?"""
    if _WIDE_CAST.search(expr):
        return False
    expr = _outside_brackets(expr)
    for left, right in _split_products(expr):
        if _is_literal(left) or _is_literal(right) or (_builtin_only(left) and _builtin_only(right)):
            continue
        return True
    return False


def _int_names(code: str) -> set[str]:
    """The names declared ``int`` / ``unsigned`` / ``int32_t`` / ``uint32_t`` in *code* (parameters, locals and comma lists)."""
    names = set(_INT_NAME.findall(code))
    for group in _INT_LIST.findall(code):
        for part in group.split(","):
            found = re.match(r"\s*(\w+)", part)
            if found:
                names.add(found.group(1))
    return names


def _int_product(expr: str, int_names: set[str]) -> bool:
    """Does an initialiser of a WIDE variable multiply two operands that are both 32-bit (a declared ``int`` or a grid builtin), with no 64-bit cast?"""
    if _WIDE_CAST.search(expr):
        return False
    for left, right in _split_products(_outside_brackets(expr)):
        if _is_literal(left) or _is_literal(right) or (_builtin_only(left) and _builtin_only(right)):
            continue
        if all(operand in int_names or _builtin_only(operand) for operand in (left, right)):
            return True
    return False


def _wide_product_hits(code: str) -> list[tuple[int, str]]:
    """``(line offset, message)`` for each WIDE variable initialised by a product of two 32-bit ints (``size_t idx = n * m;``)."""
    names, out = _int_names(code), []
    for match in _WIDE_INIT.finditer(code):
        for name, init in _declared(match.group(2), match.group(3)):
            if _INDEX_NAME.search(name) and _int_product(init, names):
                expr = " ".join(init.split())[:80]
                out.append(
                    (
                        code.count(chr(10), 0, match.start()),
                        f"`{match.group(1)} {name} = {expr}` widens a product computed in 32 bits (both operands are `int`); cast one operand to `long long`",
                    )
                )
    return out


def _unit_findings(unit: KernelUnit, rel: str, py_lines: list[str]) -> list[Finding]:
    code = strip_comments(unit.text)
    code_lines = code.split("\n")
    out: list[Finding] = []

    def add(rule: str, offset: int, message: str) -> None:
        if not kernel_marked(unit, py_lines, MARKER, offset):
            out.append(Finding(rel, unit.line + offset, rule, message))

    wide = {position for m in _LONG_PAIR.finditer(code) for position in (m.start(), m.end() - 4)}  # both words of `long long`
    for match in _LONG_WORD.finditer(code):
        if match.start() in wide:
            continue
        offset = code.count("\n", 0, match.start())
        snippet = code_lines[offset].strip()[:80]
        add(RULE_LONG, offset, f"C type `long` is 32 bits under NVRTC on Windows; use `long long`/`size_t`/`int64_t`: `{snippet}`")
    for match in _INT_INIT.finditer(code):
        for name, init in _declared(match.group(1), match.group(2)):
            if _INDEX_NAME.search(name) and _declarator_product(init):
                offset = code.count("\n", 0, match.start())
                expr = " ".join(init.split())[:80]
                add(RULE_PRODUCT, offset, f"`int {name} = {expr}` multiplies two sizes in 32 bits; cast one operand to `long long`")
    for offset, message in _wide_product_hits(code):
        add(RULE_PRODUCT, offset, message)
    return out


def _findings_in(parsed_tree: ast.Module, source: str, rel: str, aliases: ImportAliases) -> list[Finding]:
    py_lines = text_lines(source)
    out: list[Finding] = []
    for unit in kernel_units(parsed_tree, aliases):
        out.extend(_unit_findings(unit, rel, py_lines))
    return out


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    out: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        text = spelled_out(parsed.source)
        if not any(word in text for word in _KERNEL_WORDS):
            return  # a unit is an argument of a cupy kernel class or a string holding __global__: one of these words is in the text
        out.extend(_findings_in(parsed.tree, parsed.source, parsed.rel, ImportAliases.from_tree(parsed.tree)))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(out, key=lambda f: (f.path, f.line, f.rule))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_cuda_kernel_integer_width(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every platform-width ``long`` and every ``int`` index product in a CUDA kernel string under *root*.

    Sorted by path and line. Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError``
    for a file that cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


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
        if not include_advisory:
            found = [f for f in found if f.rule == RULE_LONG]
        guidance = "spell 64-bit indices `long long`/`size_t`/`int64_t` and cast one operand of an index product; `// width-ok: <reason>` for a deliberate 32-bit value"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="cuda_kernel_integer_width", refresh_command="PY_CI_SHARED_REFRESH=cuda_kernel_integer_width")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} CUDA kernel integer-width finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_cuda_kernel_integer_width(
    root: Union[str, Path],
    *,
    include_advisory: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any ``cuda-platform-long`` finding (and on ``cuda-int-index-product`` with *include_advisory*).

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
