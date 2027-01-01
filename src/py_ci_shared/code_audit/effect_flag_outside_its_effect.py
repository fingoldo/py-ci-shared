"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from .._core.shared_helpers import assigned
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse

__all__ = ["scan_effect_flag_outside_its_effect"]

_EXIT_STMTS = (ast.Continue, ast.Return, ast.Raise, ast.Break)

# --- a success record set outside the conditional work it records ------------------------------
#
# A flag, set membership or counter says "X happened", and X itself sits inside an `if` that may
# not run. The record then outlives its referent, and every consumer downstream believes work was
# done that was not.
#
# Confirmed instances in one audited codebase:
#
# * `_kind_ok["pq"] = True` on a path where the parquet write was `if table.num_rows:` and the flag
#   assignment was not -- so an empty crawl advertised a file it had not written.
# * `reached_uids.add(job_uid)` on a branch whose own comment says "we never actually asked the
#   API", making circuit-breaker skips indistinguishable from successful reaches.
#
# The link between record and work is a SHARED name or key: the flag mentions the same string or
# variable the guarded call does. Without that, the rule would flag every assignment that follows
# an `if`, which is most of them.

_RECORD_VALUES = (True,)

# `self` and `cls` are mentioned by almost every statement in a method, so accepting either as
# the shared token between a guard and a record makes the link vacuous -- `self._ready = True`
# after an unrelated `if self._process.stdout:` was reported on exactly that basis.
_VACUOUS_TOKENS = frozenset({"self", "cls"})

# A guard whose body only logs guards no work: the statement after it is the work, and it is
# unconditional by design. `if verbose: logger.info(...)` followed by `res.add(str(obj))` is
# the canonical shape, and reporting it inverts the rule.
_LOGGING_RECEIVERS = frozenset({"log", "logger", "logging", "_log", "_logger"})


def _shared_tokens(node: ast.AST) -> set[str]:
    """Names and string literals mentioned anywhere in this node."""
    tokens: set[str] = set()
    for sub in nodes_of(node, ast.Name, ast.Attribute, ast.Constant):
        if isinstance(sub, ast.Name):
            tokens.add(sub.id)
        elif isinstance(sub, ast.Attribute):
            tokens.add(sub.attr)
        elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            tokens.add(sub.value)
    return tokens


def _is_a_success_record(stmt: ast.stmt) -> tuple[str, set[str]] | None:
    """(what it records, tokens it mentions) if this statement records that work happened."""
    # `is True`, never `== True`: `1 == True` and `1.0 == True` in Python, so an ordinary counter
    # assignment (`counts['rows'] = 1`) would otherwise be read as a boolean success flag.
    for target, value in assigned(stmt):
        if isinstance(value, ast.Constant) and any(value.value is v for v in _RECORD_VALUES):
            return "a True flag", _shared_tokens(target)
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        call = stmt.value
        # `.add` only, never `.append`. Appending to a list is ordinary accumulation and
        # produced 44 of this rule's 50 first hits with not one success record among them;
        # `set.add(id)` is the shape the evidence has -- membership standing for "this one was
        # reached".
        if isinstance(call.func, ast.Attribute) and call.func.attr == "add":
            return "a set membership", _shared_tokens(call)
    return None


def _tests_membership_of(test: ast.expr, record: ast.stmt) -> bool:
    """Does the guard test membership in the very container the record writes to?

    ``if sid in seen: report_duplicate(...)`` followed by ``seen.add(sid)`` is the
    seen-set idiom: the set tracks everything encountered, and the `if` REPORTS a
    repeat rather than gating the record. Moving the record inside -- the remedy
    this rule would otherwise suggest -- deletes the duplicate detection entirely.

    Keyed on the container identity rather than on what the guard's body does,
    because a body that only appends to an error list is ALSO the shape of the
    real defect (record success even though the branch failed). What separates
    them is that here the guard interrogates the same object the record mutates.
    """
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.In, ast.NotIn))):
        return False
    # Both sides are rendered by the same ast.dump within one run, and all this comparison needs is "is it the same expression".
    container = ast.dump(test.comparators[0])
    if isinstance(record, ast.Expr) and isinstance(record.value, ast.Call):
        func = record.value.func
        if isinstance(func, ast.Attribute):
            return ast.dump(func.value) == container
    return False


def _root_name(target: ast.expr) -> str | None:
    """The name at the root of ``name``, ``name[...]`` or ``name.attr``; None for any other target."""
    while isinstance(target, (ast.Subscript, ast.Attribute)):
        target = target.value
    return target.id if isinstance(target, ast.Name) else None


