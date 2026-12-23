"""Shared check: a field a prompt or schema asks the model for is read by something, and stored.

WHERE THIS CAME FROM
--------------------
glossum's enrichment validator asked the model for ``ipa_correct`` on three surfaces, explained in prose why
it mattered, and no dataclass, parser or saver held it: the model paid output tokens to answer on every run
and the answer was discarded. Every existing gate started from the DATACLASS and traced forward, so a field
that never became a dataclass attribute was invisible to all of them. The prompt is the contract; this reads
the contract. The second half caught ``productivity``, which was parsed onto an object and then written to
no column -- consumed, by "does the name appear somewhere", and stored nowhere.

WHAT THIS PROVIDES
------------------
Building blocks, parameterised so a repository with file storage and dict schemas (autopsia) uses the same
checks as one with SQL and prose prompts (glossum):

* Where fields come from: :func:`keys_in_source` (JSON-shaped keys in a module's string literals) and
  :func:`keys_in_schema` (keys taken directly from a dict schema, e.g. one passed as ``json_schema=``).
  :func:`prompt_keys` combines them per file.
* What counts as a consumer: :func:`consumed_names`, with benchmark/gold modules excluded by path part or
  file-name fragment -- a grader reading raw output scores the model, it does not consume the field.
* Keys built at run time: :func:`accessor_keys`, from a caller-supplied accessor call pattern.
* What counts as stored: :func:`persisted_names_sql` (DDL columns and SQL bind names) and
  :func:`persisted_names_writer_keys` (dict keys written by the given writer modules, for file stores).
* The two findings: :func:`unconsumed_prompt_keys` and :func:`unpersisted_prompt_fields`.
* The gate's own blind spots, as checks: :func:`invisible_keys`, :func:`undemonstrated_fields`,
  :func:`structural_names_prompted`.

Baselining is the caller's (``py_ci_shared.meta_test_utils.findings_ratchet`` or ``baseline_ratchet``): some
entries are fields a model MAY volunteer and the pipeline reasonably ignores, and sorting those from real
losses is per-field work. What must not happen is a NEW unread field appearing silently.
"""

from __future__ import annotations

import ast
from ._core.unparse import unparse_stable
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from re import Pattern
from typing import Any

from ._core import DEFAULT_EXCLUDE, SourceError, UnparsedFilesError, iter_files, parse_source, parse_text, read_source
from ._core.node_index import walk as _fast_walk
from ._core.source import parse_expression

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_KEY",
    "DEFAULT_STRUCTURAL",
    "accessor_keys",
    "consumed_names",
    "ddl_columns",
    "declared_scalar_fields",
    "invisible_keys",
    "keys_in_schema",
    "keys_in_source",
    "persisted_names_sql",
    "persisted_names_writer_keys",
    "prompt_keys",
    "string_literals",
    "structural_names_prompted",
    "undemonstrated_fields",
    "unconsumed_prompt_keys",
    "unpersisted_prompt_fields",
]

#: A JSON key inside a prompt's schema fence: ``"field_name":``. Lowercase start and three characters keep
#: prose and CamelCase tag names out; :func:`invisible_keys` reports what this cannot see.
DEFAULT_KEY: Pattern[str] = re.compile(r'"([a-z][a-z0-9_]{2,})"\s*:')
#: Keys of a JSON-schema's own vocabulary, or of the request envelope, rather than model-emitted content. Keep
#: this to names no prompt asks the model to FILL: :func:`structural_names_prompted` fails if one is.
DEFAULT_STRUCTURAL: frozenset[str] = frozenset({"properties", "required", "description", "content", "model", "messages", "schema", "format", "enum", "default"})
_SCHEMA_VOCABULARY = frozenset(
    {
        "type",
        "properties",
        "required",
        "items",
        "enum",
        "description",
        "additionalProperties",
        "$schema",
        "$ref",
        "anyOf",
        "oneOf",
        "allOf",
        "minimum",
        "maximum",
        "minItems",
        "maxItems",
        "minLength",
        "maxLength",
        "pattern",
        "default",
        "title",
        "format",
        "$defs",
        "definitions",
        "const",
        "nullable",
        "examples",
    }
)
_ANY_KEY = re.compile(r'"([A-Za-z_][A-Za-z0-9_]*)"\s*:')
_BIND = re.compile(r":([a-z][a-z0-9_]{2,})\b")
_NAME = re.compile(r"[a-z][a-z0-9_]{2,}")
#: Schema keywords whose value maps NAMES to sub-schemas: the names are definitions, not fields; only the values
#: are searched.
_NAME_MAPS = frozenset({"$defs", "definitions", "patternProperties", "dependentSchemas"})


