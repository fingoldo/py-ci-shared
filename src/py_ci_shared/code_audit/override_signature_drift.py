"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import NamedTuple, Optional

from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from ._base import _rel, _DEFAULT_EXCLUDE_DIRS, Finding, each_py_file, _line_text, _read_src_lines, _safe_parse

__all__ = ["scan_override_signature_drift"]

# --- a base method left behind by the overrides that were all edited ---------------------------
#
# A parameter is added to a method on three of the five subclasses that override it, and not to the
# concrete method on the base they share. Every subclass that did NOT override it keeps inheriting
# the old signature, so the call the public API now advertises raises `TypeError` -- but only on
# whichever subclass a given deployment happens to instantiate, which is why it reaches CI rather
# than the author's box. This is the pyutilz `generate_json(thinking=...)` incident: `thinking`
# reached the claude-code, gemini and openai-compat providers and not `LLMProvider`, and the
# signature-snapshot test refreshed itself around the edit without a word.
#
# The rule keys on AGREEMENT AMONG SIBLINGS, not on a single override widening its base. Measured
# over pyutilz, py-ci-shared and mlframe, "an override accepts a parameter its base does not" fires
# on ordinary specialisation -- one subclass that alone supports a feature -- and the sibling
# requirement is what separates the two: when two independent subclasses reach for the same
# parameter name on the same method, the base is the thing that is behind, not the subclasses.

_MIN_SIBLINGS = 2


class _Method(NamedTuple):
    """The signature facts of one method."""

    lineno: int
    params: set[str]
    placeholders: set[str]
    is_stub: bool
    accepts_anything: bool


class _Class(NamedTuple):
    """One class of the tree: its file, the names of its bases as the imports of that file mean them, and its methods."""

    rel: str
    bases: list[str]
    methods: dict[str, _Method]


def _is_stub(func: "ast.FunctionDef | ast.AsyncFunctionDef", aliases: ImportAliases) -> bool:
    """Whether ``func`` only declares a contract: abstract, or a body of ``pass``/``...``/``raise NotImplementedError``.

    Nothing inherits such a signature at run time -- every subclass must supply its own -- so a
    subclass parameter the declaration lacks cannot produce the ``TypeError`` this rule is about.
    """
    if any(aliases.is_called(decorator, "abstractmethod") for decorator in func.decorator_list):
        return True
    body = [stmt for stmt in func.body if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant))]
    if not body:
        return True
    if len(body) != 1:
        return False
    only = body[0]
    if isinstance(only, ast.Pass):
        return True
    return isinstance(only, ast.Raise) and only.exc is not None and aliases.is_called(only.exc, "NotImplementedError")


def _declared_params(func: "ast.FunctionDef | ast.AsyncFunctionDef") -> set[str]:
    """Parameter names ``func`` accepts by name, without ``self``/``cls`` and without ``*args``/``**kwargs``."""
    args = func.args
    positional = list(getattr(args, "posonlyargs", [])) + args.args
    return {arg.arg for arg in positional[1:]} | {arg.arg for arg in args.kwonlyargs}


def _accepts_anything(func: "ast.FunctionDef | ast.AsyncFunctionDef") -> bool:
    """Whether ``func`` has a ``**kwargs``, which makes any keyword call on it legal."""
    return func.args.kwarg is not None


def _placeholder_variants(func: "ast.FunctionDef | ast.AsyncFunctionDef") -> set[str]:
    """Underscore-stripped forms of the base's ``_unused``-style parameter names.

    A base hook that ignores its arguments names them ``_body``/``_status``; the override that uses
    them drops the underscore. That rename is the convention working as intended, not drift.
    """
    return {name.lstrip("_") for name in _declared_params(func) if name.startswith("_")}


def _methods(node: ast.ClassDef, aliases: ImportAliases) -> dict[str, _Method]:
    """The directly defined methods of a class, by name, excluding dunders and ``@overload`` stubs."""
    found: dict[str, _Method] = {}
    for func in node.body:
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if func.name.startswith("__") and func.name.endswith("__"):
            continue
        if any(aliases.is_called(decorator, "overload") for decorator in func.decorator_list):
            continue
        found[func.name] = _Method(func.lineno, _declared_params(func), _placeholder_variants(func), _is_stub(func, aliases), _accepts_anything(func))
    return found


