"""A number that is missing is not printed as 0, and no 0 means "unknown".

A missing price that reads "0" is a free test, and a missing delay that reads "0 min" is an immediate answer. Two shapes:

* ``printed-default``: ``x.get(key, 0)`` or ``x.get(key) or 0`` that is itself the printed value: an argument of ``str``, ``escape`` or ``format``, or a
  field of an f-string, also through ``int``, ``float`` or ``round``. A zero that goes into a sum or a comparison is left alone,
  and so is a value that a name holds and that is read in a second place;
* ``second-meaning``: a comment that writes it down, "0.0 means unpriced". The value then has to be ``None``.

A name that counts something (``n_…``, ``num_…``, ``…_count``, ``…_total``, ``count``) is left alone: nothing counted is 0. A line with
``# zero is meant: reason`` on it or directly above is accepted.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ParsedFile, ScanResult
from ._core.aliases import ImportAliases
from ._core.node_index import nodes_of
from ._core.perfile import FileCheck, run_check
from ._gate_run import enforce_findings

__all__ = ["REFRESH_FLAG", "assert_zero_is_not_unknown", "find_zeros_for_unknown"]

GATE = "zero_is_not_unknown"
REFRESH_FLAG = "--refresh-zero-is-not-unknown-baseline"
RULE_PRINTED = "printed-default"
RULE_MEANING = "second-meaning"
_PRINTS = frozenset({"str", "escape", "format"})
_SAME_NUMBER = frozenset({"int", "float", "round"})
_COUNTS = re.compile(r"^(?:n|num)_|(?:^|_)(?:count|counts|total)$")
_MEANING = re.compile(
    r"(?<![\w.])0(?:\.0+)?\s*(?:means|is|reads\s+as|stands\s+for)\s+(?:an?\s+)?(?:unpriced|unknown|unmeasured|missing|not\s+(?:measured|stated|known|priced|given))\b",
    re.IGNORECASE,
)
_ACCEPTED = re.compile(r"#\s*zero is meant:\s*\S")


def _held(node: ast.AST, names: ImportAliases) -> Optional[ast.AST]:
    """*node*, or what the name *node* holds when it is written in one place."""
    return names.value_of(node) if isinstance(node, ast.Name) else node


def _is_zero(node: ast.AST, names: ImportAliases) -> bool:
    held = _held(node, names)
    return isinstance(held, ast.Constant) and type(held.value) in (int, float) and held.value == 0


def _defaulted_key(node: ast.AST, names: ImportAliases) -> Optional[str]:
    """The key of ``x.get("key", 0)`` or ``x.get("key") or 0``. With a variable for a key it is a table of counts."""
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and len(node.values) == 2 and _is_zero(node.values[1], names):
        call: ast.AST = node.values[0]
        zero = True
    else:
        call, zero = node, False
    if not (isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "get" and call.args):
        return None
    if not (zero or (len(call.args) == 2 and _is_zero(call.args[1], names))):
        return None
    key = _held(call.args[0], names)
    return key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else None


def _printed(tree: ast.Module) -> Iterator[ast.expr]:
    for call in nodes_of(tree, ast.Call):
        if (getattr(call.func, "id", None) or getattr(call.func, "attr", None)) in _PRINTS:
            yield from call.args
            yield from (keyword.value for keyword in call.keywords)
    for field in nodes_of(tree, ast.FormattedValue):
        yield field.value


def _behind(name: ast.Name, tree: ast.Module, names: ImportAliases) -> ast.expr:
    """What *name* holds when it is written once and read here alone. A name that is read twice may be compared before it is printed."""
    value = names.value_of(name)
    reads = [other for other in nodes_of(tree, ast.Name) if other.id == name.id and isinstance(other.ctx, ast.Load) and names.value_of(other) is value]
    return value if value is not None and len(reads) == 1 and not _COUNTS.search(name.id) else name


def _comments(source: str) -> Iterator[tuple[int, str]]:
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                yield token.start[0], token.string
    except (tokenize.TokenError, SyntaxError):  # best-effort: scan_python has parsed the file, so only its last comments can be missing
        return


def _of_file(file: ParsedFile) -> Iterator[Finding]:
    comments = list(_comments(file.source))
    accepted = {line for line, text in comments if _ACCEPTED.search(text)}
    seen: set[tuple[int, int]] = set()
    names = ImportAliases.from_tree(file.tree, scoped=True)
    for node in _printed(file.tree):
        while isinstance(node, ast.Call) and getattr(node.func, "id", None) in _SAME_NUMBER and node.args:
            node = node.args[0]
        if isinstance(node, ast.Name):
            node = _behind(node, file.tree, names)
        key = _defaulted_key(node, names)
        line, place = getattr(node, "lineno", 1), (getattr(node, "lineno", 1), getattr(node, "col_offset", 0))
        if key is None or _COUNTS.search(key) or place in seen or accepted & {line, line - 1}:
            continue
        seen.add(place)
        yield Finding(file.rel, line, RULE_PRINTED, f"{key} is printed as 0 when it is missing")
    for line, text in comments:
        if _MEANING.search(text) and not accepted & {line, line - 1}:
            yield Finding(file.rel, line, RULE_MEANING, f"a zero with a second meaning: {text.lstrip('# ')[:90]}")


def _find(root: Union[str, Path], use_git: Optional[bool]) -> tuple[list[Finding], ScanResult]:
    found: list[Finding] = []
    # the scan goes to the caller, who counts its files
    return run_check(FileCheck(root, lambda file: found.extend(_of_file(file)), lambda scan: (found, scan), min_files=0, use_git=use_git, keep_files=True))


def find_zeros_for_unknown(root: Union[str, Path], *, use_git: Optional[bool] = None) -> list[Finding]:
    """Every place under *root* where a missing number is printed as 0 or a 0 is said to mean something else."""
    return _find(root, use_git)[0]


def assert_zero_is_not_unknown(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
) -> None:
    """Fail on a missing number that is printed as 0, and on a 0 that stands for "unknown"."""
    findings, scan = _find(root, use_git)
    if allow_unparsed:
        scan.unparsed.clear()
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="keep a missing number as None and word it",
    )