def _py_files(paths: Iterable[Path]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        p = Path(p)
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            out.extend(iter_files(p, ("*.py",), exclude=DEFAULT_EXCLUDE))
    return sorted(set(out))


def _parsed(paths: Iterable[Path]) -> "list[tuple[Path, str, ast.Module]]":
    """``(path, source, tree)`` per Python file. Raises :class:`UnparsedFilesError` naming every file that cannot be
    read or parsed: a prompt module on newer syntax than CI's interpreter must fail the gate, not contribute nothing."""
    out: list[tuple[Path, str, ast.Module]] = []
    problems: list[str] = []
    for path in _py_files(paths):
        try:
            source, tree = parse_source(path)
        except SourceError as exc:
            problems.append(str(exc))
            continue
        out.append((path, source, tree))
    if problems:
        raise UnparsedFilesError("prompt_field_parity cannot read these files, so their fields are unknown:\n  " + "\n  ".join(problems))
    return out


def _literals(tree: ast.AST) -> list[str]:
    return [n.value for n in _fast_walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def string_literals(src: str, *, strict: bool = True) -> list[str]:
    """Every string constant in a module's source. An unparsable module raises ``SyntaxError``: an empty answer would
    read as a module that asks for no fields. ``strict=False`` opts into the old empty answer."""
    try:
        tree = parse_text(src[1:] if src.startswith("\ufeff") else src)
    except SyntaxError:
        if strict:
            raise
        return []
    return _literals(tree)


def keys_in_source(src: str, *, key: Pattern[str] = DEFAULT_KEY, structural: Iterable[str] = DEFAULT_STRUCTURAL) -> set[str]:
    """JSON-shaped keys a module's string literals ask the model to emit, minus structural names."""
    skip = set(structural)
    return {k for lit in string_literals(src) for k in key.findall(lit) if k not in skip}


_JSON_TYPES = frozenset({"object", "array", "string", "number", "integer", "boolean", "null"})
_SCHEMA_MARKERS = ("properties", "$schema", "$ref", "anyOf", "oneOf", "allOf")


def _is_schema_node(node: Mapping[Any, Any]) -> bool:
    """Whether a dict is a JSON-schema node rather than an example payload: a schema marker, or a JSON ``type``."""
    kind = node.get("type")
    return any(m in node for m in _SCHEMA_MARKERS) or kind in _JSON_TYPES or (isinstance(kind, list) and bool(kind) and set(kind) <= _JSON_TYPES)


def _schema_node_keys(schema: Mapping[Any, Any]) -> set[str]:
    """Field names of a JSON-schema node: its ``properties`` names plus those found in nested schema positions."""
    found: set[str] = set()
    props = schema.get("properties")
    if isinstance(props, Mapping):
        found.update(str(k) for k in props)
        for sub in props.values():
            found |= keys_in_schema(sub)
    for k, v in schema.items():
        if str(k) in _NAME_MAPS and isinstance(v, Mapping):
            for sub in v.values():
                found |= keys_in_schema(sub)
        elif k != "properties" and str(k) in _SCHEMA_VOCABULARY:
            found |= keys_in_schema(v)
    return found


def _payload_keys(payload: Mapping[Any, Any]) -> set[str]:
    """Every key of an example payload (a dict that is not a schema node), recursively."""
    found: set[str] = set()
    for k, v in payload.items():
        found.add(str(k))
        found |= keys_in_schema(v)
    return found


def keys_in_schema(schema: Any) -> set[str]:
    """Field names taken directly from a dict schema, recursively.

    A JSON-schema node gives its ``properties`` names, and its vocabulary (``type``, ``items``, ``required``,
    ...) is not reported. A dict that is not a schema node -- an example payload such as ``{"claim": "...",
    "items": [...]}`` -- gives every key, since there ``items`` is a field the model fills.
    """
    found: set[str] = set()
    if isinstance(schema, Mapping):
        found |= _schema_node_keys(schema) if _is_schema_node(schema) else _payload_keys(schema)
    elif isinstance(schema, (list, tuple)):
        for item in schema:
            found |= keys_in_schema(item)
    return found


def prompt_keys(
    prompt_files: Iterable[Path],
    *,
    schemas: Mapping[str, Any] = {},
    key: Pattern[str] = DEFAULT_KEY,
    structural: Iterable[str] = DEFAULT_STRUCTURAL,
) -> dict[str, set[str]]:
    """``{field: {source, ...}}`` over prompt modules (by literal scan) and named dict ``schemas``."""
    structural = list(structural)  # consumed on more than one path below; a generator would be empty the second time
    out: dict[str, set[str]] = {}
    skip_structural = set(structural)
    for path, _source, tree in _parsed(prompt_files):
        for k in {k for lit in _literals(tree) for k in key.findall(lit) if k not in skip_structural}:
            out.setdefault(k, set()).add(path.name)
    skip = set(structural)
    for name, schema in schemas.items():
        for k in keys_in_schema(schema) - skip:
            out.setdefault(k, set()).add(name)
    return out


def consumed_names(
    source_roots: Iterable[Path],
    *,
    exclude: Iterable[Path] = (),
    exclude_parts: Iterable[str] = (),
    exclude_name_fragments: Iterable[str] = (),
) -> set[str]:
    """Every name code could read a field through: annotated attributes, attribute access, string literals
    shaped like a name (``.get("x")``, allowlists), and ``:bind`` parameters inside SQL literals.

    Generous on purpose: the question is "is it read at all". ``exclude`` drops the prompt modules themselves;
    ``exclude_parts`` / ``exclude_name_fragments`` drop benchmark and gold modules, which read raw output to
    score it rather than consume it.
    """
    excluded = {Path(p).resolve() for p in exclude}
    parts, fragments = set(exclude_parts), tuple(exclude_name_fragments)
    names: set[str] = set()
    kept = []
    for path in _py_files(source_roots):
        resolved = path.resolve()
        if resolved in excluded or any(e in resolved.parents for e in excluded):
            continue
        if parts & set(path.parts) or (fragments and any(f in path.name for f in fragments)):
            continue
        kept.append(path)
    for _path, _source, tree in _parsed(kept):
        for node in _fast_walk(tree):
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if _NAME.fullmatch(node.value):
                    names.add(node.value)
                names.update(_BIND.findall(node.value))
    return names


def accessor_keys(source_roots: Iterable[Path], accessor: Pattern[str]) -> set[str]:
    """Keys code builds at run time: ``accessor`` must capture ``(prefix, field)``, giving ``prefix_field``."""
    keys: set[str] = set()
    for _path, source, _tree in _parsed(source_roots):
        keys.update(f"{prefix}_{field}" for prefix, field in accessor.findall(source))
    return keys


def unconsumed_prompt_keys(
    keys: Mapping[str, Iterable[str]],
    consumed: set[str],
    *,
    built_at_run_time: set[str] = frozenset(),  # type: ignore[assignment]
    verdict_suffixes: Sequence[str] = ("_correct", "_correct_reason"),
) -> dict[str, list[str]]:
    """``{field: [sources]}`` for prompt fields nothing reads.

    A key the code builds at run time counts as read only when a real accessor call builds it -- never
    because its remainder after a prefix exists somewhere. Verdict fields (``*_correct``) are named exactly by
    a validator and are never cleared that way: stripping ``target_`` off ``target_gender_correct`` leaves the
    unrelated, consumed ``gender_correct``.
    """
    out: dict[str, list[str]] = {}
    for field, sources in sorted(keys.items()):
        if field in consumed:
            continue
        if not field.endswith(tuple(verdict_suffixes)) and field in built_at_run_time:
            continue
        out[field] = sorted(sources)
    return out


_CREATE_TABLE = re.compile(r"\bCREATE\s+(?:(?:GLOBAL|LOCAL)\s+)?(?:(?:TEMP|TEMPORARY|UNLOGGED)\s+)?TABLE\b[^(;]*\(", re.IGNORECASE)
_ADD_COLUMN = re.compile(r"\bADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?(\"(?:[^\"]|\"\")+\"|`[^`]+`|\[[^\]]+\]|\w+)\s+[A-Za-z]", re.IGNORECASE)
_COLUMN_HEAD = re.compile(r"\s*(\"(?:[^\"]|\"\")+\"|`[^`]+`|\[[^\]]+\]|[A-Za-z_]\w*)\s+[A-Za-z]")
_TABLE_CONSTRAINTS = frozenset({"constraint", "primary", "foreign", "unique", "check", "exclude", "index", "key", "like", "fulltext", "spatial", "period"})


def _unquote_identifier(name: str) -> str:
    if name[:1] == '"' and name[-1:] == '"':
        return name[1:-1].replace('""', '"')
    if name[:1] in ("`", "[") and len(name) > 1:
        return name[1:-1]
    return name


def _strip_sql_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", " ", sql)


def ddl_columns(ddl: str) -> set[str]:
    """Column names a DDL script creates: every column definition of every ``CREATE TABLE`` (any type, quoted or
    not; table constraints skipped) and every ``ALTER TABLE ... ADD [COLUMN]``."""
    sql = _strip_sql_comments(ddl)
    names: set[str] = set()
    for match in _CREATE_TABLE.finditer(sql):
        depth, start, items = 1, match.end(), []
        i = start
        while i < len(sql) and depth:
            ch = sql[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    items.append(sql[start:i])
            elif ch == "," and depth == 1:
                items.append(sql[start:i])
                start = i + 1
            elif ch in "'\"":
                end = sql.find(ch, i + 1)
                i = end if end != -1 else len(sql)
            i += 1
        for item in items:
            head = _COLUMN_HEAD.match(item)
            if head and head.group(1).lower() not in _TABLE_CONSTRAINTS:
                names.add(_unquote_identifier(head.group(1)))
    names.update(_unquote_identifier(m) for m in _ADD_COLUMN.findall(sql) if m.lower() not in _TABLE_CONSTRAINTS)
    return names


_DICT_KEY = re.compile(r'["\']([a-z][a-z0-9_]{2,})["\']\s*:')


def persisted_names_sql(ddl_files: Iterable[Path], writer_roots: Iterable[Path]) -> set[str]:
    """Names that reach a SQL database: DDL column names, and ``:bind`` names and dict keys in the writers."""
    names: set[str] = set()
    for f in ddl_files:
        names.update(ddl_columns(read_source(Path(f))))
    for _path, src, _tree in _parsed(writer_roots):
        names.update(_BIND.findall(src))
        names.update(_DICT_KEY.findall(src))
    return {n.lower() for n in names}


def persisted_names_writer_keys(writer_roots: Iterable[Path]) -> set[str]:
    """Names that reach a file store: dict keys written by the writer modules, as literals or ``dict(k=...)``."""
    names: set[str] = set()
    for _path, src, tree in _parsed(writer_roots):
        names.update(_DICT_KEY.findall(src))
        for node in _fast_walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
                names.update(kw.arg for kw in node.keywords if kw.arg)
    return names


_CONTAINERS = frozenset(
    {
        "list",
        "dict",
        "set",
        "tuple",
        "frozenset",
        "List",
        "Dict",
        "Set",
        "Tuple",
        "FrozenSet",
        "Sequence",
        "MutableSequence",
        "Mapping",
        "MutableMapping",
        "AbstractSet",
        "MutableSet",
        "Collection",
        "Iterable",
        "Iterator",
        "Deque",
        "deque",
        "DefaultDict",
        "defaultdict",
        "OrderedDict",
        "Counter",
        "ChainMap",
    }
)
_WRAPPERS = frozenset({"Optional", "Union", "Annotated", "ClassVar", "Final", "Required", "NotRequired", "ReadOnly"})


def _annotation_members(node: ast.AST) -> "list[ast.AST]":
    """Union members of an annotation, with ``Optional``/``Union``/``Annotated``/``ClassVar``... unwrapped."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            node = parse_expression(node.value)
        except SyntaxError as exc:
            logger.debug("annotation is not parseable, kept as-is: %s", type(exc).__name__)
            return [node]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _annotation_members(node.left) + _annotation_members(node.right)
    if isinstance(node, ast.Subscript):
        origin = unparse_stable(node.value).split(".")[-1]
        if origin in _WRAPPERS:
            inner = node.slice
            elts = inner.elts if isinstance(inner, ast.Tuple) else [inner]
            if origin == "Annotated":
                elts = elts[:1]
            return [m for e in elts for m in _annotation_members(e)]
    return [node]


def _is_container(annotation: ast.AST) -> bool:
    """Is any non-None member of *annotation* a container (``Sequence[str]``, ``Optional[list]``, ``frozenset[int]``)?"""
    for member in _annotation_members(annotation):
        target = member.value if isinstance(member, ast.Subscript) else member
        if isinstance(target, (ast.Name, ast.Attribute)) and unparse_stable(target).split(".")[-1] in _CONTAINERS:
            return True
    return False


def _scalar_annotations(cls: ast.ClassDef) -> list[tuple[str, str]]:
    """``(name, annotation)`` for each annotated attribute of ``cls`` that is not a container."""
    out = []
    for stmt in cls.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            ann = unparse_stable(stmt.annotation) if stmt.annotation else ""
            if not _is_container(stmt.annotation):
                out.append((stmt.target.id, ann))
    return out


def declared_scalar_fields(source_roots: Iterable[Path]) -> set[str]:
    """Names declared as an annotated, non-container field on a class.

    The narrowing that makes the persistence check usable: a prompt key someone declared as a scalar field is
    the shape that goes missing, while section CONTAINERS (``antonyms: list[...]``, a nested verdict object)
    reach storage through their own fields and would bury the real findings.
    """
    class_names: set[str] = set()
    candidates: list[tuple[str, str]] = []
    for _path, _source, tree in _parsed(source_roots):
        for node in _fast_walk(tree):
            if isinstance(node, ast.ClassDef):
                class_names.add(node.name)
                candidates.extend(_scalar_annotations(node))
    out: set[str] = set()
    for name, ann in candidates:
        bare = ann.replace('"', "").replace("'", "").replace("| None", "").replace("None |", "").strip()
        if bare.startswith("Optional[") and bare.endswith("]"):
            bare = bare[len("Optional[") : -1].strip()
        if bare not in class_names:
            out.add(name)
    return out


def unpersisted_prompt_fields(
    keys: Mapping[str, Iterable[str]],
    declared: set[str],
    persisted: set[str],
    *,
    column_prefixes: Sequence[str] = (),
    dynamic_prefixes: Sequence[str] = (),
) -> dict[str, list[str]]:
    """``{field: [sources]}`` for prompt fields declared as a scalar field and stored under no name.

    ``column_prefixes`` covers a naming convention for verdict columns (glossum stores ``x_correct`` as
    ``validation_x_correct``). This is a name-level check: a value stored under an unrelated name is a known
    false positive, and a name that exists in storage for a different table is a known false NEGATIVE --
    only a runtime sweep (``pyutilz.dev.persistence_sweep``) sees which row a value really reached.
    """
    out: dict[str, list[str]] = {}
    for field, sources in sorted(keys.items()):
        if field not in declared:
            continue
        if field in persisted or any(f"{p}{field}" in persisted for p in column_prefixes):
            continue
        if any(field.startswith(p) and field[len(p) :] in persisted for p in dynamic_prefixes):
            continue
        out[field] = sorted(sources)
    return out


def invisible_keys(src: str, *, key: Pattern[str] = DEFAULT_KEY) -> set[str]:
    """Keys in a module's literals that ``key`` cannot see (too short, upper-case start): the gate's blind spot."""
    return {k for lit in string_literals(src) for k in _ANY_KEY.findall(lit) if not key.fullmatch(f'"{k}":')}


def undemonstrated_fields(src: str, *, described: Pattern[str] = re.compile(r"`([a-z][a-z0-9_]*_correct)`"), key: Pattern[str] = DEFAULT_KEY) -> set[str]:
    """Fields a prompt describes in prose (backticked, by default ``*_correct``) but never shows in a JSON example.

    Such a field is invisible to a fence-reading gate, and the model has no example of how to emit it.
    """
    lits = string_literals(src)
    return {m for lit in lits for m in described.findall(lit)} - {k for lit in lits for k in key.findall(lit)}


def structural_names_prompted(sources: Iterable[str], *, structural: Iterable[str] = DEFAULT_STRUCTURAL, key: Pattern[str] = DEFAULT_KEY) -> set[str]:
    """Structural names that a prompt actually asks the model to fill: each is a permanent blind spot."""
    emitted = {k for src in sources for lit in string_literals(src) for k in key.findall(lit)}
    return set(structural) & emitted
