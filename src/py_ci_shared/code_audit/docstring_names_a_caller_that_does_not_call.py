"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of
from .._core.scopes import qualified_functions
from ._base import _rel, each_py_file, _safe_parse, _DEFAULT_EXCLUDE_DIRS, Finding, _line_text, _read_src_lines

__all__ = ["scan_docstring_names_a_caller_that_does_not_call"]

# --- prose naming the caller, after the caller stopped calling ---------------------------------
#
# "Called from `_flush_rows()` on every batch boundary" is the kind of sentence a reader trusts  # audit-exempt: comment_names_missing_symbol -- prose names a caller defined outside this tree, as an example of what docstrings get wrong
# completely, because it is specific and it is checkable -- and nobody checks it. When `_flush_rows`
# is refactored to go through something else, the sentence stays, and the next person reasons about
# a call graph that has not existed for months.
#
# This is worse than a comment that has merely aged, because it points somewhere. A reader who
# doubts the behaviour goes to `_flush_rows`, finds nothing, and concludes they misread the
# docstring rather than that the docstring is wrong.
#
# Narrow by construction:
#
# * the claim has to be explicit -- "called from X" or "invoked by X" -- with X written as a
#   call: `foo()` or backticked. Prose that merely mentions a function is not a claim about the
#   call graph, and "used by" describes data far more often than it describes calls.
# * X has to exist in this tree. A name that resolves nowhere is comment_names_missing_symbol's
#   finding, not this one, and reporting it twice helps nobody.
# * the documented function has to be called by SOMETHING, or the claim is about a dead function
#   and the interesting finding is that it is dead.

# "called" or "invoked" only, and the name must be written as a CALL -- `foo()` or backticked.
# Both of the rule's first two hits came from a looser pattern:
#
# * "the client used by execute()" in `connect`'s docstring is a claim about the CLIENT, not about
#   who calls `connect`. "used by", "driven by" and "reached from" all describe data far more often
#   than they describe the call graph.
# * a `callers?:` form matched `caller: str` in an Args block, which is a parameter, not a claim.
#
# What survives is prose that can only mean one thing: `Called from `_flush_rows()``.  # audit-exempt: comment_names_missing_symbol -- prose names a caller defined outside this tree, as an example of what docstrings get wrong
_CLAIM = re.compile(r"\b(?:called|invoked)\s+(?:from|by)\s+(?:`(?P<quoted>[A-Za-z_]\w*)(?:\(\))?`|(?P<bare>[A-Za-z_]\w*)\(\))", re.I)


#: Words before the claim, in its own sentence, that make it a denial or a matter of the past.
_DENIED = re.compile(r"\b(?:not|never|no\s+longer|was|were|used\s+to)\b|n't\b", re.I)


def _documented_callers(text: str) -> set[str]:
    """The function names this prose claims call the thing it documents."""
    claims = (match for match in _CLAIM.finditer(text) if not _DENIED.search(re.split(r"[.!?]\s", text[: match.start()])[-1]))
    return {match.group("quoted") or match.group("bare") for match in claims}


def _calls_made_by(func: ast.AST, aliases: ImportAliases) -> set[str]:
    """Every name this function calls, bare or through an attribute, as written and as imported."""
    called: set[str] = set()
    for node in nodes_of(func, ast.Call):
        if isinstance(node.func, ast.Name):
            called.add(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            called.add(node.func.attr)
        imported = aliases.called(node)
        if imported:
            called.add(imported)
    return called


def _names_used_by(func: "ast.FunctionDef | ast.AsyncFunctionDef", aliases: ImportAliases) -> set[str]:
    """Every name the body of *func* reads, as written and as imported: a function that is handed over (``pool.map(helper, xs)``) is called all the same."""
    read = [node for statement in func.body for node in nodes_of(statement, ast.Name, ast.Attribute) if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load)]
    written = {node.id if isinstance(node, ast.Name) else node.attr for node in read}
    return written | {qualified.rpartition(".")[2] for qualified in map(aliases.qualified_name, read) if qualified}


