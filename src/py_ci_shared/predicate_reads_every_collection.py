"""An expression that asks whether an object is empty names every collection field of its class.

``not (out.symptoms or out.drugs or out.allergies or out.history)`` is right on the day it is written. The class then gets a fifth list, and an answer
that holds only that one is reported as "nothing was found".

Looked at are expressions that only test emptiness, ``not (a or b ...)``, ``not a and not b ...`` or ``bool(a or b ...)``, over at least *min_fields*
collection fields of one object. The class is the annotation of the object; without one, the only class that has all the fields that are read. A
subset that is meant is accepted with ``# subset is meant: reason`` on the line or directly above it.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple, Optional, Union

from ._core import Finding, ParsedFile, ScanResult
from ._core.perfile import FileCheck, run_check
from ._core.node_index import walk
from ._core.unparse import unparse_stable
from ._core.node_index import dotted_name, function_nodes, nodes_of
from ._gate_run import enforce_findings

__all__ = ["REFRESH_FLAG", "assert_predicates_read_every_collection", "find_predicates_missing_a_collection"]

GATE = "predicate_reads_every_collection"
REFRESH_FLAG = "--refresh-predicate-reads-every-collection-baseline"
RULE = "collection-not-asked"
_COLLECTION = re.compile(r"(?i)^(?:typing\.)?(?:list|dict|set|tuple|frozenset|sequence|mapping|mutablemapping|mutablesequence|iterable|collection)\b")
_WRAPPED = re.compile(r"^(?:typing\.)?(?:Optional|Annotated|Final)\[(.*)\]$", re.DOTALL)
_ACCEPTED = re.compile(r"#\s*subset is meant:\s*\S")


def _is_collection(annotation: ast.AST) -> bool:
    text = annotation.value if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str) else unparse_stable(annotation)
    while wrapped := _WRAPPED.match(text):
        text = wrapped.group(1)
    return bool(_COLLECTION.match(text))


class _Class(NamedTuple):
    name: str
    bases: list[str]
    fields: list[str]  # its own collection fields, in order


class _Predicate(NamedTuple):
    """One test for emptiness, with all that is needed to judge it once every class is known."""

    path: str
    line: int
    function: str
    owner_class: Optional[str]  # the class the function's annotations give the object; None when they give none
    read: list[str]


def _classes_in(file: ParsedFile) -> Iterator[_Class]:
    for cls in nodes_of(file.tree, ast.ClassDef):
        fields = [n.target.id for n in cls.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and _is_collection(n.annotation)]
        yield _Class(cls.name, [dotted_name(base).rsplit(".", 1)[-1] for base in cls.bases], fields)


def _classes(found: Iterable[_Class]) -> dict[str, list[str]]:
    """The collection fields of every class, in order, those of its bases first. A name that two classes share is left out."""
    own: dict[str, list[tuple[list[str], list[str]]]] = {}
    for cls in found:
        own.setdefault(cls.name, []).append((cls.bases, cls.fields))

    def gathered(name: str, seen: frozenset[str]) -> list[str]:
        if name in seen or len(own.get(name, ())) != 1:
            return []
        bases, fields = own[name][0]
        return list(dict.fromkeys([*(f for base in bases for f in gathered(base, seen | {name})), *fields]))

    return {name: gathered(name, frozenset()) for name, same_name in own.items() if len(same_name) == 1}


def _tested(node: ast.AST) -> Optional[list[ast.AST]]:
    """The operands of a pure test for emptiness, or None."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        inner = node.operand
    elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("bool", "any") and len(node.args) == 1:
        inner = node.args[0]
    elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
        parts = [v.operand if isinstance(v, ast.UnaryOp) and isinstance(v.op, ast.Not) else None for v in node.values]
        return None if any(part is None for part in parts) else [part for part in parts if part is not None]
    else:
        return None
    if isinstance(inner, (ast.List, ast.Tuple)):
        return list(inner.elts)
    return list(inner.values) if isinstance(inner, ast.BoolOp) and isinstance(inner.op, ast.Or) else None


