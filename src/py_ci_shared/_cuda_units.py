"""The CUDA kernel strings of a Python file, for the gates that read them: each with the line it starts on, without its comments, and whether a marker accepts it."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Sequence
from typing import Optional
from ._core import ImportAliases, child_nodes
from ._core import walk as shared_walk
from ._core.markers import has_marker
from ._core.shared_helpers import assigned_names
from ._core.shared_helpers import module_constants
from collections.abc import Iterable
from ._core.vocabulary import CUPY_NAMES
from ._core.node_index import nodes_of

_KERNEL_CLASSES = frozenset({"RawKernel", "RawModule", "ElementwiseKernel", "ReductionKernel"})


_NAME_SUFFIXES = ("_SRC", "_KERNEL", "_CODE")


_PLACEHOLDER = "__PLACEHOLDER__"


# one left-to-right pass, so a ``//`` inside a string is text and a quote inside a comment is prose
_TOKEN = re.compile(r"/\*.*?\*/|//[^\n]*|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.[^'\n]*|[^'\\\n])'", re.DOTALL)


def _blank(match: "re.Match[str]") -> str:
    """A comment becomes as many newlines as it held (line numbers inside the kernel stay exact); a string literal becomes ``""`` and a character literal ``0``."""
    text = match.group(0)
    if text.startswith("/"):
        return "\n" * text.count("\n")
    return '""' if text[0] == '"' else "0"


def strip_comments(text: str) -> str:
    """*text* without C comments and without the content of string and character literals (``printf("a long way")`` is text, not a type)."""
    return _TOKEN.sub(_blank, text)


def _static_text(node: ast.AST, constants: dict[str, ast.AST]) -> Optional[str]:
    """The text of a string expression built from literals (``+``, f-strings, implicit concatenation), else ``None``."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            piece = _static_text(value, constants) if isinstance(value, ast.Constant) else _PLACEHOLDER
            parts.append(piece if piece is not None else _PLACEHOLDER)
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _static_text(node.left, constants), _static_text(node.right, constants)
        if left is not None and right is not None:
            return left + right
        return None
    if isinstance(node, ast.Name) and node.id in constants:
        return _static_text(constants[node.id], {})
    return None


def _kernel_class_call(node: ast.AST, aliases: ImportAliases) -> bool:
    if not isinstance(node, ast.Call):
        return False
    qualified = aliases.qualified_name(node) or ""
    parts = qualified.split(".")
    return parts[-1] in _KERNEL_CLASSES and parts[0] == "cupy"


class KernelUnit:
    """One kernel source string: its text, where it starts, and the statement it sits in."""

    def __init__(self, text: str, node: ast.AST, stmt: ast.AST) -> None:
        self.text = text
        self.line = getattr(node, "lineno", 1)
        self.stmt_first = getattr(stmt, "lineno", self.line)
        self.stmt_last = getattr(stmt, "end_lineno", None) or self.stmt_first


def _declared_sources(node: ast.AST, aliases: ImportAliases) -> Iterator[tuple[ast.expr, bool]]:
    """``(expression, is_certainly_kernel_source)`` for a ``*_SRC``-style assignment and for every argument of a cupy kernel class."""
    source = next((value for name, value in assigned_names(node) if name.upper().endswith(_NAME_SUFFIXES)), None)
    if source is not None:
        yield source, False
    if isinstance(node, ast.Call) and _kernel_class_call(node, aliases):
        for arg in [*node.args, *(k.value for k in node.keywords)]:
            yield arg, True


def _is_text_expression(node: ast.AST) -> bool:
    return isinstance(node, (ast.Constant, ast.JoinedStr)) or (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add))


def _emit(tree: ast.Module, constants: dict[str, ast.AST], seen: set[int], expr: ast.AST, stmt: ast.AST, force: bool) -> Iterator[KernelUnit]:
    """One unit for *expr* when it is kernel source (always when *force*, else only when it holds ``__global__``), once per string."""
    text = _static_text(expr, constants)
    if text is None or (not force and "__global__" not in text):
        return
    target = constants.get(expr.id, expr) if isinstance(expr, ast.Name) else expr
    if id(target) in seen:
        return
    seen.add(id(target))
    yield KernelUnit(text, target, stmt if target is expr else _statement_of(tree, target) or stmt)


def _may_hold_a_kernel(tree: ast.Module, aliases: ImportAliases) -> bool:
    """Whether the module has the word that every kernel has, or gives a text to a kernel class: without either no expression of it is a unit."""
    if any(isinstance(node.value, str) and "__global__" in node.value for node in nodes_of(tree, ast.Constant)):
        return True
    return any(_kernel_class_call(call, aliases) for call in nodes_of(tree, ast.Call))


def kernel_units(tree: ast.Module, aliases: ImportAliases) -> Iterator[KernelUnit]:
    return _units_of(tree, aliases) if _may_hold_a_kernel(tree, aliases) else iter(())