def _mismatched_caller_findings(func: ast.FunctionDef | ast.AsyncFunctionDef, rel: str, py: Path) -> "Iterator[tuple[str, str, Finding]]":
    """``(function, claimed caller, finding)`` for each caller that the docstring of one function names; the finding stands if that caller does not call it."""
    doc = ast.get_docstring(func)
    for claimed in sorted(_documented_callers(doc)) if doc else ():
        if claimed == func.name:
            continue
        yield func.name, claimed, Finding(
            check="docstring_names_a_caller_that_does_not_call",
            severity="P2",
            file=rel,
            line=func.lineno,
            snippet=_line_text(_read_src_lines(py), func.lineno),
            detail=(
                f"this docstring says `{func.name}` is called from `{claimed}`, and "
                f"`{claimed}` contains no call to it. A pointer this specific is "
                "trusted completely and checked by nobody: a reader who doubts the "
                f"behaviour goes to `{claimed}`, finds nothing, and concludes they "
                "misread the docstring. Name the real caller, or drop the sentence."
            ),
        )


def scan_docstring_names_a_caller_that_does_not_call(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a docstring naming a caller that does not call the function it documents.

    "Called from `_flush_rows()` on every batch boundary" is trusted completely, because it is  # audit-exempt: comment_names_missing_symbol -- prose names a caller defined outside this tree, as an example of what docstrings get wrong
    specific and checkable -- and nobody checks it. After `_flush_rows` is refactored the sentence
    stays, and the next reader reasons about a call graph that has not existed for months. It is
    worse than a comment that has merely aged: a reader who doubts the behaviour goes to
    `_flush_rows`, finds nothing, and concludes they misread the docstring.

    The named function must exist in the tree (otherwise it is comment_names_missing_symbol's
    finding) and the documented function must be called by something (otherwise the interesting
    finding is that it is dead).
    """
    claims: "list[tuple[str, str, Finding]]" = []
    defined: "list[tuple[Path, tuple[str, ...]]]" = []  # the functions of each file, to find the few that a docstring names
    called_anywhere: set[str] = set()

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        functions = qualified_functions(tree)
        here: "list[tuple[str, str, Finding]]" = []
        for qualname, func in functions:
            if "<locals>" not in qualname:  # what a nested function calls is part of the one around it
                called_anywhere.update(_calls_made_by(func, aliases))
            here.extend(_mismatched_caller_findings(func, rel, py))
        claimed_here = {claimed for _, claimed, _ in here}
        uses = _uses_of(claimed_here, tree) if claimed_here else {}  # most docstrings name a neighbour, which needs no second look at the file
        claims.extend(claim for claim in here if claim[0] not in uses.get(claim[1], ()))
        if functions:
            defined.append((py, tuple(sorted({func.name for _, func in functions}))))

    each_py_file(root, exclude_dirs, visit)
    open_claims = [claim for claim in claims if claim[0] in called_anywhere]
    uses = _names_used_in({claimed for _, claimed, _ in open_claims}, defined)
    return [finding for name, claimed, finding in open_claims if claimed in uses and name not in uses[claimed]]


def _uses_of(claimed: set[str], tree: ast.Module) -> dict[str, set[str]]:
    """What the functions of one file that are called one of *claimed* use, by that name."""
    aliases = ImportAliases.from_tree(tree)
    uses: dict[str, set[str]] = {}
    for func in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        if func.name in claimed:
            uses.setdefault(func.name, set()).update(_names_used_by(func, aliases))
    return uses


def _names_used_in(claimed: set[str], defined: "list[tuple[Path, tuple[str, ...]]]") -> dict[str, set[str]]:
    """What the functions called one of *claimed* use, by that name. Their files are read once more, which is cheaper than noting it for every function of the tree."""
    uses: dict[str, set[str]] = {}
    for py, names in defined:
        tree = None if claimed.isdisjoint(names) else _safe_parse(py)
        if tree is not None:
            for name, used in _uses_of(claimed, tree).items():
                uses.setdefault(name, set()).update(used)
    return uses
