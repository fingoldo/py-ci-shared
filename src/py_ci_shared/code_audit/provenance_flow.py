"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import difflib
import re
from collections.abc import Container, Iterator
from pathlib import Path

from .._core.aliases import ImportAliases
from .._core.assignments import ASSIGNMENTS, assigned
from .._core.node_index import docstring_ids, nodes_of
from .._core.shared_helpers import argument, constant_of, final_name, value_behind
from ._class_bases import modules_of
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, _subscript_index, module_level_names
from .getattr_unknown_attribute import TreeClasses, getattr_receiver_classes

__all__ = ["scan_record_field_flow"]

# --- a record field with only one side of the contract --------------------------------------------
#
# Two mirrored defects, confirmed together (Autopsia, 2026-07-26):
#
# - READ, NEVER WRITTEN. `triple.get("mechanism_modality", "")` reads a key no producer writes, so it
#   is always the default and the branch behind it never fires. `getattr(p, "quote_proves_relation",
#   True)` reads an attribute the dataclass does not declare, so the permissive default always wins
#   and a verification flag that exists elsewhere in the pipeline silently stops gating anything.
#   This direction is a bug on every run and is reported at P1.
#
# - WRITTEN, NEVER READ. `char_span`, `quote_tier`, `verbatim_rate`, `arguments_swapped`,
#   `relation_raw`, `shape_repairs`, `field_validation`, `modality_source`, `modality_model`,
#   `source_citation` -- all populated on every row, none consumed. Provenance that nothing reads is
#   provenance nobody can rely on; the cost is paid and the guarantee is not delivered. P2, OFF by
#   default: measured over that project it returned 732 hits, because a serialised envelope
#   legitimately carries fields for a consumer outside the scanned tree and this scan cannot see one.
#
# The default-bearing read is what makes the first direction dangerous, so a `.get(k)` or
# `getattr(o, k)` WITHOUT a default is not reported: it raises, which is a loud failure, not a silent one.

#
# "Nothing writes it" is a claim about the whole tree, so every way to give a field counts, not only a dict: an attribute
# (`self.k = v`), a field or a method of a class, a keyword argument (`Record(k=v)`), the name as a value (a column in a list, an
# option, a word that a Counter counts), and a query or a sample of JSON that names it (`SELECT a AS k`, `{ k other }`, `"k": 1`).
# So does a read without a default elsewhere, `row["k"]` or `o.k`: it would raise. Prose does not count, and neither does an adapter
# that hands the default on, `Record(k=raw.get("k", ""))`: the read cannot be its own proof.
#
# `getattr(o, "k", default)` is judged when `o` is known to be one of ours: `self`, a name annotated with a class of the tree or built from one.
# What an object of another package has, this tree cannot tell: a provider's `model_name` is no misspelling of our `module_name`.

_MIN_KEY_LEN = 3  # single letters and two-letter keys are loop variables and axis labels, not record fields
#: Mappings that somebody else fills: the environment, and what the other side of a connection sends.
_FILLED_OUTSIDE = frozenset({"environ", "env", "headers", "cookies"})

_SELECT, _FROM = re.compile(r"\bselect\b", re.IGNORECASE), re.compile(r"\bfrom\b", re.IGNORECASE)
#: A selection of GraphQL. ``{count}`` in a message is none.
_SELECTION = re.compile(r"\{\s+\w|\{\w+\s+\w")
_WORD = re.compile(r"\w+")
_JSON_KEY = re.compile(r"""["'](\w+)["']\s*:""")

_ASKING = frozenset({"get", "pop", "getattr", "hasattr", "setdefault"})

_Place = tuple[str, int]  # file and line


def _is_field_like(value: object) -> bool:
    """Whether the name looks like a record field rather than a local: no leading underscore, snake case."""
    return isinstance(value, str) and len(value) >= _MIN_KEY_LEN and not value.startswith("_") and value.replace("_", "").isalnum() and not value[0].isdigit()