def _index_classes(root: Path, exclude_dirs: "frozenset[str]") -> "dict[str, Optional[_Class]]":
    """Map every class name under ``root`` to what :class:`_Class` keeps of it, or to ``None`` when the name is ambiguous.

    A name defined by two different modules cannot be resolved to one base without an import graph,
    and guessing would attribute a subclass's parameters to a class that never had them.
    """
    classes: "list[tuple[str, _Class]]" = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        for node in nodes_of(tree, ast.ClassDef):
            classes.append((node.name, _Class(rel, list(filter(None, map(aliases.called, node.bases))), _methods(node, aliases))))

    each_py_file(root, exclude_dirs, visit)
    index: "dict[str, Optional[_Class]]" = {}
    for name, found in classes:
        index[name] = None if name in index else found
    return index


def _ancestors(
    klass: _Class,
    index: "dict[str, Optional[_Class]]",
    seen: Optional[set[str]] = None,
) -> "list[tuple[str, _Class]]":
    """Resolvable ancestors of ``klass`` in declaration order, breadth first, as ``(name, class)``."""
    seen = set() if seen is None else seen
    out: "list[tuple[str, _Class]]" = []
    for name in klass.bases:
        entry = index.get(name)
        if entry is None or name in seen:
            continue
        seen.add(name)
        out.append((name, entry))
        out.extend(_ancestors(entry, index, seen))
    return out


def _collect_widened_params(index: "dict[str, Optional[_Class]]") -> "dict[tuple[str, str], dict[str, set[str]]]":
    """(base class name, method name) -> parameter -> the subclasses whose override declares it but the base does not."""
    widened: "dict[tuple[str, str], dict[str, set[str]]]" = {}
    for name, entry in index.items():
        if entry is None:
            continue
        ancestors = _ancestors(entry, index)
        if not ancestors:
            continue
        for method_name, method in entry.methods.items():
            base = next(((bn, known) for bn, known in ancestors if method_name in known.methods), None)
            if base is None:
                continue
            base_name, base_class = base
            base_method = base_class.methods[method_name]
            if base_method.is_stub or base_method.accepts_anything:
                continue
            extra = method.params - base_method.params - base_method.placeholders
            for param in extra:
                widened.setdefault((base_name, method_name), {}).setdefault(param, set()).add(name)
    return widened


def scan_override_signature_drift(
    root: Path,
    exclude_dirs: "frozenset[str]" = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a concrete base method that lacks a parameter two or more of its overrides declare.

    A parameter added to several subclasses' overrides and not to the base they share leaves every
    subclass that inherits the base implementation raising ``TypeError`` on a call the API now
    advertises -- and only on the subclasses a given deployment happens to use, so it surfaces in
    CI rather than at the keyboard. A signature-snapshot test does not see it: the snapshot records
    change, not compatibility, and refreshing it after the edit makes it silent.

    Agreement among siblings is the signal. One override that widens its base is ordinary
    specialisation -- measured across three codebases, that form is almost entirely a subclass
    alone supporting a feature -- while two independent subclasses reaching for the same parameter
    name on the same method means the base is the one left behind.

    Exempt: ``@abstractmethod`` and stub-bodied base methods (nothing inherits that signature at
    run time), a base with ``**kwargs`` (any keyword call on it is already legal), ``@overload``
    stubs, dunders, class names defined more than once under ``root``, and a base parameter that
    differs from the override's only by a leading underscore.
    """
    index = _index_classes(root, exclude_dirs)
    widened = _collect_widened_params(index)

    findings: list[Finding] = []
    for (base_name, method_name), params in sorted(widened.items()):
        entry = index[base_name]
        if entry is None:
            continue
        rel, base_method = entry.rel, entry.methods[method_name]
        src_lines = _read_src_lines(root / rel)
        for param, subclasses in sorted(params.items()):
            if len(subclasses) < _MIN_SIBLINGS:
                continue
            findings.append(
                Finding(
                    check="override_signature_drift",
                    severity="P1",
                    file=rel,
                    line=base_method.lineno,
                    snippet=_line_text(src_lines, base_method.lineno),
                    detail=(
                        f"`{base_name}.{method_name}` does not accept `{param}`, which "
                        f"{sorted(subclasses)} all declare on their overrides. Every subclass that "
                        "inherits this implementation raises TypeError on a call the other "
                        "subclasses accept."
                    ),
                )
            )
    return findings