def _prepared_names(block: list[ast.stmt]) -> set[str]:
    """The names a guard body fills in, when the body does nothing else but fill them.

    Assignments to a name, to a subscript or attribute of it, and putting one of those same names into a
    container (``found.append(place)``). The guard then only prepares the object that a following record
    writes to, and the record belongs to the work of every item. Empty for any other body, so a guard that
    does work (``write_parquet(...)``) or that only appends something it did not prepare stays a guard.
    """
    filled: set[str] = set()
    put: list[ast.expr] = []
    for stmt in block:
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            # ``a.x, a.y = ...`` fills the same object twice over, so each element of a tuple target counts.
            leaves = [leaf for target in targets for leaf in (target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target])]
            roots = [_root_name(leaf) for leaf in leaves]
            if None in roots:
                return set()
            filled.update(root for root in roots if root is not None)
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Attribute) and stmt.value.args:
            put.extend(stmt.value.args)
        else:
            return set()
    if not filled or not all(isinstance(arg, ast.Name) and arg.id in filled for arg in put):
        return set()
    return filled - _VACUOUS_TOKENS


def _mentions(node: ast.AST, names: set[str]) -> bool:
    """Does this subtree read one of these names?"""
    return any(sub.id in names for sub in nodes_of(node, ast.Name))


def _names_bound_from(stmt: ast.stmt, names: set[str]) -> set[str]:
    """Plain names bound by ``stmt`` from a value that reads one of ``names``: ``cohort = out[key]`` makes
    ``cohort`` the same object as the prepared ``out[key]``."""
    if not isinstance(stmt, (ast.Assign, ast.AnnAssign)) or stmt.value is None or not _mentions(stmt.value, names):
        return set()
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    return {sub.id for target in targets for sub in nodes_of(target, ast.Name)}


def _is_empty_container(value: ast.expr, aliases: ImportAliases) -> bool:
    """``{}``, ``[]``, ``set()``, ``Counter()``, ``defaultdict(list)``."""
    if isinstance(value, ast.Dict):
        return not value.keys
    if isinstance(value, (ast.List, ast.Set, ast.Tuple)):
        return not value.elts
    name = aliases.called(value) if isinstance(value, ast.Call) else None
    return name == "defaultdict" or (name in {"set", "list", "dict", "Counter"} and not value.args)  # type: ignore[attr-defined]


def _only_initialises(block: list[ast.stmt], aliases: ImportAliases) -> bool:
    """Does this block do nothing but create an empty container?

    ``if key not in d: d[key] = set()`` is a lazy-initialisation guard, not the
    work a following ``d[key].add(...)`` records -- the record belongs to a
    DIFFERENT condition (typically an ``if already_seen: continue`` right after).
    Pairing the record with this guard reports the canonical seen-set idiom as a
    defect, and its suggested remedy -- move the record inside -- would break it.
    """
    values = [value for stmt in block for _, value in assigned(stmt)]
    if not all(isinstance(stmt, (ast.Assign, ast.AnnAssign)) and assigned(stmt) for stmt in block):
        return False
    containers = [value for value in values if not (isinstance(value, ast.Constant) and value.value is None)]
    return bool(containers) and all(_is_empty_container(value, aliases) for value in containers)


def _only_logs(block: list[ast.stmt], aliases: ImportAliases) -> bool:
    """Does this block do nothing but log? Then it is not the work a following record records."""
    calls = [sub for stmt in block for sub in nodes_of(stmt, ast.Call) if isinstance(sub, ast.Call)]
    if not calls:
        return False
    for call in calls:
        *_, receiver, function = ["", *(aliases.qualified_name(call) or "").split(".")]
        owner = call.func.value if isinstance(call.func, ast.Attribute) else None
        written = owner.id if isinstance(owner, ast.Name) else (owner.attr if isinstance(owner, ast.Attribute) else "")  # ``LOG as logger``
        logs = any(name.lower() in _LOGGING_RECEIVERS or name.lower().endswith(("logger", "_log")) for name in (receiver, written))
        if not logs and (receiver or function not in {"print", "str", "len", "type", "repr"}):
            return False
    return True


def _calls_in(node: ast.AST) -> bool:
    """Does this subtree contain a call? A guard with no call guards no work."""
    return bool(nodes_of(node, ast.Call))


#: What holds statements.
_WITH_BLOCKS = tuple(cls for cls in vars(ast).values() if isinstance(cls, type) and issubclass(cls, ast.AST) and "body" in cls._fields)


def _blocks(func: ast.AST) -> Iterator[list[ast.stmt]]:
    """Every statement list in this function, so the rule sees siblings rather than the whole tree."""
    for node in nodes_of(func, *_WITH_BLOCKS):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if isinstance(block, list) and block:
                yield block


