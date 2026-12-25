"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of
from .._core.shared_helpers import final_name
from .._core.unparse import unparse_stable
from ._base import Finding, _DEFAULT_EXCLUDE_DIRS, _iter_py_files, _line_text, _read_src_lines, _safe_parse, walk_tree, is_line_exempt

__all__ = ["scan_unread_declared_fields"]

# --- a dataclass field that nothing reads -----------------------------------------------------------
#
# A spec field declared with a default and then never read is a promise the code does not keep: a caller sets
# ``CeilingTarget(tolerance=0.001)`` and the shortfall caveat still fires at a hard-coded 0.01 (mlframe audit 04-F16).
# The reference test is corpus-wide and by name only: a field counts as read when the code of any scanned file has ``x.<name>``,
# ``getattr(x, "<name>")``, ``attrgetter("<name>")`` or ``case Cls(<name>=...)``, or a string holds ``.<name>`` (a template, a
# format string). A comment or a docstring reads nothing. Writes such as ``obj.name = v`` also count, so a field that is only
# ever assigned is a false negative, never a false positive.
#
# A dataclass that is read generically (``asdict``, ``astuple``, ``fields``, ``__dict__``) has every field read through that path. That is judged per
# class: the class body itself, or a function that names the class and reads generically. One such call elsewhere in the tree says nothing about it.

_GENERIC_READ_RE = re.compile(r"\b(?:asdict|astuple|fields)\s*\(|__dict__")
_OWN_READ_RE = re.compile(r"\b(?:asdict|astuple|fields)\s*\(\s*(?:self|cls|type\(self\))\b|\bself\.__dict__\b(?!\[|\.(?:get|setdefault|pop)\()")

_GENERIC_READERS = frozenset({"asdict", "astuple", "fields", "vars"})
_ATTR_RE = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]*)\b")
_MATCH_CLASS = getattr(ast, "MatchClass", None)  # from Python 3.10 on
_CHECK = "unread_declared_field"


def _is_dataclass(cls: ast.ClassDef, aliases: ImportAliases) -> bool:
    """True when the class carries a decorator called ``dataclass``, with or without arguments, by the name it is written with or was imported under."""
    targets = [dec.func if isinstance(dec, ast.Call) else dec for dec in cls.decorator_list]
    return any("dataclass" in (final_name(target), (aliases.qualified_name(target) or "").rsplit(".", 1)[-1]) for target in targets)


def _declared_fields(cls: ast.ClassDef) -> list[tuple[str, ast.AnnAssign]]:
    """``(name, declaration)`` for the annotated, public, instance fields of a dataclass body (``ClassVar`` and private names excluded)."""
    fields: list[tuple[str, ast.AnnAssign]] = []
    for stmt in cls.body:
        if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
            continue
        if stmt.target.id.startswith("_") or "ClassVar" in unparse_stable(stmt.annotation):
            continue
        fields.append((stmt.target.id, stmt))
    return fields


def _generically_read(trees: "list[ast.Module]") -> set[str]:
    """Classes read in bulk: one whose body reads generically, or one that a function reading generically takes as an argument or builds."""
    named: set[str] = set()
    for tree in trees:
        for node in walk_tree(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            text = unparse_stable(node)
            if isinstance(node, ast.ClassDef):
                if _OWN_READ_RE.search(text):
                    named.add(node.name)
            elif _GENERIC_READ_RE.search(text):
                arguments = node.args
                for argument in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
                    if argument.annotation is not None:
                        named.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", unparse_stable(argument.annotation)))
                named.update(
                    call.func.id if isinstance(call.func, ast.Name) else call.func.attr
                    for call in ast.walk(node)
                    if isinstance(call, ast.Call) and isinstance(call.func, (ast.Name, ast.Attribute))
                )
    return named


def _result_types(trees: "list[ast.Module]") -> set[str]:
    """Names of classes that the tree builds itself and takes nowhere as an argument: what they hold is for the caller to read."""
    built: set[str] = set()
    taken: set[str] = set()
    for tree in trees:
        for node in walk_tree(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)) and (node.args or node.keywords):
                built.add(node.func.id if isinstance(node.func, ast.Name) else node.func.attr)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                arguments = node.args
                for argument in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
                    if argument.annotation is not None:
                        taken.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", unparse_stable(argument.annotation)))
    return built - taken


def _strings_of(tree: ast.Module) -> Iterator[str]:
    """The string constants of the code; a docstring, or any other bare string statement, is none."""
    bare = {id(statement.value) for statement in nodes_of(tree, ast.Expr)}
    for node in nodes_of(tree, ast.Constant):
        if isinstance(node.value, str) and id(node) not in bare:
            yield node.value


def _names_read(tree: ast.Module) -> set[str]:
    """Every attribute name that the code of *tree* reads or writes, directly or through a string."""
    names = {node.attr for node in nodes_of(tree, ast.Attribute)}
    for text in _strings_of(tree):
        names.update(_ATTR_RE.findall(text))
    for call in nodes_of(tree, ast.Call):
        if final_name(call.func) in ("getattr", "attrgetter"):
            for argument in call.args:
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    names.update(argument.value.split("."))
    if _MATCH_CLASS is not None:
        names.update(name for pattern in nodes_of(tree, _MATCH_CLASS) for name in getattr(pattern, "kwd_attrs"))
    return names


def scan_unread_declared_fields(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find public dataclass fields whose name is never read as ``.<name>`` anywhere in the scanned tree.

    A class read through a generic path (``asdict`` / ``astuple`` / ``fields`` / ``__dict__`` in its body, or in a function
    that names it) is not reported, and neither is a result type: one that the tree builds and no function takes as an argument. Suppress one field with ``# audit-exempt: unread_declared_field -- <reason of 20+ chars>``.
    Severity P2: the declared knob silently does nothing, which is a documentation-versus-behaviour gap, not a crash.
    """
    findings: list[Finding] = []
    parsed: list[tuple[Path, ast.Module, ImportAliases]] = []
    read: set[str] = set()
    for py in _iter_py_files(root, exclude_dirs):
        tree = _safe_parse(py)
        if tree is None:
            read.update(_ATTR_RE.findall("\n".join(_read_src_lines(py))))  # no tree: every word counts, so no field is reported because of this file
            continue
        parsed.append((py, tree, ImportAliases.from_tree(tree)))
        read |= _names_read(tree)
    trees = [tree for _py, tree, _aliases in parsed]
    in_bulk = _generically_read(trees) | _result_types(trees)

    for py, tree, aliases in parsed:
        src_lines = _read_src_lines(py)
        rel = py.relative_to(root).as_posix()
        for node in walk_tree(tree):
            if not isinstance(node, ast.ClassDef) or not _is_dataclass(node, aliases) or node.name in in_bulk:
                continue
            for name, field in _declared_fields(node):
                if name in read or is_line_exempt(src_lines, field.lineno, _CHECK):
                    continue
                findings.append(
                    Finding(
                        check=_CHECK,
                        severity="P2",
                        file=rel,
                        line=field.lineno,
                        snippet=_line_text(src_lines, field.lineno),
                        detail=(
                            f"dataclass `{node.name}` declares field `{name}`, but no `.{name}` is read anywhere in the scanned tree. "
                            f"Either the knob does nothing (wire it into the code it is meant to govern, or remove it), or the read "
                            f"goes through a path this scanner cannot see."
                        ),
                    )
                )
    return findings