def _units_of(tree: ast.Module, aliases: ImportAliases) -> Iterator[KernelUnit]:
    constants = module_constants(tree)
    seen: set[int] = set()

    def emit(expr: ast.AST, stmt: ast.AST, force: bool) -> Iterator[KernelUnit]:
        return _emit(tree, constants, seen, expr, stmt, force)

    def visit(node: ast.AST, stmt: ast.AST) -> Iterator[KernelUnit]:
        if isinstance(node, ast.stmt):
            stmt = node
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return  # a bare string statement is a docstring, never kernel source
        for expr, force in _declared_sources(node, aliases):
            yield from emit(expr, stmt, force)
        if _is_text_expression(node):
            if id(node) in seen:
                return
            before = len(seen)
            yield from emit(node, stmt, False)
            if len(seen) != before:
                return  # the whole expression was one unit; its operand strings are not separate units
        for child in child_nodes(node):
            yield from visit(child, stmt)

    yield from visit(tree, tree)


def _statement_of(tree: ast.Module, target: ast.AST) -> Optional[ast.AST]:
    for node in shared_walk(tree):
        if isinstance(node, ast.stmt) and any(child is target for child in shared_walk(node)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return node
    return None


def statement_marked(unit: KernelUnit, py_lines: Sequence[str], marker: str) -> bool:
    """``# <marker>: <reason>`` at the Python statement that holds the kernel: on its first or last line, on the line where the string starts, or
    directly above one of them."""
    return any(has_marker(py_lines, marker, number) for number in sorted({unit.stmt_first, unit.line, unit.stmt_last}))


def kernel_marked(unit: KernelUnit, py_lines: Sequence[str], marker: str, offset: Optional[int] = None) -> bool:
    """``// <marker>: <reason>`` in the kernel text, on the 0-based line *offset* or directly above it (anywhere without an *offset*), or a
    marker of the whole kernel (:func:`statement_marked`)."""
    lines = unit.text.split("\n")
    first, last = (1, len(lines)) if offset is None else (offset + 1, offset + 1)
    return has_marker(lines, marker, first, last, comment="//") or statement_marked(unit, py_lines, marker)


def int_literal(node: ast.AST) -> Optional[int]:
    """The integer a node is made of alone: a literal, ``int(<literal expression>)`` or ``+ - * //`` over such literals (``(2 * 128,)`` is a literal block size spelled with arithmetic); ``None`` otherwise."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "int" and len(node.args) == 1 and not node.keywords:
        return int_literal(node.args[0])
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.FloorDiv)):
        left, right = int_literal(node.left), int_literal(node.right)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        return left // right if right else None
    return None


def launch_bindings(nodes: "Iterable[ast.AST]") -> "dict[str, Optional[int]]":
    """``{name: integer literal}`` for every name that the assignments among *nodes* bind exactly once, to an integer literal; a name bound twice, or
    to anything else, maps to ``None``."""
    seen: "dict[str, list[Optional[int]]]" = {}
    for node in nodes:
        for name, value in assigned_names(node):
            seen.setdefault(name, []).append(int_literal(value))
    return {name: (values[0] if len(values) == 1 else None) for name, values in seen.items()}


def is_launch(call: ast.Call) -> bool:
    """``kernel((grid...), (block...), (args...))``: the grid and the block hold sizes, so a string or float constant among them (``itertools.product(("a", "b"), (3, 5), ...)``) is not a launch."""
    return (
        len(call.args) >= 3
        and isinstance(call.args[0], ast.Tuple)
        and isinstance(call.args[1], ast.Tuple)
        and bool(call.args[1].elts)
        and isinstance(call.args[2], (ast.Tuple, ast.List))
        and not any(isinstance(e, ast.Constant) and not isinstance(e.value, int) for e in (*call.args[0].elts, *call.args[1].elts))
    )


_ARRAY_MODULES = CUPY_NAMES | {"np", "numpy", "jnp", "torch", "pd", "pandas", "itertools"}


def launch_block(call: ast.Call) -> "Optional[tuple[list[ast.AST], bool]]":
    """``(block elements, strict)`` when *call* is a launch, else ``None``.

    Strict is the shape ``f((grid...), (block...), (args...))``. A loose launch is what the strict test missed, found in the repository this gate was written for: ``kern(grid, (256,), (x,))`` with the grid in a
    variable, ``kern((n,), (256,), args)`` with the arguments built first, and a numba launch ``kern[blocks, 256](x)``. A loose launch is reported only for a block of at least 32 threads, and a call on a numpy or
    cupy module (``np.zeros(n, (256,), dtype)``) is never one."""
    func = call.func
    if isinstance(func, ast.Subscript) and isinstance(func.slice, ast.Tuple) and len(func.slice.elts) >= 2:
        block = func.slice.elts[1]
        return (list(block.elts) if isinstance(block, ast.Tuple) else [block]), False
    if len(call.args) < 3:
        return None
    if is_launch(call):
        return list(call.args[1].elts), True  # type: ignore[attr-defined]
    if (
        len(call.args) >= 3
        and isinstance(call.args[1], ast.Tuple)
        and 1 <= len(call.args[1].elts) <= 3
        and not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in _ARRAY_MODULES)
        and not any(
            isinstance(e, ast.Constant) and not isinstance(e.value, int)
            for e in (*(call.args[0].elts if isinstance(call.args[0], ast.Tuple) else ()), *call.args[1].elts)
        )
    ):
        return list(call.args[1].elts), False
    return None