class _Fields:
    """The fields that one file names, a dict with the line of the first place."""

    def __init__(self) -> None:
        self.written: dict[str, int] = {}  # into a record: {"k": v}, d["k"] = v, d.setdefault("k", v)
        self.keys: dict[str, int] = {}  # read as d.get("k", default)
        self.attributes: "list[tuple[str, int, set[str]]]" = []  # read as getattr(o, "k", default): the field, the line and the classes that o can be of
        self.plain: dict[str, int] = {}  # read as d["k"], which raises where the field is missing: a loud failure, not a silent one
        self.given: set[str] = set()  # to an object: o.k = v, a field or a method in a class body
        self.named: set[str] = set()  # k=v in a call, "k" as a value (a column, an option, a word that is counted), a word of a query


def _note(store: dict[str, int], node: "ast.expr | None", tree: ast.Module, line: int = 0) -> "ast.Constant | None":
    """Record the field that *node* spells, keyed so the same field is not reported twice; the constant behind *node*."""
    key = constant_of(node, tree) if node is not None else None
    if key is not None and node is not None and _is_field_like(key.value):
        store.setdefault(str(key.value), line or node.lineno)
    return key


def _filled_outside(mapping: ast.expr, tree: ast.Module) -> bool:
    """Whether somebody else gives *mapping* its keys: by its own name, by what the name stands for, or by what that copies (``dict(response.headers)``)."""
    aliases, value = ImportAliases.from_tree(tree), value_behind(mapping, tree)
    seen = [mapping, value]
    if isinstance(value, ast.BoolOp):  # response.headers or {}
        seen += value.values
    elif isinstance(value, ast.Call) and aliases.is_called(value, {"dict", "copy"}):
        copied = argument(value, 0) or (value.func.value if isinstance(value.func, ast.Attribute) else value)
        seen += [copied, value_behind(copied, tree)]
    return any(aliases.is_called(node, _FILLED_OUTSIDE) for node in seen)


def _asked_for(call: ast.Call, found: _Fields, tree: ast.Module, receivers: "dict[int, set[str]]") -> "ast.Constant | None":
    """Record the field that *call* reads with a default; the name that it asks for with or without one, which is no sign that the field is there. *receivers*:
    the classes that an object which is asked by ``getattr`` can be of."""
    if isinstance(call.func, ast.Name) and call.func.id in {"getattr", "hasattr"}:
        first, second = argument(call, 0), argument(call, 1)
        judged: dict[str, int] = {}
        key = _note(judged, second, tree, call.lineno)
        if len(call.args) == 3 and id(first) in receivers:
            found.attributes.extend((name, line, receivers[id(first)]) for name, line in judged.items())
        return key
    if not isinstance(call.func, ast.Attribute) or call.func.attr not in {"get", "pop"}:
        return None
    defaulted = call.func.attr == "get" and len(call.args) == 2 and not _filled_outside(call.func.value, tree)
    return _note(found.keys if defaulted else {}, argument(call, 0), tree, call.lineno)


_Reads = dict[object, set[int]]  # the texts by which each field is read through get, pop or getattr


def _hands_on(name: str, value: "ast.expr | None", reads: _Reads, tree: ast.Module) -> bool:
    """Whether *value*, which the field *name* gets, reads that field itself: ``Record(k=raw.get("k", ""))``, also through names for parts of it."""
    texts = reads.get(name)
    if not texts or value is None:
        return False
    todo, seen = [value], {id(value)}
    while todo:
        for node in nodes_of(todo.pop(), ast.Constant, ast.Name):
            if id(constant_of(node, tree)) in texts:
                return True
            behind = value_behind(node, tree) if isinstance(node, ast.Name) else node
            if behind is not node and id(behind) not in seen:
                seen.add(id(behind))
                todo.append(behind)
    return False


