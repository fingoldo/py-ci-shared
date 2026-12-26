"""``getattr(cfg, "field", <literal>)`` whose literal disagrees with the field's own default.

A config object is read defensively so a duck-typed stand-in still works, and the literal in the ``getattr`` becomes that
stand-in's effective default. When it disagrees with the schema's, the same setting means two things depending on which
object the caller passed: the shipped instance read ``reject_on_alpha_drift`` as False at the gate while the config
declared True, so a duck-typed config silently kept drifting specs the real one dropped.

The check resolves each site's field against the schema classes the caller supplies, compares the literal with the
field's declared default, and reports the mismatches. A field that no schema declares is ignored: the receiver is named
by convention, and the alternative would be a false report for every unrelated ``getattr(obj, "x", 0)``.

A caller may also pass ``dataclass_classes``: plain ``@dataclass``-decorated configs have no default-mismatch to
compare (a dataclass field's default is always what the class already gives you), but a ``getattr`` field that
NONE of them declare at all is a typo of a real one and is reported by name, on the same receiver-name scoping as
the pydantic check.

Usage from a repository's meta tests::

    from py_ci_shared.config_getattr_default_parity import assert_getattr_defaults_match_schema

    def test_getattr_defaults_match_the_config():
        assert_getattr_defaults_match_schema(files=SRC_FILES, repo_root=REPO_ROOT, schema_classes=[MyConfig], allowed={})

Counterpart: ``py_ci_shared.code_audit.getattr_literal_on_known_dataclass`` judges a plain-dataclass ``getattr`` site
directly; this module folds the same undeclared-field case in via ``dataclass_classes``, while keeping its own
default-value mismatch check pydantic-only.
"""

from __future__ import annotations

import ast
import dataclasses
import logging
from collections.abc import Iterable, Iterator, Mapping, Sequence, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from ._core import ScanResult, UnparsedFilesError
from ._core.node_index import walk as _fast_walk
from ._core.perfile import FileCheck, checked_per_file, listed_check, run_check
from ._core import ParsedFile

logger = logging.getLogger(__name__)

if TYPE_CHECKING:  # pydantic is a test-time dependency here, as in this package's other schema checks
    from pydantic import BaseModel

__all__ = [
    "GetattrDefault",
    "schema_field_defaults",
    "dataclass_field_names",
    "find_getattr_default_mismatches",
    "assert_getattr_defaults_match_schema",
    "DEFAULT_RECEIVER_NAMES",
    "DEFAULT_RECEIVER_SUFFIXES",
    "UNDECLARED",
]

DEFAULT_RECEIVER_NAMES: frozenset[str] = frozenset({"config", "cfg", "self.config", "self.cfg", "self._config"})
DEFAULT_RECEIVER_SUFFIXES: tuple[str, ...] = ("_config", "_cfg", ".config", ".cfg")

#: ``declared`` sentinel for a field none of the supplied dataclasses declare at all (a typo, not a mismatch).
UNDECLARED = object()


class GetattrDefault:
    """One ``getattr`` site: where it is, which field, what it falls back to, and what the schema declares."""

    __slots__ = ("declared", "field", "lineno", "literal", "path")

    def __init__(self, path: str, lineno: int, field: str, literal: Any, declared: Any) -> None:
        self.path = path
        self.lineno = lineno
        self.field = field
        self.literal = literal
        self.declared = declared

    def __repr__(self) -> str:
        if self.declared is UNDECLARED:
            return f"{self.path}:{self.lineno} {self.field}={self.literal!r}: no dataclass here declares `{self.field}`"
        return f"{self.path}:{self.lineno} {self.field}={self.literal!r} vs the config's {self.declared!r}"


