"""A field that says where a number comes from never gets a fact through a default.

``row.get("study_type", "cohort")`` turns "nobody wrote down what kind of study this is" into "this is a cohort study", and from there on the two cannot be
told apart. For the fields that a project names (the unit that was counted, the kind of study, the denominator, whether the statement is affirmed) the only
defaults are the words that say that nothing is known. Reported, for a field in *fields*:

* ``read-default``: ``row.get("f", "cohort")``, ``row.pop("f", ...)``, ``row.setdefault("f", ...)``, ``getattr(row, "f", "cohort")``;
* ``or-default``: ``row.get("f") or "cohort"``, ``str(row.get("f", "")) or "cohort"``, ``row["f"] or "cohort"``, ``row.f or "cohort"``, and
  ``row["f"] if "f" in row else "cohort"``;
* ``spread-default``: ``{"f": "cohort", **row}``, where the row that lacks the field keeps the fact written before it;
* ``declared-default``: ``f: str = "cohort"`` as a field of a class or a parameter of a function: whoever does not know it is not asked.

A default is a fact when it is a text outside *empty* (compared without case), a number other than zero, or ``True``; a name or ``Enum.MEMBER`` counts by the
text it was given in the same module, and by its own name when it was given none here. Nearest correct code, not reported: ``""``, ``None``, ``0``,
``"unknown"``, ``"unstated"``, a second field (``row.get("f") or row.get("g")``), a variable that holds what was read elsewhere.

Where the file guarantees the value by its making, the place says so: ``# default-ok: <reason>`` on the line or directly above it.

Usage in a consumer's meta test::

    from py_ci_shared.provenance_default_is_empty import assert_provenance_defaults_are_empty

    def test_an_unstated_field_is_no_fact():
        assert_provenance_defaults_are_empty("src", fields={"study_type", "counted_unit"})
"""

from __future__ import annotations

import ast
from collections.abc import Collection, Iterable, Iterator
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ParsedFile
from ._core.markers import marker_hint, marker_reason, own_lines
from ._core.node_index import walk
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check

__all__ = ["EMPTY_WORDS", "MARKER", "assert_provenance_defaults_are_empty", "find_facts_from_defaults"]

MARKER = "default-ok"
RULE_READ = "read-default"
RULE_OR = "or-default"
RULE_DECLARED = "declared-default"
RULE_SPREAD = "spread-default"
#: The words that say that nothing is known.
EMPTY_WORDS = frozenset({"", "unknown", "unstated", "not stated", "unspecified", "none", "(none)", "n/a", "?", "-"})
_Roots = Union[str, Path, Iterable[Union[str, Path]]]


def _texts(tree: ast.Module) -> dict[str, object]:
    """``NAME`` and ``Class.NAME`` -> the constant given to it at the top of the module or of a class."""
    found: dict[str, object] = {}
    for prefix, body in [("", tree.body), *((f"{node.name}.", node.body) for node in tree.body if isinstance(node, ast.ClassDef))]:
        for statement in body:
            if isinstance(statement, ast.Assign):
                targets = statement.targets
            elif isinstance(statement, ast.AnnAssign):
                targets = [statement.target]
            else:
                continue
            if isinstance(statement.value, ast.Constant):
                found.update((prefix + target.id, statement.value.value) for target in targets if isinstance(target, ast.Name))
    return found


def _fact(node: Optional[ast.expr], texts: dict[str, object], empty: Collection[str]) -> Optional[str]:
    """The fact that *node* states as a default, as source text; None when it states none."""
    if isinstance(node, ast.Constant):
        value: object = node.value
    elif isinstance(node, (ast.Name, ast.Attribute)):
        named = ast.unparse(node)
        last = named.rsplit(".", 1)[-1]
        if named in texts:
            value = texts[named]
        elif last.isupper():
            value = last.replace("_", " ")
        else:
            return None
    else:
        return None
    if isinstance(value, str):
        return None if value.strip().casefold() in empty else ast.unparse(node)
    return ast.unparse(node) if isinstance(value, (bool, int, float)) and value else None


def _field(node: ast.AST, fields: Collection[str]) -> Optional[str]:
    """The field of *fields* that *node* reads: a key, an attribute, a ``get``, each also inside ``str(...)`` and ``.strip()``."""
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        key = node.slice.value
        return key if isinstance(key, str) and key in fields else None
    if isinstance(node, ast.Attribute):
        return node.attr if node.attr in fields else None
    if not isinstance(node, ast.Call):
        return None
    named = _asked(node, fields)
    if named:
        return named[0]
    if isinstance(node.func, ast.Attribute) and not node.args:
        return _field(node.func.value, fields)
    return _field(node.args[0], fields) if isinstance(node.func, ast.Name) and len(node.args) == 1 else None


def _asked(node: ast.Call, fields: Collection[str]) -> Optional[tuple[str, Optional[ast.expr]]]:
    """``(field, default)`` of a ``get``, ``pop``, ``setdefault`` or ``getattr`` on one of *fields*."""
    if isinstance(node.func, ast.Attribute) and node.func.attr in {"get", "pop", "setdefault"}:
        arguments = node.args
    elif isinstance(node.func, ast.Name) and node.func.id == "getattr":
        arguments = node.args[1:]
    else:
        return None
    if not arguments or not isinstance(arguments[0], ast.Constant) or arguments[0].value not in fields:
        return None
    return str(arguments[0].value), arguments[1] if len(arguments) > 1 else None