def scan_effect_flag_outside_its_effect(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a success record set beside, rather than inside, the conditional work it records.

    An `if` guards a call; the statement after it records that the call happened. When the
    condition is false the record is written anyway, and every consumer believes work was done.
    That is how an empty crawl advertised a parquet file it had never written.

    The record and the work must share a name or a string key -- otherwise this would flag every
    assignment following an `if`. The record must also not appear INSIDE the guarded block, which
    is the correct form.
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        reported: set[tuple[str, int]] = set()  # `_blocks` yields nested statement lists, so one site can be visited more than once
        for func in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
            findings.extend(_function_findings(func, rel, src_lines, reported, aliases))

    each_py_file(root, exclude_dirs, visit)
    return findings


def _function_findings(func: ast.AST, rel: str, src_lines: list[str], reported: set[tuple[str, int]], aliases: ImportAliases) -> list[Finding]:
    """Findings for every guard ``if`` in ``func`` whose following sibling records work it guards."""
    out: list[Finding] = []
    for block in _blocks(func) if nodes_of(func, ast.If) else ():
        for index, stmt in enumerate(block[:-1]):
            if not isinstance(stmt, ast.If) or _is_exempt_guard(stmt, aliases):
                continue
            guarded_tokens = _shared_tokens(ast.Module(body=stmt.body, type_ignores=[]))
            finding = _first_unguarded_record(stmt, block[index + 1 :], guarded_tokens, rel, src_lines, reported)
            if finding is not None:
                out.append(finding)
    return out


def _is_exempt_guard(stmt: ast.If, aliases: ImportAliases) -> bool:
    """True when this guard must not be paired with a following record (no call, log-only, lazy init, or record inside)."""
    if stmt.orelse or not _calls_in(stmt):
        return True
    if _only_logs(stmt.body, aliases) or _only_initialises(stmt.body, aliases):
        return True
    # The correct form records INSIDE the guarded block; if it does, say nothing.
    if any(_is_a_success_record(inner) for inner in stmt.body):
        return True
    # A guarded block containing any early exit (continue/return/raise/break), at any depth, means the
    # record that follows is on the OTHER path by construction. Conservative on purpose: see _has_exit.
    return _has_exit(stmt)


def _has_exit(node: ast.AST) -> bool:
    """Does this subtree contain an early exit? A guard or follower with one is not reached on the success path."""
    return bool(nodes_of(node, *_EXIT_STMTS))


def _first_unguarded_record(
    stmt: ast.If,
    followers: list[ast.stmt],
    guarded_tokens: set[str],
    rel: str,
    src_lines: list[str],
    reported: set[tuple[str, int]],
) -> Finding | None:
    """The first sibling after ``stmt`` that records the guarded work outside its guard, or None.

    Scanning stops at the first follower containing an early exit: an unconditional terminator between the
    guard and the record puts the record on a different path entirely. A record that names an object the
    guard only prepares (see ``_prepared_names``) is the guard's own work being recorded, so it is not a finding.
    """
    subject = _prepared_names(stmt.body)
    for follower in followers:
        if _has_exit(follower):
            return None
        hit = _unguarded_record(stmt, follower, guarded_tokens)
        if hit is not None and (rel, follower.lineno) not in reported and not _mentions(follower, subject):
            reported.add((rel, follower.lineno))
            return _effect_finding(stmt, follower, hit[0], hit[1], rel, src_lines)
        subject |= _names_bound_from(follower, subject)
    return None


def _unguarded_record(stmt: ast.If, follower: ast.stmt, guarded_tokens: set[str]) -> tuple[str, list[str]] | None:
    """``(what, shared_tokens)`` when ``follower`` records a token the guard's work also names, else None."""
    record = _is_a_success_record(follower)
    if record is None:
        return None
    what, record_tokens = record
    shared = sorted(t for t in record_tokens & guarded_tokens if len(t) > 1 and t not in _VACUOUS_TOKENS)
    if not shared or _tests_membership_of(stmt.test, follower):
        return None
    return what, shared


def _effect_finding(stmt: ast.If, follower: ast.stmt, what: str, shared: list[str], rel: str, src_lines: list[str]) -> Finding:
    """Build the P2 finding for a record set outside the conditional work it records."""
    return Finding(
        check="effect_flag_outside_its_effect",
        severity="P2",
        file=rel,
        line=follower.lineno,
        snippet=_line_text(src_lines, follower.lineno),
        detail=(
            f"{what} recording `{shared[0]}` is set here, outside the `if` at "
            f"line {stmt.lineno} that guards the work it records. When that "
            "condition is false the record is written anyway, and every "
            "consumer downstream believes work was done that was not."
        ),
    )