def _receiver_name(node: ast.expr) -> str | None:
    """``cfg`` / ``self.config`` / ``x_config`` spelled back out, or None for anything else."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    return None


def _is_config_receiver(name: str | None, receiver_names: frozenset[str], receiver_suffixes: Sequence[str]) -> bool:
    """True for a receiver that reads as one of the caller's config objects, by exact name or by suffix.

    A repository with several config classes passes the names and suffixes of the one it is checking, so a field name two
    configs share (``enabled``, ``random_state``) is not read off the wrong schema.
    """
    if name is None:
        return False
    return name in receiver_names or (bool(receiver_suffixes) and name.endswith(tuple(receiver_suffixes)))


def schema_field_defaults(schema_classes: Sequence[type["BaseModel"]]) -> dict[str, Any]:
    """``field name -> declared default`` across the given pydantic models; a field two models disagree on is dropped.

    Dropping the disagreements is what keeps a shared name such as ``random_state`` from being reported against whichever
    model happened to be listed first, and a required field (one with no default at all) is skipped.
    """
    seen: dict[str, Any] = {}
    conflicting: set[str] = set()
    for cls in schema_classes:
        for name, field in cls.model_fields.items():
            default = field.default
            if field.is_required() or type(default).__name__ == "PydanticUndefinedType":
                continue  # no declared default (required, or supplied by a default_factory) for a call site to contradict
            if name in seen and seen[name] != default:
                conflicting.add(name)
            seen[name] = default
    return {k: v for k, v in seen.items() if k not in conflicting}


def dataclass_field_names(dataclass_classes: Sequence[type]) -> frozenset[str]:
    """The union of field names declared by every plain ``@dataclass`` in *dataclass_classes*.

    Unioned rather than intersected, matching :func:`schema_field_defaults`'s treatment of same-named fields
    across models: a field is undeclared only when NONE of the caller's dataclasses has it. Anything that is not a
    dataclass raises ``TypeError``: skipping it would switch the typo check off without a word.
    """
    names: set[str] = set()
    for cls in dataclass_classes:
        if not dataclasses.is_dataclass(cls):
            raise TypeError(f"dataclass_classes holds {cls!r}, which is not a dataclass; pass pydantic models as schema_classes")
        names.update(f.name for f in dataclasses.fields(cls))
    return frozenset(names)


def _find_check(
    files: Iterable[Path],
    repo_root: Path,
    schema_classes: Sequence[type["BaseModel"]],
    receiver_names: frozenset[str] = DEFAULT_RECEIVER_NAMES,
    receiver_suffixes: Sequence[str] = DEFAULT_RECEIVER_SUFFIXES,
    dataclass_classes: Sequence[type] = (),
) -> FileCheck:
    def report(found: "list[GetattrDefault]", scan: ScanResult) -> "list[GetattrDefault]":
        if scan.unparsed:
            raise UnparsedFilesError(_unparsed_message(scan))
        return found

    return _mismatch_check(files, repo_root, schema_classes, receiver_names, receiver_suffixes, dataclass_classes, report)


@checked_per_file(_find_check)
def find_getattr_default_mismatches(
    files: Iterable[Path],
    repo_root: Path,
    schema_classes: Sequence[type["BaseModel"]],
    receiver_names: frozenset[str] = DEFAULT_RECEIVER_NAMES,
    receiver_suffixes: Sequence[str] = DEFAULT_RECEIVER_SUFFIXES,
    dataclass_classes: Sequence[type] = (),
) -> list[GetattrDefault]:
    """Every ``getattr(<config>, "<field>", <literal>)`` whose literal differs from the field's declared default,
    plus (when *dataclass_classes* is given) every site naming a field none of those dataclasses declares at all.

    A file that cannot be read or parsed raises ``_core.UnparsedFilesError`` instead of being skipped.
    """
    return run_check(_find_check(files, repo_root, schema_classes, receiver_names, receiver_suffixes, dataclass_classes))


def _mismatch_check(
    files: Iterable[Path],
    repo_root: Path,
    schema_classes: Sequence[type["BaseModel"]],
    receiver_names: frozenset[str],
    receiver_suffixes: Sequence[str],
    dataclass_classes: Sequence[type],
    finish: "Callable[[list[GetattrDefault], ScanResult], Any]",
) -> FileCheck:
    """The check of *files* whose *finish* gets the mismatches, sorted, with the scan."""
    per_file: "list[Callable[[ParsedFile], list[GetattrDefault]]]" = []

    def of_file(parsed: ParsedFile) -> "list[GetattrDefault]":
        if not per_file:
            per_file.append(_judge(schema_classes, receiver_names, receiver_suffixes, dataclass_field_names(dataclass_classes)))
        return per_file[0](parsed)

    def done(found: "list[GetattrDefault]", scan: ScanResult) -> Any:
        return finish(sorted(found, key=lambda g: (g.path, g.lineno, g.field)), scan)

    return listed_check([Path(p) for p in files], of_file, done, min_files=0, rel_root=repo_root)


def _unparsed_message(scan: ScanResult) -> str:
    return "could not read or parse, so their getattr fallbacks were not checked:\n  " + "\n  ".join(p.render() for p in scan.unparsed)


def _judge(
    schema_classes: Sequence[type["BaseModel"]],
    receiver_names: frozenset[str],
    receiver_suffixes: Sequence[str],
    dataclass_fields: frozenset[str] = frozenset(),
) -> "Callable[[ParsedFile], list[GetattrDefault]]":
    """What one file's ``getattr`` fallbacks contradict in *schema_classes*."""
    declared = schema_field_defaults(schema_classes)
    if dataclass_fields:
        # Every pydantic field is declared, required and default_factory ones included, though only fields with a
        # literal default are in ``declared``: without them a real field read as a typo.
        dataclass_fields = dataclass_fields | {name for cls in schema_classes for name in cls.model_fields}

    def of_file(parsed: ParsedFile) -> "list[GetattrDefault]":
        out: list[GetattrDefault] = []
        for node, field, default_node in _config_getattrs(parsed.tree, receiver_names, receiver_suffixes):
            found = _judge_default(parsed.rel, node.lineno, field, default_node, declared, dataclass_fields)
            if found is not None:
                out.append(found)
        return out

    return of_file


