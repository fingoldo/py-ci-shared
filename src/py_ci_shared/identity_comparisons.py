"""Shared check: a string constant is compared by value, not by identity.

``x is SOME_SQL`` holds only while CPython keeps the two strings as one object: it depends on
interning, and on every caller passing the defining module's own object rather than an equal copy
(built, reloaded, read from a config). production_scrapers decided insert-versus-upsert that way
until 2026-09-12 and needed an import-time guard, and a load-bearing SQL comment, to keep the two
constants from ever interning into one; an equal copy of the insert statement silently lost the claim
guard. ruff's F632 catches ``is`` against a LITERAL, not against a name bound to one.

The rule: an ``is`` / ``is not`` where either side is a name (or attribute) bound at module level, in
the module it comes from (or at class level), to a string or bytes value -- a literal, an f-string, or a ``+``/``%`` of those.
Sentinel objects (``_MISSING = object()``), ``None`` and booleans are untouched, and so is an ``is`` whose other
side is ``None``/``True``/``False``/``...``, a member of an ``Enum`` class (its class-level values are members, not
strings), or a name imported from a module outside the scan (``p.kind is inspect.Parameter.VAR_KEYWORD``).
"""

from __future__ import annotations

import ast
from ._core.corpus import one_path
from ._core.unparse import unparse_stable
import logging
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Optional

from ._core import ImportAliases, ParsedFile, ScanResult, relative_posix
from ._core.node_index import binop_operands, nodes_of
from ._core.source import resolve_cached
from ._core.shared_helpers import module_statements
from ._core.perfile import FileCheck, checked_per_file, collected_over, listed_check, run_check
from dataclasses import dataclass

__all__ = ["assert_no_identity_comparisons", "find_identity_comparisons", "string_constant_names"]

logger = logging.getLogger(__name__)


def _stringish(node: ast.AST, known: "set[str] | frozenset[str]" = frozenset()) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (str, bytes))
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.Name):
        return node.id in known
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        # ``a + b + ...`` is as deep as it is long: the operands are gathered with a loop, and any one of them being a string makes the chain one.
        return any(_stringish(operand, known) for operand in binop_operands(node, (ast.Add, ast.Mod)))
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id == "str":
            return True
        if isinstance(func, ast.Attribute) and func.attr in ("join", "format", "dedent", "strip", "lower", "upper", "replace"):
            return func.attr in ("join", "format", "dedent") or _stringish(func.value, known)  # `" ".join(..)`, `textwrap.dedent(..)`
    return False


def _bound_strings(body: list[ast.stmt]) -> set[str]:
    """Names bound in this scope to a string/bytes value: ``X = "a"``, ``X: str = f"..."``, ``A, B = "a", "b"``, and
    ``Y = X + "suffix"`` where ``X`` is one of them."""
    names: set[str] = set()
    rebound: set[str] = set()  # names the scope also binds to something that is not a string: not a constant
    for node in module_statements(body):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                found = _pairs(target, node.value, names)
                names |= found
                rebound |= {n.id for n in nodes_of(target, ast.Name) if isinstance(n, ast.Name)} - found
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            found = _pairs(node.target, node.value, names)
            names |= found
            rebound |= {n.id for n in nodes_of(node.target, ast.Name) if isinstance(n, ast.Name)} - found
    return names - rebound


def _pairs(target: ast.AST, value: ast.AST, known: set[str]) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id} if _stringish(value, known) else set()
    if isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) and len(target.elts) == len(value.elts):
        out: set[str] = set()
        for t, v in zip(target.elts, value.elts):
            out |= _pairs(t, v, known)
        return out
    return set()


_ENUM_BASES = frozenset({"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag", "ReprEnum"})


def _is_enum_class(node: ast.ClassDef) -> bool:
    """A class deriving from an ``enum`` base (by its last dotted part): its class-level assignments are members."""
    for base in node.bases:
        name = base.attr if isinstance(base, ast.Attribute) else base.id if isinstance(base, ast.Name) else ""
        if name in _ENUM_BASES:
            return True
    return False


class _ModuleConstants:
    """One module's string constants: module-level names, and class-level ones per class (not per Enum class)."""

    def __init__(self, tree: ast.Module) -> None:
        self.module = _bound_strings(tree.body)
        self.classes: dict[str, set[str]] = {}
        self.enum_classes: set[str] = set()
        for node in nodes_of(tree, ast.ClassDef):  # the index query: the classes, in the order the walk met them
            if _is_enum_class(node):
                self.enum_classes.add(node.name)
            else:
                self.classes.setdefault(node.name, set()).update(_bound_strings(node.body))

    @property
    def class_names(self) -> set[str]:
        return set().union(*self.classes.values()) if self.classes else set()


