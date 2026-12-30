"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from .._core.ast_try import TRY_NODES
from .._core.shared_helpers import ASSIGNMENTS, assigned
from pathlib import Path

from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _safe_parse, _words, split_src_lines, walk_nodes
from .broad_except import _has_log_call, _has_raise, _is_broad_except, _is_log_call, _handler_has_documented_rationale

__all__ = ["DEFAULT_ESCALATION_ATTRS", "scan_log_only_except"]

# --- logged-but-not-escalated except ---------------------------------------

# Common names for a caller-visible collection an except handler is expected
# to append a failure marker to, when the surrounding code follows a
# "collect problems, report them at the end" convention (as opposed to
# failing fast). Projects with their own naming convention pass their own
# set via the ``escalation_attrs`` kwarg.
DEFAULT_ESCALATION_ATTRS: frozenset[str] = frozenset(
    {
        "validation_errors",
        "errors",
        "warnings",
        "issues",
        "problems",
        "failures",
    }
)


_ESCALATION_METHOD_NAMES = frozenset({"warn", "add_error", "add_warning"})  # the name alone is the signal, on any object
_COLLECTING = frozenset({"append", "extend"})


def _recorded_under(node: ast.AST) -> str | None:
    """The identifier a target expression is ultimately named by: the
    attribute name for ``x.error``, the bound name for a plain variable, or
    the string key for ``d["errors"]``. None for anything else."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        # python 3.8 wraps a simple subscript key in ast.Index; 3.9+ exposes the value directly.
        _slice = node.slice.value if isinstance(node.slice, ast.Index) else node.slice  # type: ignore[attr-defined]  # ast.Index only exists pre-3.9; guarded by the isinstance, but the checker runs on 3.9+ where neither the class nor its .value is declared
        if isinstance(_slice, ast.Constant) and isinstance(_slice.value, str):
            return _slice.value
    return None


def _looks_like_error_target(node: ast.AST) -> bool:
    """True when a target's name itself signals an error-collection
    convention this project didn't declare via ``escalation_attrs`` -- e.g.
    ``stats["errors"] += 1``, ``total_errors += len(batch)``,
    ``result.error = str(e)``. A substring match on "error" is deliberately
    broad: false negatives here (a genuinely unescalated failure) are worse
    than the rare false positive (an unrelated ``error`` in a variable
    name that isn't actually this handler's escalation path)."""
    name = _recorded_under(node)
    return name is not None and "error" in name.lower()


def _may_be_a_collection(value: ast.expr) -> bool:
    """False for a value that is plainly a number, a text or nothing: ``errors = row.get("errors") or 0`` reads a count that somebody else keeps."""
    parts: list[ast.expr] = []
    if isinstance(value, ast.BoolOp):
        parts = value.values
    elif isinstance(value, ast.IfExp):
        parts = [value.body, value.orelse]
    elif isinstance(value, ast.BinOp):
        parts = [value.left, value.right]
    if parts:
        known = [part for part in parts if not (isinstance(part, ast.Constant) and part.value is None)]
        return bool(known) and all(map(_may_be_a_collection, known))
    return not isinstance(value, (ast.Constant, ast.JoinedStr, ast.Compare))


def _file_uses_escalation_convention(tree: ast.Module, escalation_attrs: frozenset[str]) -> bool:
    """True if the file genuinely uses one of ``escalation_attrs`` as a collection being
    appended/extended/incremented to somewhere -- as opposed to a raw substring match on the
    file's text, which false-positives on an unrelated ``import warnings`` / ``warnings.warn(...)``
    (the stdlib module, not a caller's own accumulation collection -- "warnings" is in
    ``DEFAULT_ESCALATION_ATTRS`` and collides with this extremely common import), a docstring
    that happens to mention "errors" or "issues", ``ignore_errors=True`` kwargs, or
    ``pd.errors.PerformanceWarning``-shaped attribute access. Deliberately narrower than the
    per-handler ``_escalates_to`` check (excludes its blanket "any .warn()/.add_error() call"
    branch, which is a method-name signal independent of file-wide scope) since this only needs
    to confirm the naming convention is genuinely IN USE as a collection somewhere, not gate on
    a single handler's own escalation."""
    for node in nodes_of(tree, ast.Call, ast.AugAssign, *ASSIGNMENTS):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("append", "extend"):
            base = node.func.value
            if isinstance(base, (ast.Attribute, ast.Name)) and _recorded_under(base) in escalation_attrs:
                return True
        elif isinstance(node, ast.AugAssign) and _recorded_under(node.target) in escalation_attrs:
            return True
        elif any(_recorded_under(target) in escalation_attrs and _may_be_a_collection(value) for target, value in assigned(node)):
            return True
    return False


def _escalates_to(handler: ast.ExceptHandler, escalation_attrs: frozenset[str], aliases: ImportAliases) -> bool:
    """True if the handler body makes the failure observable to a caller
    through any of the escalation conventions seen in practice:

    - ``.append()``/``.extend()`` onto ``escalation_attrs`` or an
      error-named collection (``result.validation_errors.append(...)``,
      ``stats["errors"].append(...)``).
    - ``.warn()``/``.add_error()``/``.add_warning()`` on any object --
      distinct naming convention, method name alone is the signal.
    - An augmented increment of an error-named counter
      (``stats["errors"] += 1``, ``total_errors += len(batch)``).
    - A plain assignment to an error-named variable/attribute/key
      (``result.error = str(e)``, ``error_message = str(e)``) -- covers
      the common "stash it in a local, persist it after the loop" shape.
    - A ``return`` of a falsy sentinel (``False``, a tuple containing
      ``False``) or a dict literal with an error-named key
      (``return {"error": str(e)}``) -- the Phase0-style bool/dict-return
      escalation contract.
    """
    return any(_node_escalates(node, escalation_attrs, aliases) for node in walk_nodes(handler))


