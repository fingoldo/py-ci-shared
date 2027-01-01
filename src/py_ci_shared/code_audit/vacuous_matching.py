"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from .._core.node_index import nodes_of
from .._core.scopes import functions_around
from .._core.shared_helpers import argument, value_behind
from .._core.source import code_text
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, _subscript_index, walk_nodes

__all__ = ["scan_vacuous_empty_pattern_match"]

# --- vacuous truth in a matching predicate --------------------------------------------------------
#
# `all(stem in text for stem in stems)` is True when `stems` is empty, so a matcher handed nothing
# matches everything. Confirmed instance (Autopsia, 2026-07-26): a content-stem splitter on `[^a-z]`
# reduced every Cyrillic surface form from a bilingual lexicon to `[]`, so every Russian synonym
# matched every English sentence in two textbooks. 155 of 191 review rows did not contain the term
# they were filed under; the published yield had to be withdrawn from 191 rows to 42.
#
# `any(...)` is deliberately NOT flagged. On an empty sequence it returns False -- the refusing
# direction -- so it fails closed. Flagging it would roughly triple the hit count for no defect.

# Matched as WORD-BOUNDED regexes, not with `in` against raw source: a plain substring test let any
# longer identifier starting with the variable's name satisfy the guard, so `if xs:` counted as a
# guard for `x` and silenced a real hit.
# ``assert {v}`` is how a test establishes it -- ``assert seen, "nothing was replayed"`` right before ``all(... in seen)``.
_GUARD_TEMPLATES = ("not {v}", "if {v}", r"len\({v}\)", r"bool\({v}\)", "{v} and ", "and {v}", "{v} or ", r"assert {v}[ \t]*(?:,|\n|$)")


#: Builtins that give back the items of their argument, so that nothing goes in and nothing comes out.
_KEEPS_ITEMS = frozenset({"sorted", "list", "set", "tuple", "frozenset", "iter", "reversed", "enumerate"})
_LITERALS = (ast.List, ast.Tuple, ast.Set, ast.Dict)
_COMPREHENSIONS = (ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.DictComp)


def _is_made_from(node: ast.expr, name: str) -> bool:
    """Whether *node* is *name* or takes its items from it (``sorted(name)``, ``{r.id for r in name}``): empty when *name* is."""
    while not isinstance(node, ast.Name):
        if isinstance(node, _COMPREHENSIONS):
            node = node.generators[0].iter
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _KEEPS_ITEMS and node.args:
            node = node.args[0]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("keys", "values", "items"):
            node = node.func.value
        else:
            return False
    return node.id == name


def _holds_something(node: ast.expr) -> bool:
    """Whether *node* is a collection with at least one item for sure: one written out, or one made for each number of ``range(4)``."""
    if isinstance(node, _COMPREHENSIONS):
        return all(not part.ifs and _holds_something(part.iter) for part in node.generators)
    if isinstance(node, ast.Call):
        bounds = [arg.value for arg in node.args if isinstance(arg, ast.Constant) and isinstance(arg.value, int)]
        whole = isinstance(node.func, ast.Name) and node.func.id == "range" and len(bounds) == len(node.args) in (1, 2)
        return whole and len(range(*bounds)) > 0
    items = node.keys if isinstance(node, ast.Dict) else getattr(node, "elts", [])
    return isinstance(node, _LITERALS) and any(item is not None and not isinstance(item, ast.Starred) for item in items)


def _needs_an_item(node: ast.AST, name: str) -> bool:
    """Whether *node* fails, or is false, for an empty *name*: ``name[0]``, ``next(r for r in name)``, ``max(name)``, ``sorted(name) == ["a"]``."""
    if isinstance(node, ast.Subscript):
        index = _subscript_index(node)
        number = index.operand if isinstance(index, ast.UnaryOp) else index
        return isinstance(number, ast.Constant) and isinstance(number.value, int) and _is_made_from(node.value, name)
    if isinstance(node, ast.Call):
        one = isinstance(node.func, ast.Name) and node.func.id in ("next", "max", "min") and len(node.args) == 1 and not argument(node, 1, "default")
        return one and _is_made_from(node.args[0], name)
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq):
        left, right = node.left, node.comparators[0]
        return (_is_made_from(left, name) and _holds_something(right)) or (_is_made_from(right, name) and _holds_something(left))
    return False


def _is_guarded(name: str, function_source: str, module_source: str) -> bool:
    """Whether emptiness of ``name`` is established in this function, or in the module around it, by code and not by a comment.

    The module-level fallback is not laziness: a private helper is routinely guarded by its only
    caller (`scope()` refuses on an empty stem list before it ever reaches `_covers()`), and  # audit-exempt: comment_names_missing_symbol -- prose names a caller that guards the helper, not a pointer into this tree
    flagging the helper would be a false positive on correct code.
    """
    patterns = [re.compile(t.format(v=r"\b" + re.escape(name) + r"\b")) for t in _GUARD_TEMPLATES]
    return any(p.search(function_source) for p in patterns) or any(p.search(module_source) for p in patterns)


def _bare_name_iterable_of_all(node: ast.AST) -> tuple[ast.Call, ast.Name] | None:
    """The ``all(... for x in NAME)`` call and its bare ``Name`` iterable, or None for any other node."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "all"):
        return None
    if not (node.args and isinstance(node.args[0], (ast.GeneratorExp, ast.ListComp))):
        return None
    iterable = node.args[0].generators[0].iter
    return (node, iterable) if isinstance(iterable, ast.Name) else None


def scan_vacuous_empty_pattern_match(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find ``all(... for x in NAME)`` where nothing establishes that ``NAME`` is non-empty.

    Only a bare ``Name`` iterable is considered: a literal or an inline expression has no pathway by
    which a caller can silently supply an empty sequence, which is the whole mechanism of this bug.

    Severity: P1. Nothing raises, nothing logs, and the predicate reports a match on every input --
    so the failure surfaces as a suspiciously good result, which is the hardest kind to notice.
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        candidates = [call for call in nodes_of(tree, ast.Call) if _bare_name_iterable_of_all(call)]
        hits = [(fn, *hit) for fn in functions_around(tree, candidates) for hit in map(_bare_name_iterable_of_all, nodes_of(fn, ast.Call)) if hit is not None]
        if not hits:
            return
        # The text is cut out only once a candidate `all(... for x in NAME)` has actually been found: slicing
        # eagerly per function took 23.5 s over `tests/` against 0.45 s for the same 7 findings.
        src_lines = _read_src_lines(py)
        source = "\n".join(src_lines)
        module_text = code_text(source, *tree.body)
        rel = _rel(py, root)
        for fn, call, iterable in hits:
            if _holds_something(value_behind(iterable, tree)) or any(_needs_an_item(node, iterable.id) for node in walk_nodes(fn)):
                continue
            if _is_guarded(iterable.id, code_text(source, fn), module_text):
                continue
            findings.append(
                Finding(
                    check="vacuous_empty_pattern_match",
                    severity="P1",
                    file=rel,
                    line=call.lineno,
                    snippet=_line_text(src_lines, call.lineno),
                    detail=(
                        f"all(... for ... in {iterable.id}) in {fn.name}() is True when {iterable.id} is empty, so an "
                        f"empty pattern matches every input. Write `bool({iterable.id}) and all(...)` or refuse earlier."
                    ),
                )
            )

    each_py_file(root, exclude_dirs, visit)
    return findings
