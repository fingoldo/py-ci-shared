"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of, parent_of
from .._core.shared_helpers import final_name
from .._core.unparse import unparse_stable
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, is_line_exempt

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
# A dataclass that is read generically (``asdict``, ``astuple``, ``fields``, ``vars``, ``__dict__``) has every field read through that path. When the code
# says whose object is read (``self``, an annotated argument, a construction) only that class is exempt; otherwise any class may be it and nothing is flagged.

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


def _is_generic_call(call: ast.Call, aliases: ImportAliases) -> bool:
    """Whether the call reads all the fields of an object at once. A method of the same name (``schema.fields()``) is another function."""
    if aliases.called(call) not in _GENERIC_READERS:
        return False
    module, _, name = (aliases.qualified_name(call.func) or "").rpartition(".")
    return name in _GENERIC_READERS and (isinstance(call.func, ast.Name) or module == "dataclasses")


def _keyed_own_dicts(tree: ast.Module) -> set[int]:
    """``self.__dict__`` nodes that are read by one key (``[...]``, ``.get``): that is no read of every field."""
    keyed: set[int] = set()
    for node in nodes_of(tree, ast.Subscript, ast.Attribute):
        if isinstance(node, ast.Subscript) or node.attr in ("get", "setdefault", "pop"):
            keyed.add(id(node.value))
    return keyed


def _subject_classes(subject: ast.expr, annotated: dict[str, set[str]], owner: str | None) -> set[str] | None:
    """The classes whose object *subject* is, or None when the code does not say."""
    if isinstance(subject, ast.Name):
        if subject.id in ("self", "cls") and owner:
            return {owner}
        return annotated.get(subject.id)
    if isinstance(subject, ast.Call) and isinstance(subject.func, ast.Name):
        if subject.func.id == "type" and owner:
            return {owner}
        if subject.func.id[:1].isupper():
            return {subject.func.id}
    return None


def _annotated_inside(node: ast.AST, outer: dict[str, set[str]]) -> dict[str, set[str]]:
    """The names with a known class inside *node*: those of *outer*, updated by the arguments of a function."""
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return outer
    arguments = node.args
    annotated = dict(outer)
    for argument in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
        if argument.annotation is None:
            annotated.pop(argument.arg, None)
        else:
            annotated[argument.arg] = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", unparse_stable(argument.annotation)))
    return annotated


def _bulk_subject(node: ast.AST, aliases: ImportAliases, keyed: set[int]) -> ast.expr | None:
    """The object that *node* reads all the fields of, or None when *node* is no such read."""
    if isinstance(node, ast.Call):
        if not _is_generic_call(node, aliases) or not (node.args or node.keywords):
            return None
        return node.args[0] if node.args else node.keywords[0].value
    if isinstance(node, ast.Attribute) and node.attr == "__dict__":
        own = isinstance(node.value, ast.Name) and node.value.id == "self"
        return None if own and id(node) in keyed else node.value
    return None


def _generically_read(tree: ast.Module, aliases: ImportAliases) -> tuple[bool, set[str]]:
    """``(anything, classes)``: the classes this file reads in bulk, and whether it reads in bulk an object whose class it does not say."""
    named: set[str] = set()
    anything = False
    dicts = [node for node in nodes_of(tree, ast.Attribute) if node.attr == "__dict__"]
    keyed = _keyed_own_dicts(tree) if dicts else set()
    for node in [*dicts, *nodes_of(tree, ast.Call)]:
        subject = _bulk_subject(node, aliases, keyed)
        if subject is None:
            continue
        annotated, owner = _known_at(node, tree)
        classes = _subject_classes(subject, annotated, owner)
        anything = anything or classes is None
        named.update(classes or ())
    return anything, named


def _known_at(node: ast.AST, tree: ast.Module) -> tuple[dict[str, set[str]], str | None]:
    """The names with a known class at *node*, and the innermost class around it."""
    around: list[ast.AST] = []
    above = parent_of(tree, node)
    while above is not None:
        around.append(above)
        above = parent_of(tree, above)
    annotated: dict[str, set[str]] = {}
    owner: str | None = None
    for one in reversed(around):
        owner = one.name if isinstance(one, ast.ClassDef) else owner
        annotated = _annotated_inside(one, annotated)
    return annotated, owner


def _built_and_taken(tree: ast.Module) -> tuple[set[str], set[str]]:
    """The names that *tree* calls with arguments, and the class names its functions take as annotated arguments."""
    built: set[str] = set()
    taken: set[str] = set()
    for call in nodes_of(tree, ast.Call):
        if isinstance(call.func, (ast.Name, ast.Attribute)) and (call.args or call.keywords):
            built.add(call.func.id if isinstance(call.func, ast.Name) else call.func.attr)
    for function in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        arguments = function.args
        for argument in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
            if isinstance(argument.annotation, ast.Name):
                taken.add(argument.annotation.id)
            elif argument.annotation is not None:
                taken.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", unparse_stable(argument.annotation)))
    return built, taken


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

    A class read through a generic path (``asdict`` / ``astuple`` / ``fields`` / ``vars`` / ``__dict__``) is not reported, nothing is when
    the code does not say which class is read that way, and neither is a result type: one that the tree builds and no function takes as an argument. Suppress one field with ``# audit-exempt: unread_declared_field -- <reason of 20+ chars>``.
    Severity P2: the declared knob silently does nothing, which is a documentation-versus-behaviour gap, not a crash.
    """
    # Only names and positions are kept from a file, so its tree can go before the next one is parsed.
    declared: list[tuple[Path, str, str, int]] = []
    read: set[str] = set()
    built: set[str] = set()
    taken: set[str] = set()
    in_bulk: set[str] = set()
    read_somehow: "list[Path]" = []  # the files that read the fields of any class
    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            read.update(_ATTR_RE.findall("\n".join(_read_src_lines(py))))  # no tree: every word counts, so no field is reported because of this file
            return
        aliases = ImportAliases.from_tree(tree)
        anything, classes = _generically_read(tree, aliases)
        if anything:
            read_somehow.append(py)
            return
        in_bulk.update(classes)
        read.update(_names_read(tree))
        built_here, taken_here = _built_and_taken(tree)
        built.update(built_here)
        taken.update(taken_here)
        for node in nodes_of(tree, ast.ClassDef):
            if _is_dataclass(node, aliases):
                declared.extend((py, node.name, name, field.lineno) for name, field in _declared_fields(node))

    each_py_file(root, exclude_dirs, visit)
    if read_somehow:
        return []
    in_bulk |= built - taken  # result types: classes the tree builds itself and takes nowhere as an argument, so what they hold is for the caller to read

    findings: list[Finding] = []
    for py, class_name, name, lineno in declared:
        if class_name in in_bulk or name in read:
            continue
        src_lines = _read_src_lines(py)
        if is_line_exempt(src_lines, lineno, _CHECK):
            continue
        findings.append(
            Finding(
                check=_CHECK,
                severity="P2",
                file=_rel(py, root),
                line=lineno,
                snippet=_line_text(src_lines, lineno),
                detail=(
                    f"dataclass `{class_name}` declares field `{name}`, but no `.{name}` is read anywhere in the scanned tree. "
                    f"Either the knob does nothing (wire it into the code it is meant to govern, or remove it), or the read "
                    f"goes through a path this scanner cannot see."
                ),
            )
        )
    return findings