def _declared(node: ast.AST, fields: Collection[str]) -> Iterator[tuple[ast.AST, str, Optional[ast.expr]]]:
    """``(place, field, default)`` of the fields of a class and of the parameters of a function."""
    if isinstance(node, ast.ClassDef):
        for statement in node.body:
            if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name) and statement.target.id in fields:
                value = statement.value
                if isinstance(value, ast.Call):
                    words = [word.value for word in value.keywords if word.arg == "default"]
                    value = words[0] if words else (value.args[0] if value.args else None)
                yield statement, statement.target.id, value
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        places = [*node.args.posonlyargs, *node.args.args]
        pairs = [*zip(places[::-1], node.args.defaults[::-1]), *zip(node.args.kwonlyargs, node.args.kw_defaults)]
        for argument, default in pairs:
            if argument.arg in fields:
                yield argument, argument.arg, default


def _before_a_record(node: ast.Dict, fields: Collection[str]) -> Iterator[tuple[str, ast.expr]]:
    """``(field, constant)`` of a dictionary of constants that a record is spread over: the constants are its defaults.

    A row built of read values and closed with ``**more`` states its own facts."""
    first = next((place for place, key in enumerate(node.keys) if key is None), 0)
    if not first or isinstance(node.values[first], ast.Call) or not all(isinstance(value, ast.Constant) for value in node.values[:first]):
        return
    for key, value in zip(node.keys[:first], node.values):
        if isinstance(key, ast.Constant) and key.value in fields:
            yield str(key.value), value


def _given(node: ast.AST, fields: Collection[str]) -> Iterator[tuple[ast.AST, str, str, Optional[ast.expr]]]:
    """``(place, rule, field, default)`` for every default that *node* gives."""
    for place, field, default in _declared(node, fields):
        yield place, RULE_DECLARED, field, default
    if isinstance(node, ast.Call):
        asked = _asked(node, fields)
        if asked:
            yield node, RULE_READ, asked[0], asked[1]
    elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        read = next((found for value in node.values[:-1] if (found := _field(value, fields))), None)
        if read:
            yield node, RULE_OR, read, node.values[-1]
    elif isinstance(node, ast.Dict):
        for key, value in _before_a_record(node, fields):
            yield value, RULE_SPREAD, key, value
    elif isinstance(node, ast.IfExp):
        read = _field(node.body, fields)
        if read:
            yield node, RULE_OR, read, node.orelse


def _check(
    root: _Roots, *, fields: Collection[str], empty: Collection[str] = EMPTY_WORDS, min_files: int = 1, allow_unparsed: bool = False, use_git: Optional[bool] = None
) -> FileCheck:
    """The gate as a per-file check."""
    if isinstance(fields, str) or not fields:
        raise ValueError("fields: name the fields that say where a number comes from, as a set of texts")
    named, nothing = frozenset(fields), frozenset(word.casefold() for word in empty)

    def findings_in(parsed: ParsedFile) -> Iterator[Finding]:
        """The findings of one file."""
        if not any(field in parsed.source for field in named):
            return
        texts = _texts(parsed.tree)
        for node in walk(parsed.tree):
            for place, rule, field, default in _given(node, named):
                fact = _fact(default, texts, nothing)
                if fact is None:
                    continue
                reason = marker_reason(parsed.lines, MARKER, *own_lines(place))
                if not reason:
                    said = f"{field} becomes {fact} where nobody stated it"
                    yield Finding(parsed.rel, getattr(place, "lineno", 1), rule, said + marker_hint(MARKER, reason))

    return findings_check(root, findings_in, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


@checked_per_file(_check)
def find_facts_from_defaults(
    root: _Roots, *, fields: Collection[str], empty: Collection[str] = EMPTY_WORDS, min_files: int = 1, allow_unparsed: bool = False, use_git: Optional[bool] = None
) -> list[Finding]:
    """Every default under *root* (a folder or a list of files) that states a fact for one of *fields*, sorted by path and line."""
    found: list[Finding] = run_check(_check(root, fields=fields, empty=empty, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
    return found


def _assert_check(
    root: _Roots, *, fields: Collection[str], empty: Collection[str] = EMPTY_WORDS, min_files: int = 1, allow_unparsed: bool = False, use_git: Optional[bool] = None
) -> FileCheck:
    """The gate with its verdict."""

    def report(found: list[Finding]) -> None:
        """Fail on any finding."""
        if found:
            raise AssertionError(
                f"{len(found)} default(s) state a fact that nobody wrote down; give an empty or unknown value, or refuse the record:\n  "
                + "\n  ".join(f.render() for f in found)
            )

    return _check(root, fields=fields, empty=empty, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_provenance_defaults_are_empty(
    root: _Roots, *, fields: Collection[str], empty: Collection[str] = EMPTY_WORDS, min_files: int = 1, allow_unparsed: bool = False, use_git: Optional[bool] = None
) -> None:
    """Fail on a default that states a fact for one of *fields* and gives no reason."""
    run_check(_assert_check(root, fields=fields, empty=empty, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