def _node_escalates(node: ast.AST, escalation_attrs: frozenset[str], aliases: ImportAliases) -> bool:
    """True when this single AST node is one of the escalation shapes ``_escalates_to`` recognises."""
    if isinstance(node, ast.Call):
        return _call_escalates(node, escalation_attrs, aliases)
    if isinstance(node, ast.AugAssign):
        return _looks_like_error_target(node.target)
    if isinstance(node, ast.Return) and node.value is not None:
        return _returns_failure_marker(node.value)
    return any(_looks_like_error_target(target) for target, _ in assigned(node))


def _call_escalates(node: ast.Call, escalation_attrs: frozenset[str], aliases: ImportAliases) -> bool:
    """True when this call appends/extends an escalation collection, or is a warn/add_error/add_warning."""
    if _is_log_call(node, _ESCALATION_METHOD_NAMES, aliases):
        return True
    if not (isinstance(node.func, ast.Attribute) and node.func.attr in _COLLECTING):
        return False
    base = node.func.value
    if isinstance(base, ast.Attribute) and base.attr in escalation_attrs:
        return True
    if isinstance(base, ast.Name) and base.id in escalation_attrs:
        return True
    return _looks_like_error_target(base)


def _returns_failure_marker(v: ast.expr) -> bool:
    """True for a returned falsy ``False``, a tuple holding ``False``, or a dict with an error-named key."""
    if isinstance(v, ast.Constant) and v.value is False:
        return True
    if isinstance(v, ast.Tuple) and any(isinstance(e, ast.Constant) and e.value is False for e in v.elts):
        return True
    return isinstance(v, ast.Dict) and any(isinstance(k, ast.Constant) and isinstance(k.value, str) and "error" in k.value.lower() for k in v.keys)


def _is_log_only_handler(handler: ast.ExceptHandler, escalation_attrs: frozenset[str], lines: list[str], aliases: ImportAliases) -> bool:
    """True when a broad handler logs the failure without re-raising, escalating, or carrying a documented rationale."""
    if not _is_broad_except(handler):
        return False
    if not _has_log_call(handler.body, aliases):
        return False  # scan_broad_except_swallows already covers the no-log case
    if _has_raise(handler.body):
        return False
    if _escalates_to(handler, escalation_attrs, aliases):
        return False
    return not _handler_has_documented_rationale(handler, lines)  # nosec / opportunistic / best-effort: a reviewed, intentional decision


def scan_log_only_except(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
    escalation_attrs: frozenset[str] = DEFAULT_ESCALATION_ATTRS,
) -> list[Finding]:
    """Find broad ``except`` handlers that log the failure but never
    escalate it to a caller-visible collection and never re-raise.

    Complements ``scan_broad_except_swallows``: that scanner flags
    handlers with NO log call at all. This one specifically targets the
    handler that DOES log (so it reads as "handled") but the log line is
    the only trace of the failure -- a caller inspecting the return
    value (or a persisted "was this successful" flag/counter derived
    from that value) has no way to learn anything failed. Concretely:
    a batch-save helper that catches a per-item DB error, logs a
    warning, and continues -- when the caller's success flag is computed
    from an in-memory list that was never told about the failure, the
    caller (and anything it persists) reports success at a lower true
    count.

    Only applies within files that reference at least one of
    ``escalation_attrs`` (a caller-visible list/collection naming
    convention, e.g. ``validation_errors``) SOMEWHERE -- if the
    convention isn't used at all in this file, it isn't the "collect
    problems, report at the end" pattern and silence is a design
    choice, not a gap. Scoped per-file (not per-function) to keep the
    walk a single flat pass over ``ast.Try`` nodes, matching the other
    scanners in this package -- a file with one function using the
    convention and an unrelated function that doesn't can produce an
    occasional false positive in the unrelated function; this scanner
    is advisory (P2) and meant to be reviewed, not auto-failed on.

    Severity: P2 (an operator sees a log line; a caller reading only the
    return value / persisted flag does not).
    """
    findings: list[Finding] = []
    named = all(map(str.isidentifier, escalation_attrs))  # then each is a word of a file that uses it

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        if (named and _words(py, tree).isdisjoint(escalation_attrs)) or not _file_uses_escalation_convention(tree, escalation_attrs):
            return
        src_lines = py.read_text(encoding="utf-8", errors="replace")
        lines = split_src_lines(src_lines)
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        for node in nodes_of(tree, *TRY_NODES):
            for handler in node.handlers:
                if not _is_log_only_handler(handler, escalation_attrs, lines, aliases):
                    continue
                findings.append(
                    Finding(
                        check="log_only_except",
                        severity="P2",
                        file=rel,
                        line=handler.lineno,
                        snippet=_line_text(lines, handler.lineno),
                        detail=(
                            "except handler logs the failure but never appends to "
                            f"a {sorted(escalation_attrs)} collection or re-raises -- "
                            "a caller reading only the return value / a persisted "
                            "success flag has no way to learn this failed, even "
                            "though this file otherwise uses that "
                            "collect-and-report convention."
                        ),
                    )
                )

    each_py_file(root, exclude_dirs, visit)
    return findings
