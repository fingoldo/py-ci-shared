"""The CUDA kernel source strings of a package, found by AST, so an offline compile check builds every kernel the code can build.

An offline NVRTC/ptxas check needs the kernel text before it can compile anything. Kernels live in Python string constants that each module fills in its own way
(``{REAL}`` placeholders, ``%NAME%`` templates, ``.replace`` or ``render`` calls, f-strings, sums of sources), so the text is read from the syntax tree, never
by importing the module: no import side effects, no GPU needed, and the same corpus on a machine without CUDA.

* :func:`find_cuda_kernel_sources` returns ``{"<key base path>::NAME": source}`` for every assignment whose value holds a string literal containing
  ``__global__``: a plain constant, a literal wrapped in a call (``render(...)``, ``.replace(...)``), a concatenation, an f-string (each interpolation becomes
  the placeholder ``{__FSTRING__}``), a class attribute (``self.SRC = ...``, keyed by the attribute name), an entry (``SOURCES["scan"] = ...``, keyed
  ``SOURCES[scan]``), one of several names (``A, B = ..., ...``) and an assignment inside a function (several modules build their source at call time). When the
  value holds more than one kernel literal (a dict of kernels, a sum of sources) each gets its own key: ``NAME``, ``NAME#2``, ``NAME#3``, so none is lost to the
  first.
* :func:`module_str_constant` reads one module-level string constant by name (a ``__device__`` helper that production compiles in front of a kernel).

* A kernel that is written out anywhere else is keyed by the enclosing function name (``<module>`` at module level), with ``#2``, ``#3`` for further ones in the
  same function: the argument of a ``RawKernel`` / ``RawModule`` call that is not itself the value of an assignment (``return cp.RawKernel(<triple-quoted text>,
  "k")``, audit 53-T6), the text that a function returns, a default value. In ``"__global__ void " + name + "(...) {...}"`` each operand that is no literal
  becomes ``{__FSTRING__}``.
* A concatenation whose operands are string literals and module-level string constants (``SRC = HEAD + BODY``) is one source: the operands are joined, so the
  kernel is not truncated to the literal that holds ``__global__``. A concatenation with an operand this reader cannot resolve (an attribute of another module,
  a call) keeps the literals it has.

Not found: a kernel assembled from non-literal parts only, a source in a file under an *exclude* path part (benchmarks, prototypes), and the body of an
``ElementwiseKernel`` or a ``ReductionKernel``: cupy writes the kernel around it, so it cannot be compiled alone.

Usage in a consumer's meta test::

    from py_ci_shared.cuda_kernel_sources import find_cuda_kernel_sources, module_str_constant

    SOURCES = find_cuda_kernel_sources("src/pkg", exclude=("_benchmarks",), key_base="src", min_files=300)
    helper = module_str_constant("src/pkg/feature/_device_helpers.py", "HELPERS_SRC")
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Optional, Union

from ._core import nodes_of, parent_of, parse_file, scan_python
from ._core.shared_helpers import ASSIGNMENTS, assigned, final_name, target_parts
from ._core.source import spelled_out
from ._core.unparse import unparse_stable

__all__ = ["find_cuda_kernel_sources", "module_str_constant"]

_MARK = "__global__"
_HOLE = "{__FSTRING__}"  # stands for a part of a text that is not known here
#: A kernel with its body: a header alone, a pattern (``__global__\\s+void``) and a message are none.
_DEFINITION = re.compile(r"__global__(?:[^;{\\]|\{\w+\})*\{(?!\w+\})")


def _target_name(target: ast.expr) -> str:
    """The name in the key of what *target* gets.

    ``SRC`` for ``SRC`` and ``self.SRC``, ``SOURCES[scan]`` for ``SOURCES["scan"]``, the first one for ``A, B = f()``.
    """
    target = target_parts(target)[0]
    if not isinstance(target, ast.Subscript):
        return final_name(target) or unparse_stable(target)
    entry = target.slice
    name = entry.value if isinstance(entry, ast.Constant) and isinstance(entry.value, str) else unparse_stable(entry)
    return f"{_target_name(target.value)}[{name}]"


def _literal_nodes(value: ast.AST) -> "list[tuple[ast.expr, str]]":
    """``(node, text)`` of every string literal in *value* that holds a kernel: constants as written, f-strings with each interpolation replaced by ``{__FSTRING__}``."""
    literals: "list[tuple[ast.expr, str]]" = []
    pieces: "set[int]" = set()  # the constant parts of an f-string are no texts of their own
    for sub in nodes_of(value, ast.Constant, ast.JoinedStr):
        if isinstance(sub, ast.JoinedStr):
            pieces.update(map(id, sub.values))
        text = _text(sub)
        if _MARK in text and id(sub) not in pieces:
            literals.append((sub, text))
    return literals


def _text(node: ast.AST) -> str:
    """The text of a literal, of an f-string and of a sum of texts, ``{__FSTRING__}`` for each part that is none of these."""
    if isinstance(node, ast.Constant):
        return str(node.value) if isinstance(node.value, str) else _HOLE
    if isinstance(node, ast.JoinedStr):
        return "".join(map(_text, node.values))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _text(node.left) + _text(node.right)
    return _HOLE


def _module_strings(tree: ast.Module) -> "dict[str, str]":
    """``{NAME: text}`` for every module-level ``NAME = "literal"`` (a name bound more than once, or to anything else, is dropped: its value depends on the position)."""
    values: "dict[str, list[Optional[str]]]" = {}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            literal = node.value.value if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str) else None
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    values.setdefault(target.id, []).append(literal)
    return {name: vs[0] for name, vs in values.items() if len(vs) == 1 and vs[0] is not None}


def _concatenation(value: ast.AST, consts: "dict[str, str]") -> "Optional[str]":
    """The joined text of ``a + b + c`` when it names at least one module constant and every operand is a string literal or such a constant; else ``None``."""
    if not (isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add)):
        return None
    parts: "list[str]" = []
    named = False

    def walk(node: ast.AST) -> bool:
        nonlocal named
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return walk(node.left) and walk(node.right)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            parts.append(node.value)
            return True
        if isinstance(node, ast.Name) and node.id in consts:
            parts.append(consts[node.id])
            named = True
            return True
        return False

    return "".join(parts) if walk(value) and named else None


#: Of several targets a plain name gives the key, then an attribute.
_KEY_FROM = {ast.Name: 0, ast.Attribute: 1}


def _assignment_sources(tree: ast.Module, shown: str, taken: "set[int]") -> "dict[str, str]":
    """Kernel sources held by assignments (``NAME = ...``, ``self.NAME = ...``, ``TABLE["k"] = ...``); the literal nodes read are added to *taken*."""
    found: "dict[str, str]" = {}
    consts = _module_strings(tree)
    read: "set[int]" = set()
    for node in nodes_of(tree, *ASSIGNMENTS):
        for target, value in sorted(assigned(node), key=lambda pair: _KEY_FROM.get(type(pair[0]), len(_KEY_FROM))):
            if id(value) in read:  # the second target of ``K = self.kernel = ...``
                continue
            read.add(id(value))
            literals = [(lit, text) for lit, text in _literal_nodes(value) if id(lit) not in taken]
            taken.update(id(lit) for lit, _text in literals)
            joined = _concatenation(value, consts)
            texts = [joined] if joined is not None and _MARK in joined else [text for _lit, text in literals]
            for i, text in enumerate(texts):
                found.setdefault(f"{shown}::{_target_name(target)}" + (f"#{i + 1}" if i else ""), text)
    return found


def _other_sources(tree: ast.Module, shown: str, taken: "set[int]", found: "dict[str, str]") -> None:
    """Add the kernels that are written out anywhere else (not already read from an assignment), keyed by the enclosing function."""
    owner: "dict[int, str]" = {}
    for fn in sorted(nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef), key=lambda f: (f.lineno, f.col_offset)):
        for sub in nodes_of(fn, ast.Constant, ast.JoinedStr):
            owner[id(sub)] = fn.name  # the innermost function wins: it starts later than the one around it
    for lit, text in _literal_nodes(tree):
        whole = _whole_sum(lit, tree)
        if id(lit) in taken or isinstance(parent_of(tree, whole), ast.Expr):  # a docstring, or a kernel that is switched off
            continue
        taken.update(id(part) for part, _text in _literal_nodes(whole))
        if whole is not lit:
            text = _text(whole)
        if not _DEFINITION.search(text):
            continue
        stem = f"{shown}::{owner.get(id(lit), '<module>')}"
        key, n = stem, 1
        while key in found:
            n += 1
            key = f"{stem}#{n}"
        found[key] = text


def _whole_sum(node: ast.AST, tree: ast.Module) -> ast.AST:
    """The outermost ``a + b + c`` that *node* is an operand of, *node* itself when there is none."""
    above = parent_of(tree, node)
    while isinstance(above, ast.BinOp) and isinstance(above.op, ast.Add):
        node, above = above, parent_of(tree, above)
    return node


def _tree_sources(tree: ast.Module, shown: str) -> "dict[str, str]":
    """The kernel sources of one parsed file, keyed ``<shown>::NAME``: assignments first, then the kernels written out anywhere else."""
    taken: "set[int]" = set()
    found = _assignment_sources(tree, shown, taken)
    _other_sources(tree, shown, taken, found)
    return found


def find_cuda_kernel_sources(
    root: Union[str, Path],
    *,
    exclude: "Iterable[str]" = (),
    key_base: "Optional[Union[str, Path]]" = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "dict[str, str]":
    """``{"<path>::NAME": source}`` for every kernel text under *root*, in path order.

    The path in a key is relative to *key_base* (default: *root*), posix separators; the same name twice in a file keeps the first source. *exclude* names path parts (``("_benchmarks",)``) out of scope.
    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*): an extractor that cannot read the code
    must not report it as kernel-free.
    """
    base = Path(root) if key_base is None else Path(key_base)
    scan = scan_python(root, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    skip = tuple(exclude)
    found: "dict[str, str]" = {}
    for parsed in scan:
        if _MARK not in spelled_out(parsed.source) or any(part in parsed.rel.split("/") for part in skip):
            continue
        shown = (Path(root) / parsed.rel).resolve().relative_to(base.resolve()).as_posix()
        for key, literal in _tree_sources(parsed.tree, shown).items():
            found.setdefault(key, literal)
    return dict(sorted(found.items()))


def module_str_constant(path: Union[str, Path], name: str) -> str:
    """The module-level string constant *name* of the file *path*, read by AST.

    Raises ``KeyError`` naming the file and the constant when it is not assigned a plain string at module level (an annotated assignment counts, a computed value does not).
    """
    file = Path(path)
    for node in parse_file(file).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            if any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
                return node.value.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            if isinstance(node.target, ast.Name) and node.target.id == name:
                return node.value.value
    raise KeyError(f"{file}::{name}")