def _stored_attributes(tree: ast.Module, reads: _Reads) -> "Iterator[str]":
    """The attributes that the file gives to an object, without those that get what a read of the same field gave."""
    values = {id(target): value for node in nodes_of(tree, *ASSIGNMENTS) for target, value in assigned(node)}
    for node in nodes_of(tree, ast.Attribute):
        if isinstance(node.ctx, ast.Store) and not _hands_on(node.attr, values.get(id(node)), reads, tree):
            yield node.attr


def _note_the_keys(tree: ast.Module, found: _Fields, asked: "set[int]") -> None:
    """The keys of subscripts and of dict literals, and the strings that only ask whether a key is there."""
    for test in nodes_of(tree, ast.Compare):
        if isinstance(test.ops[0], (ast.In, ast.NotIn)):
            asked.add(id(constant_of(test.left, tree)))
    for item in nodes_of(tree, ast.Subscript):
        asked.add(id(_note(found.plain if isinstance(item.ctx, ast.Load) else found.written, _subscript_index(item), tree, item.lineno)))
    for record in nodes_of(tree, ast.Dict):
        for key in record.keys:
            _note(found.written, key, tree)  # the key's own line, not the literal's opening brace


def _collect(tree: ast.Module, modules: "Container[str]") -> _Fields:
    """Every place of the file that gives a field, names it or asks for it."""
    found = _Fields()
    asked: set[int] = set()  # the strings that only ask: row.get("k"), "k" in row
    reads: _Reads = {}
    calls = nodes_of(tree, ast.Call)
    asked_objects = [call.args[0] for call in calls if len(call.args) == 3 and isinstance(call.func, ast.Name) and call.func.id == "getattr"]
    receivers = getattr_receiver_classes(tree, asked_objects, modules) if asked_objects else {}
    for call in calls:
        name = final_name(call.func)
        if name not in _ASKING:
            continue
        key = _asked_for(call, found, tree, receivers)
        asked.add(id(key))
        if key is not None and name != "hasattr":
            reads.setdefault(key.value, set()).add(id(key))
        if name == "setdefault":
            _note(found.written, argument(call, 0), tree, call.lineno)
    _note_the_keys(tree, found, asked)
    found.named.update(word.arg for call in calls for word in call.keywords if word.arg and not _hands_on(word.arg, word.value, reads, tree))
    found.given.update(_stored_attributes(tree, reads))
    found.given.update(*(module_level_names(node) for node in nodes_of(tree, ast.ClassDef)))
    prose = docstring_ids(tree)
    for text in nodes_of(tree, ast.Constant):
        if isinstance(text.value, str) and id(text) not in asked and id(text) not in prose:
            found.named.update(_names_in(text.value))
    return found


def _is_query(text: str) -> bool:
    """SQL, or a selection of GraphQL: every word of it can be a field of the answer."""
    select = _SELECT.search(text)
    return (select is not None and _FROM.search(text, select.end()) is not None) or _SELECTION.search(text) is not None


def _names_in(text: str) -> list[str]:
    """The fields that a text names: the text itself when it is one word, those of a query and of a sample of JSON; none for prose."""
    if _is_field_like(text):
        return [text]
    return (_WORD if _is_query(text) else _JSON_KEY).findall(text)


class _Tree:
    """The fields of all files: where each is written and read first, and the names that are there in any form."""

    def __init__(self) -> None:
        self.written: dict[str, _Place] = {}
        self.keys: dict[str, _Place] = {}
        self._attributes: "list[tuple[str, _Place, set[str]]]" = []
        self.plain: dict[str, _Place] = {}
        self.given: set[str] = set()
        self.named: set[str] = set()

    def add(self, rel: str, found: _Fields) -> None:
        for total, names in ((self.written, found.written), (self.keys, found.keys), (self.plain, found.plain)):
            for name, line in names.items():
                total.setdefault(name, (rel, line))
        self._attributes.extend((name, (rel, line), classes) for name, line, classes in found.attributes)
        self.given |= found.given
        self.named |= found.named

    def attributes_of(self, ours: set[str]) -> dict[str, _Place]:
        """The fields that a ``getattr`` with a default reads from an object of one of the classes *ours*, each with the first place."""
        places: dict[str, _Place] = {}
        for name, place, classes in self._attributes:
            if not classes.isdisjoint(ours):
                places.setdefault(name, place)
        return places