def _config_getattrs(tree: ast.AST, receiver_names: frozenset[str], receiver_suffixes: Sequence[str]) -> Iterator[tuple[ast.Call, str, ast.expr]]:
    """``(call, field, default)`` for every three-argument ``getattr(<config>, "field", default)`` in *tree*."""
    for node in _fast_walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "getattr" and len(node.args) == 3):
            continue
        receiver, name_node, default_node = node.args
        if not _is_config_receiver(_receiver_name(receiver), receiver_names, receiver_suffixes):
            continue
        if isinstance(name_node, ast.Constant) and isinstance(name_node.value, str):
            yield node, name_node.value, default_node


def _literal_or_none(node: ast.expr) -> Any:
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError) as exc:
        logger.debug("default is not a literal: %s", type(exc).__name__)
        return None


def _judge_default(
    rel: str, lineno: int, field: str, default_node: ast.expr, declared: Mapping[str, Any], dataclass_fields: frozenset[str]
) -> Optional[GetattrDefault]:
    """The mismatch one ``getattr`` default makes against the schema, or None."""
    if field not in declared:
        if dataclass_fields and field not in dataclass_fields:
            return GetattrDefault(rel, lineno, field, _literal_or_none(default_node), UNDECLARED)
        return None
    try:
        literal = ast.literal_eval(default_node)
    except (ValueError, SyntaxError, TypeError) as exc:
        logger.debug("default is not a literal, treated as computed: %s", type(exc).__name__)
        return None  # a computed fallback is not a competing default
    if literal != declared[field] or type(literal) is not type(declared[field]):
        return GetattrDefault(rel, lineno, field, literal, declared[field])
    return None


def _assert_check(
    files: Iterable[Path],
    repo_root: Path,
    schema_classes: Sequence[type["BaseModel"]],
    allowed: Mapping[str, str] | None = None,
    min_files: int = 1,
    receiver_names: frozenset[str] = DEFAULT_RECEIVER_NAMES,
    receiver_suffixes: Sequence[str] = DEFAULT_RECEIVER_SUFFIXES,
    dataclass_classes: Sequence[type] = (),
    allow_unparsed: bool = False,
) -> FileCheck:
    def report(found: "list[GetattrDefault]", scan: ScanResult) -> None:
        if scan.parsed_count < min_files:
            raise AssertionError(f"parsed only {scan.parsed_count} files (< {min_files}); the scan lost its subject")
        accepted = dict(allowed or {})
        empty = sorted(k for k, v in accepted.items() if not str(v).strip())
        if empty:
            raise AssertionError(f"allowed fields need a reason: {empty}")
        bad = [g for g in found if g.field not in accepted]
        stale = sorted(set(accepted) - {g.field for g in found})
        msgs = []
        if scan.unparsed and not allow_unparsed:
            msgs.append(_unparsed_message(scan))
        if bad:
            msgs.append(
                "getattr fallbacks that contradict the config's own default (a duck-typed config silently gets the "
                "other behaviour): " + "; ".join(map(repr, bad))
            )
        if stale:
            msgs.append(f"allowed fields whose sites now agree with the config: {stale}")
        if msgs:
            raise AssertionError("\n".join(msgs))

    return _mismatch_check(files, repo_root, schema_classes, receiver_names, receiver_suffixes, dataclass_classes, report)


@checked_per_file(_assert_check)
def assert_getattr_defaults_match_schema(
    files: Iterable[Path],
    repo_root: Path,
    schema_classes: Sequence[type["BaseModel"]],
    allowed: Mapping[str, str] | None = None,
    min_files: int = 1,
    receiver_names: frozenset[str] = DEFAULT_RECEIVER_NAMES,
    receiver_suffixes: Sequence[str] = DEFAULT_RECEIVER_SUFFIXES,
    dataclass_classes: Sequence[type] = (),
    allow_unparsed: bool = False,
) -> None:
    """Fail on a ``getattr`` fallback that contradicts the config's own default, or that names a field none of
    *dataclass_classes* declares at all.

    ``allowed`` maps a field name to the reason its sites may differ (a deliberately stricter fallback for a duck-typed
    caller, say); an empty reason is rejected, and an entry with nothing left to excuse must be removed.
    """
    run_check(_assert_check(files, repo_root, schema_classes, allowed, min_files, receiver_names, receiver_suffixes, dataclass_classes, allow_unparsed))