def string_constant_names(files: Iterable[Path]) -> set[str]:
    """Names bound at module level (including under a module-level ``if``/``try``, and tuple targets) or at class level
    to a string or bytes value in any of *files*."""

    def of_file(parsed: ParsedFile) -> set[str]:
        constants = _ModuleConstants(parsed.tree)
        return constants.module | constants.class_names

    return set(collected_over(files, of_file)[0])


def _name(node: ast.AST) -> "str | None":
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _module_names(rel: str) -> list[str]:
    """Every dotted name a file might be imported as: ``src/pkg/mod.py`` -> ``src.pkg.mod``, ``pkg.mod``, ``mod``."""
    parts = list(Path(rel).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return [".".join(parts[i:]) for i in range(len(parts)) if parts[i:]]


def _common_root(paths: list[Path]) -> Optional[Path]:
    if not paths:
        return None
    try:
        return Path(os.path.commonpath([str(resolve_cached(p).parent) for p in paths]))
    except ValueError as exc:
        logger.debug("paths share no common root: %s", type(exc).__name__)
        return None


@dataclass(frozen=True)
class _Side:
    """What one side of an identity comparison says, without its node: the kind, its names and what its imports resolve to."""

    kind: str  # "name", "attribute" or "other"
    name: "str | None" = None
    qualified: "str | None" = None
    owner: "str | None" = None  # an attribute: the last name of what it is read from
    head_qualified: "str | None" = None  # set when the read is rooted at an import: the dotted name of the whole read


@dataclass(frozen=True)
class _Comparison:
    line: int
    text: str
    sides: "tuple[_Side, ...]"


@dataclass(frozen=True)
class _FileFacts:
    path: Path
    constants: _ModuleConstants
    comparisons: "list[_Comparison]"


def _side(node: ast.AST, aliases: ImportAliases) -> _Side:
    kind = "name" if isinstance(node, ast.Name) else "attribute" if isinstance(node, ast.Attribute) else "other"
    head: ast.AST = node
    while isinstance(head, ast.Attribute):
        head = head.value
    imported = isinstance(head, ast.Name) and aliases.is_imported(head.id)
    return _Side(
        kind,
        _name(node),
        aliases.qualified_name(node) if kind != "other" else None,
        _name(node.value) if isinstance(node, ast.Attribute) else None,
        (aliases.qualified_name(node) or "") if imported else None,
    )


def _file_facts(parsed: ParsedFile) -> _FileFacts:
    aliases = ImportAliases.from_tree(parsed.tree)
    comparisons: "list[_Comparison]" = []
    for node in nodes_of(parsed.tree, ast.Compare):  # the index query: the comparisons, in walk order
        if not any(isinstance(op, (ast.Is, ast.IsNot)) for op in node.ops):
            continue
        sides = (node.left, *node.comparators)
        if any(isinstance(side, ast.Constant) and (side.value is None or side.value is Ellipsis or isinstance(side.value, bool)) for side in sides):
            continue
        comparisons.append(_Comparison(node.lineno, unparse_stable(node)[:100], tuple(_side(side, aliases) for side in sides)))
    return _FileFacts(parsed.path, _ModuleConstants(parsed.tree), comparisons)


class _Index:
    """String constants of every scanned module, reachable by the dotted names the module can be imported as."""

    def __init__(self, files: "list[_FileFacts]", base: Optional[Path]) -> None:
        self.by_file: dict[Path, _ModuleConstants] = {}
        self.by_module: dict[str, _ModuleConstants] = {}
        for one in files:
            self.by_file[one.path] = one.constants
            for name in _module_names(relative_posix(resolve_cached(one.path), resolve_cached(base)) if base is not None else one.path.name):
                self.by_module.setdefault(name, one.constants)
        self.all_class_names: set[str] = set().union(*(c.class_names for c in self.by_file.values())) if self.by_file else set()
        self.enum_names: set[str] = set().union(*(c.enum_classes for c in self.by_file.values())) if self.by_file else set()

    def is_string_constant(self, side: _Side, here: _ModuleConstants) -> bool:
        if side.kind == "name":
            if side.name in here.module or side.name in here.class_names:
                return True
            return self._qualified(side.qualified)
        if side.kind == "attribute":
            if self._qualified(side.qualified):
                return True
            if side.owner in self.enum_names:  # `NodeKind.CAUSE`: a member of an Enum class is a singleton
                return False
            # `self.SQL` / `Cls.SQL` / `obj.SQL`: an attribute read through an instance cannot be resolved statically, so
            # it is matched against the CLASS constants of the scanned modules (not their module-level names).
            # A lower-case class attribute read through an instance is a field and its default, not a constant: ``around.func`` is a node.
            name = side.name or ""
            if not (name.isupper() or side.owner in here.classes):
                return False
            return name in here.class_names or name in self.all_class_names
        return False

    def is_external(self, side: _Side) -> bool:
        """A dotted read rooted at an import of a module outside the scan (``inspect.Parameter.VAR_KEYWORD``)."""
        if side.head_qualified is None:
            return False
        parts = side.head_qualified.split(".")
        return not any(".".join(parts[:i]) in self.by_module for i in range(1, len(parts) + 1))

    def _qualified(self, qualified: Optional[str]) -> bool:
        if not qualified or "." not in qualified:
            return False
        module, _, name = qualified.rpartition(".")
        consts = self.by_module.get(module)
        return consts is not None and name in consts.module


def _find(files: "list[_FileFacts]", base: Optional[Path], names: "set[str] | None", root: "Path | None") -> list[str]:
    index = _Index(files, base)
    problems: list[str] = []
    for one in files:
        here = index.by_file[one.path]
        for comparison in one.comparisons:
            sides = comparison.sides
            if names is not None:
                hit = any(side.name in names for side in sides)
            else:
                hit = any(index.is_string_constant(side, here) for side in sides) and not any(index.is_external(side) for side in sides)
            if hit:
                rel = relative_posix(one.path, root) if root else one.path.as_posix()
                problems.append(f"{rel}:{comparison.line}: `{comparison.text}` compares a string constant by identity -- use ==")
    return problems


def _find_check(files: Iterable[Path], *, root: "Path | None" = None, names: "set[str] | None" = None) -> FileCheck:
    paths = [one_path(p) for p in files]
    base = root if root is not None else _common_root(paths)
    return listed_check(paths, lambda parsed: [_file_facts(parsed)], lambda facts, _scan: _find(facts, base, names, root), min_files=1)


@checked_per_file(_find_check)
def find_identity_comparisons(files: Iterable[Path], *, root: "Path | None" = None, names: "set[str] | None" = None) -> list[str]:
    """``path:line: ...`` for each ``is``/``is not`` against a string constant.

    A name counts when it resolves to a string constant of the module it comes from: defined in the same file, imported
    (``from queries import SQL``, ``queries.SQL``) from a scanned module that defines it as a string, or read as an
    attribute that is a class-level string constant. A same-named sentinel in another module (``MISSING = object()``
    here, ``MISSING = "missing"`` there) is not a string constant. With *names*, those names count wherever they appear.
    Files that cannot be parsed are not in this list; :func:`assert_no_identity_comparisons` fails on them.
    """
    return run_check(_find_check(files, root=root, names=names))


def _assert_check(files: Iterable[Path], *, root: "Path | None" = None, min_files: int = 1, allow_unparsed: bool = False) -> FileCheck:
    import pytest

    paths = [one_path(p) for p in files]

    def report(facts: "list[_FileFacts]", scan: ScanResult) -> None:
        if scan.parsed_count < min_files:
            pytest.fail(f"only {scan.parsed_count} file(s) scanned; expected at least {min_files} -- this would check nothing")
        problems = [
            f"{relative_posix(u.path, root) if root else u.path.as_posix()}:{u.line}: {u.kind}: {u.message}" for u in ([] if allow_unparsed else scan.unparsed)
        ]
        problems += _find(facts, root if root is not None else _common_root(paths), None, root)
        if problems:
            pytest.fail(f"{len(problems)} identity comparison(s) against a string constant, or unparsable file(s):\n  " + "\n  ".join(problems))

    return listed_check(paths, lambda parsed: [_file_facts(parsed)], report, min_files=min_files)


@checked_per_file(_assert_check)
def assert_no_identity_comparisons(files: Iterable[Path], *, root: "Path | None" = None, min_files: int = 1, allow_unparsed: bool = False) -> None:
    """Fail on an identity comparison against a string constant, on a file that cannot be parsed, and when fewer than
    *min_files* files parsed."""
    run_check(_assert_check(files, root=root, min_files=min_files, allow_unparsed=allow_unparsed))