def scan_record_field_flow(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
    known_external_fields: frozenset[str] = frozenset(),
    near_miss_only: bool = True,
    report_written_never_read: bool = False,
) -> list[Finding]:
    """Find record/envelope fields with a writer and no reader, or a defaulted reader and no writer.

    ``known_external_fields`` exempts keys that belong to somebody else's schema. Keep it short: a
    long exemption list means the scan is pointed at the wrong tree, not that the rule is wrong.

    ``near_miss_only`` (default True) restricts the read-never-written direction to keys that closely
    resemble a key the tree DOES write -- ``mechanism_modality`` beside ``modality_source``. Measured
    on a real project, the unrestricted form returned 93 hits of which the overwhelming majority were
    keys of somebody else's JSON (an NCBI response, an LLM payload, an environment variable), because
    "this dict came from outside" is not statically decidable. The near-miss restriction keeps the
    shape that is unambiguously a defect - you meant the other field - and discards the rest. Pass
    False for the exhaustive form when auditing a tree with no external boundaries.

    ``report_written_never_read`` (default False) enables the mirror direction. It is off by default
    because on that same project it returned 732 hits: every serialised artefact field, every
    argparse namespace key, every payload assembled for an outbound call. A rule needing an allowlist
    longer than itself does not survive contact with a team.

    Severity: P1 for a defaulted read of a key nothing writes (the default wins on every run, so the
    code behind it is unreachable), P2 for a written key nothing reads.
    """
    modules = modules_of(root, exclude_dirs)
    fields, classes = _Tree(), TreeClasses(modules)

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is not None:
            classes.add(tree)
            fields.add(_rel(py, root), _collect(tree, modules))

    each_py_file(root, exclude_dirs, visit)

    attributes = fields.attributes_of(classes.own())
    there = set(fields.written) | set(fields.plain) | fields.given | fields.named | known_external_fields
    findings: list[Finding] = []
    for reads, known, similar in (
        (fields.keys, there, fields.written.keys()),
        (attributes, there | classes.attribute_names(), fields.given),
    ):
        names = sorted(similar)
        for key in sorted(set(reads) - known):
            near = difflib.get_close_matches(key, names, n=1, cutoff=0.85)
            if near or not near_miss_only:
                findings.append(_never_written(key, reads[key], near, root))
    if report_written_never_read:
        unread = set(fields.written) - set(fields.keys) - set(attributes) - set(fields.plain) - known_external_fields
        findings += [_never_read(key, fields.written[key], root) for key in sorted(unread)]
    return findings


def _never_written(key: str, place: _Place, near: list[str], root: Path) -> Finding:
    rel, line = place
    near_note = f" Did you mean {near[0]!r}?" if near else ""
    return Finding(
        check="field_read_never_written",
        severity="P1",
        file=rel,
        line=line,
        snippet=_line_text(_read_src_lines(root / rel), line),
        detail=f"{key!r} is read with a default but nothing in this tree writes it -- the default wins on every run, so whatever depends on it never fires.{near_note}",
    )


def _never_read(key: str, place: _Place, root: Path) -> Finding:
    rel, line = place
    return Finding(
        check="field_written_never_read",
        severity="P2",
        file=rel,
        line=line,
        snippet=_line_text(_read_src_lines(root / rel), line),
        detail=f"{key!r} is written but never read -- provenance nobody consumes costs storage and delivers no guarantee.",
    )
