"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional

from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from .._core.scopes import scope_bodies
from .._core.node_index import parent_map
from .._core.shared_helpers import constant_of, name_bindings, value_behind
from .._core.unparse import unparse_stable
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, _words

__all__ = ["scan_llm_call_missing_max_tokens_cap"]

# LLMProvider methods whose ``max_tokens`` kwarg defaults to 0 ("provider max") --
# see pyutilz.llm.base.LLMProvider.generate/generate_json.
_CAPPED_METHOD_NAMES: frozenset[str] = frozenset({"generate", "generate_json", "generate_batch"})


def _is_zero_literal(node: Optional[ast.expr]) -> bool:
    """True if ``node`` is the bare integer literal ``0``.

    Not ``== 0``: that is also true of ``False`` and ``0.0``, and ``max_tokens=False`` is a
    different mistake with a different fix than an explicit zero cap.
    """
    return isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool) and node.value == 0


def _makes_provider(node: ast.AST, aliases: ImportAliases) -> bool:
    """Whether *node* calls ``get_llm_provider(...)``, directly or inside a wrapper: ``provider = get_llm_provider(...)``,
    ``get_llm_provider(...).generate(...)``.

    The value is searched rather than matched: a call site that wraps the factory -
    ``provider = archived(get_llm_provider(...))``, a decorator-style helper, a retry shim - is the same
    provider, and matching only the bare form made this scanner blind to every wrapped one. Found 2026-09-13
    in autopsia, where wrapping nine call sites for an attempt archive silently retired a live finding: the
    baselined uncapped call in ``parse.py`` stopped being reported, and nothing about the call had changed.
    """
    calls = (inner for inner in nodes_of(node, ast.Call))  # also ``build as get_llm_provider``, the name in this file
    return any(aliases.is_called(call, "get_llm_provider") or (isinstance(call.func, ast.Name) and call.func.id == "get_llm_provider") for call in calls)


def _parameters(scope: ast.AST) -> "set[str]":
    if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return set()
    args = scope.args
    return {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg] if a is not None}


class _ProviderNames:
    """Which name is a provider where it is read: a binding or a parameter of the function itself hides what an outer scope binds."""

    def __init__(self, tree: ast.Module, aliases: ImportAliases) -> None:
        self._tree, self._parents = tree, parent_map(tree)
        self._scope_of = {id(node): key for key, nodes in scope_bodies(tree).items() for node in nodes}
        self._bound: "dict[tuple[int, str], bool]" = {}
        for name, value in name_bindings(tree):
            key = (self._scope_of.get(id(value), id(tree)), name)
            self._bound[key] = self._bound.get(key, False) or _makes_provider(value, aliases)

    def __call__(self, read: ast.Name) -> bool:
        node: Optional[ast.AST] = read
        while node is not None:
            node = self._parents.get(id(node))
            if node is not None and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            key = (id(node) if node is not None else id(self._tree), read.id)
            if key in self._bound:
                return self._bound[key]
            if node is not None and read.id in _parameters(node):
                return False
        return False


def _caps_the_output(call: ast.Call, tree: ast.Module) -> bool:
    """Whether *call* passes a non-zero ``max_tokens``, by name or through ``**``. A ``**`` that cannot be read may hold one, so nothing is said about it."""
    for keyword in call.keywords:
        if keyword.arg == "max_tokens":
            return not _is_zero_literal(constant_of(keyword.value, tree))
        if keyword.arg is not None:
            continue
        spread = value_behind(keyword.value, tree)
        if not isinstance(spread, ast.Dict):
            return True
        for key, value in zip(spread.keys, spread.values):
            if isinstance(key, ast.Constant) and key.value == "max_tokens":
                return not _is_zero_literal(constant_of(value, tree))
        if not all(isinstance(key, ast.Constant) for key in spread.keys):
            return True
    return False


def scan_llm_call_missing_max_tokens_cap(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a call to ``.generate(...)``/``.generate_json(...)``/
    ``.generate_batch(...)`` on a variable assigned from
    ``pyutilz.llm.factory.get_llm_provider(...)``, with no explicit,
    non-zero ``max_tokens`` argument.

    ``LLMProvider.generate``/``generate_json`` default ``max_tokens`` to
    ``0``, which every built-in provider treats as "use the provider's own
    maximum" -- an unbounded, provider-decided output length. A call site
    that never passes an explicit cap (or passes a bare ``0``) inherits
    whatever the provider's current maximum happens to be, with no local
    guardrail against an unexpectedly long (and unexpectedly expensive, or
    unexpectedly slow) response. A sibling call site elsewhere in the same
    codebase applying an explicit, reasoned cap (e.g. a classifier/judge
    call capped at 2000 tokens) while a peer generation call site has none
    is exactly the asymmetry this scanner catches.

    Deliberately narrow: only tracks the SIMPLE case (a bare-name variable
    assigned directly from ``get_llm_provider(...)``, then called as
    ``var.generate(...)`` in the same module) -- a provider obtained via a
    more indirect route (returned from a helper function, stored on
    ``self`` in ``__init__`` and called via ``self.provider.generate(...)``)
    is not tracked, since that requires cross-function data-flow analysis
    this scanner doesn't do.

    Severity: P2 (unbounded cost/latency exposure per call, not a crash).
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        if "get_llm_provider" not in _words(py, tree):
            return
        aliases = ImportAliases.from_tree(tree)
        if not _makes_provider(tree, aliases):
            return
        is_provider = _ProviderNames(tree, aliases)
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)

        for node in nodes_of(tree, ast.Call):
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr in _CAPPED_METHOD_NAMES):
                continue
            provider = func.value
            if not (is_provider(provider) if isinstance(provider, ast.Name) else _makes_provider(provider, aliases)):
                continue
            if _caps_the_output(node, tree):
                continue  # an explicit, non-zero cap is passed -- fine
            findings.append(
                Finding(
                    check="llm_call_missing_max_tokens_cap",
                    severity="P2",
                    file=rel,
                    line=node.lineno,
                    snippet=_line_text(src_lines, node.lineno),
                    detail=(
                        f"{unparse_stable(func)}(...) has no explicit, non-zero max_tokens -- this "
                        "defaults to 0 ('use provider max'), an unbounded-cost/latency output length. Pass an "
                        "explicit, reasoned cap (as a sibling call site elsewhere in the codebase likely already does)."
                    ),
                )
            )

    each_py_file(root, exclude_dirs, visit)
    return findings