def _fields_of_one(operands: Sequence[ast.AST]) -> Optional[tuple[str, list[str]]]:
    owners = {op.value.id for op in operands if isinstance(op, ast.Attribute) and isinstance(op.value, ast.Name)}
    if len(owners) != 1 or not all(isinstance(op, ast.Attribute) and isinstance(op.value, ast.Name) for op in operands):
        return None
    return owners.pop(), [op.attr for op in operands if isinstance(op, ast.Attribute)]


def _annotated(function: ast.AST, owner_class: str) -> dict[str, str]:
    """``variable -> class`` as the function's own annotations say."""
    names = {"self": owner_class} if owner_class else {}
    for node in walk(function):
        name = node.arg if isinstance(node, ast.arg) else node.target.id if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) else None
        if name and (annotation := getattr(node, "annotation", None)) is not None:
            text = annotation.value if isinstance(annotation, ast.Constant) else unparse_stable(annotation)
            while wrapped := _WRAPPED.match(str(text)):
                text = wrapped.group(1)
            names[name] = str(text).split("|")[0].strip().rsplit(".", 1)[-1]
    return names


def _class_of(owner_class: Optional[str], read: Sequence[str], classes: Mapping[str, list[str]]) -> Optional[str]:
    if owner_class is not None:
        return owner_class if owner_class in classes else None
    fitting = [cls for cls, fields in classes.items() if set(read) <= set(fields)]
    return fitting[0] if len(fitting) == 1 else None


def _predicates_in(file: ParsedFile) -> Iterator[_Predicate]:
    """Every test for emptiness of one object, but the accepted ones."""
    lines = file.lines
    methods = {id(node): cls.name for cls in nodes_of(file.tree, ast.ClassDef) for node in cls.body}
    seen: set[int] = set()
    # `strings and not (a or b ...)` asks something else than "is it empty": the inner part is not judged alone.
    seen |= {id(part) for node in nodes_of(file.tree, ast.BoolOp) if _tested(node) is None for part in node.values}
    for function in function_nodes(file.tree):
        known = _annotated(function, methods.get(id(function), ""))
        for node in walk(function):
            found = _fields_of_one(_tested(node) or ())
            line = getattr(node, "lineno", 1)
            if id(node) in seen or found is None:
                continue
            seen.add(id(node))
            owner, read = found
            if not any(_ACCEPTED.search(text) for text in lines[max(0, line - 2) : line]):
                yield _Predicate(file.rel, line, function.name, known.get(owner), read)


def _judged(predicate: _Predicate, classes: Mapping[str, list[str]], min_fields: int) -> Iterator[Finding]:
    cls = _class_of(predicate.owner_class, predicate.read, classes)
    if not cls:
        return
    asked = [field for field in predicate.read if field in classes[cls]]
    missing = [field for field in classes[cls] if field not in predicate.read]
    if len(asked) >= min_fields and missing:
        message = f"{predicate.function} asks whether a {cls} is empty and leaves out {', '.join(missing)}"
        yield Finding(predicate.path, predicate.line, RULE, message)


def _find(root: Union[str, Path], min_fields: int, use_git: Optional[bool]) -> tuple[list[Finding], ScanResult]:
    known: list[_Class] = []
    predicates: list[_Predicate] = []

    def visit(file: ParsedFile) -> None:
        known.extend(_classes_in(file))
        predicates.extend(_predicates_in(file))

    def finish(scan: ScanResult) -> tuple[list[Finding], ScanResult]:
        classes = _classes(known)
        return [finding for predicate in predicates for finding in _judged(predicate, classes, min_fields)], scan

    return run_check(FileCheck(root, visit, finish, min_files=0, use_git=use_git, keep_files=True))


def find_predicates_missing_a_collection(root: Union[str, Path], *, min_fields: int = 4, use_git: Optional[bool] = None) -> list[Finding]:
    """Every test for emptiness under *root* that leaves out a collection field of the object it asks about."""
    return _find(root, min_fields, use_git)[0]


def assert_predicates_read_every_collection(
    root: Union[str, Path],
    *,
    min_fields: int = 4,
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
) -> None:
    """Fail on a test for emptiness that a field added later has made wrong."""
    findings, scan = _find(root, min_fields, use_git)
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
        guidance="name the missing fields, or say that a subset is meant",
    )
