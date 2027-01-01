"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs.

Shared-gate counterpart for wall_clock_assertion: py_ci_shared.clock_day_boundary takes the other half
of the same proposal, a real clock shifted by part of a day. The two report disjoint shapes.
"""

from __future__ import annotations

import ast
from .._core.aliases import ImportAliases
from .._core.ast_try import TRY_NODES
from .._core.node_index import nodes_of
from .._core.scopes import functions_around
from .._core.shared_helpers import argument, constant_of, final_name, name_bindings, stored_targets
from pathlib import Path
from typing import Optional, Union

from ._base import (
    _words,
    _rel,
    Finding,
    file_in_tree,
    is_line_exempt,
    is_test_file,
    _DEFAULT_EXCLUDE_DIRS,
    each_py_file,
    _line_text,
    _read_src_lines,
    _safe_parse,
    walk_nodes,
    child_nodes,
)

__all__ = ["scan_deleted_attribute_read_unconditionally", "scan_sleep_then_assert", "scan_wall_clock_assertion"]

_FunctionDef = Union[ast.FunctionDef, ast.AsyncFunctionDef]

# --- tests whose PASS/FAIL depends on the machine rather than on the behaviour under test ----------
#
# Four separate rounds of CI-only failures came from this class while the whole suite was green on the
# dev box, so the shapes below are taken from those rounds rather than from a general list of things
# that could in principle differ between machines. Each one is a shape whose truth value is a property
# of the runner - how fast it is, how many samples a thread got through, which attributes this
# interpreter happens to have - and not a property of the code the test names.
#
# The rounds, and what each shape covers:
#
# 1. A test wrote a 20000-term expression and asserted the parser returned None. How deep an
#    expression a parser survives varies by interpreter version and platform: it blew the stack on
#    the dev box and parsed cleanly on twelve of the matrix's legs. NOT COVERED HERE - see the
#    package docs; the shape was measured and rejected because it cannot be separated from the
#    legitimate "oversized input hits a cap the test itself configures" test at a usable rate.
# 2. A monitor test slept a wall-clock 1.5s and then asserted a count that a sampling thread had
#    produced meanwhile; on a GPU-less runner the real sampler raised every interval, so the count
#    was whatever had elapsed (32, 41, 54 on different legs) instead of the one injected failure.
#    Covered by ``scan_sleep_then_assert``.
# 3. A test read ``ast.unparse`` unconditionally and then deleted it, to exercise the 3.8 fallback -
#    so it raised AttributeError on 3.8, the one interpreter whose fallback it exists to cover.
#    Covered by ``scan_deleted_attribute_read_unconditionally``.
# 4. Assertions on an elapsed wall-clock duration. Not one of the four rounds, but the same class,
#    and the one that pays for itself as a ratchet. Covered by ``scan_wall_clock_assertion``.

# Reading either of these is a wall-clock (or CPU-clock) sample; a difference of two of them is a
# duration, and an assertion on a duration is an assertion about the runner.
_TIMER_FUNCS = frozenset({"perf_counter", "perf_counter_ns", "monotonic", "monotonic_ns", "process_time", "process_time_ns", "time", "time_ns"})

# A sleep BELOW this is a scheduling yield - it hands the GIL over so another thread can run, and the
# assertion that follows is normally about what that thread did, not about how long it had. A sleep AT
# OR ABOVE it is the test paying real wall-clock time in the hope that enough happened meanwhile,
# which is exactly the failing shape. Measured over this repo's ~4900 tests: the unrestricted rule
# fires on 7 tests of which 3 are real, and this threshold selects those 3 and nothing else.
_WALL_CLOCK_SLEEP_SECONDS = 0.1

def _is_timer_call(node: ast.AST, aliases: ImportAliases) -> bool:
    """Whether ``node`` is a ``<module>.perf_counter()`` / ``.time()`` / ... clock reading, or the function imported from ``time``."""
    if not isinstance(node, ast.Call) or not aliases.is_called(node, _TIMER_FUNCS):
        return False
    dotted = aliases.qualified_name(node) or ""
    # `clock.monotonic()` of a test's own fake clock is not one; `loop.time()` of an event loop is.
    return dotted.startswith("time.") or (isinstance(node.func, ast.Attribute) and "loop" in dotted.rpartition(".")[0].lower())


def _is_timer_difference(node: ast.AST, readings: set[str], aliases: ImportAliases) -> bool:
    """Whether ``node`` is an elapsed duration: ``<clock>() - t0``, ``t1 - <clock>()``, or ``t1 - t0`` with both names in ``readings``.
    ``<clock>() - 3600`` is a point in time, not a duration."""
    if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub)):
        return False
    sides = [node.left, node.right]
    if any(isinstance(side, ast.Constant) for side in sides):
        return False
    return any(_is_timer_call(side, aliases) for side in sides) or all(isinstance(side, ast.Name) and side.id in readings for side in sides)


def _own_body_nodes(fn: ast.AST) -> list[ast.AST]:
    """Every node lexically inside ``fn`` but NOT inside a nested function, lambda or class.

    A ``time.sleep(0.1)`` inside a nested ``def task(): ...`` is the test's stand-in for a slow
    workload - the test is about the wrapper around it, and the sleep is an input, not a wait. Only
    the sleeps the test itself performs are waits, and only those are of interest.
    """
    out: list[ast.AST] = []
    stack: list[ast.AST] = [fn]
    while stack:
        node = stack.pop()
        for child in child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                continue
            out.append(child)
            stack.append(child)
    return out


def _test_functions(tree: ast.Module) -> list[_FunctionDef]:
    """Every ``test_*`` function in the module, methods of ``Test*`` classes included."""
    return [n for n in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef) if n.name.startswith("test_")]


def _durations(fn: _FunctionDef, aliases: ImportAliases) -> set[int]:
    """``id()`` of every node in ``fn`` that is an elapsed duration, written inline or held by a name."""
    body, pairs = list(walk_nodes(fn)), list(name_bindings(fn))
    readings = {name for name, value in pairs if _is_timer_call(value, aliases)}
    inline = {id(node) for node in body if _is_timer_difference(node, readings, aliases)}
    names = {name for name, value in pairs if id(value) in inline}
    return inline | {id(node) for node in body if isinstance(node, ast.Name) and node.id in names}


def _wall_clock_findings_in_fn(fn: _FunctionDef, rel: str, src_lines: list[str], aliases: ImportAliases) -> list[Finding]:
    """Findings for one test function: each assert comparing an elapsed duration."""
    findings: list[Finding] = []
    body = list(walk_nodes(fn))
    durations = _durations(fn, aliases)
    for node in body:
        if not isinstance(node, ast.Assert):
            continue
        compared = [side for part in nodes_of(node.test, ast.Compare) if isinstance(part, ast.Compare) for side in (part.left, *part.comparators)]
        if not any(id(side) in durations for side in compared) or is_line_exempt(src_lines, node.lineno, "wall_clock_assertion"):
            continue
        findings.append(
            Finding(
                check="wall_clock_assertion",
                severity="P2",
                file=rel,
                line=node.lineno,
                snippet=_line_text(src_lines, node.lineno),
                detail=(
                    f"{fn.name}() asserts on an elapsed wall-clock duration, so its verdict is a property of the runner's speed and clock resolution, "
                    "not of the code under test. Assert the observable outcome, or a ratio against a baseline measured on the same box."
                ),
            )
        )
    return findings


def scan_wall_clock_assertion(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a ``test_*`` function that asserts on an elapsed wall-clock duration.

    Matches an ``assert`` comparing a clock difference - written inline as ``time.perf_counter() - t0``
    or through the usual ``elapsed = time.time() - start`` variable - against anything. Both bound
    directions are reported: an upper bound fails when the runner is slower than the author's box
    (a cold CI container, a loaded shared runner, an emulated architecture), and a lower bound
    (``assert elapsed >= 0.01``) fails when the clock is coarser than the interval being timed, which
    on Windows' ``time.time()`` is a 15.6ms tick.

    The rule is deliberately blunt because the class is: there is no expression of "this took less
    than N seconds" that is a statement about the code rather than about the machine. A deliberate,
    generously-bounded performance smoke test is a legitimate use and is expected to be BASELINED
    with its reason written down - the value here is the ratchet, which stops the next one arriving
    unexamined, not a demand that the existing ones be deleted.

    Severity: P2. The test is real and its subject is real; only its verdict is the runner's.
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        if not is_test_file(py, root):
            return
        tree = _safe_parse(py)
        if tree is None:
            return
        if _TIMER_FUNCS.isdisjoint(_words(py, tree)):
            return
        aliases = ImportAliases.from_tree(tree)
        clocks = [call for call in nodes_of(tree, ast.Call) if _is_timer_call(call, aliases)]
        if not clocks:
            return  # most of a test tree: nothing to look at function by function
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        for fn in functions_around(tree, clocks):
            if not fn.name.startswith("test_"):
                continue
            findings.extend(_wall_clock_findings_in_fn(fn, rel, src_lines, aliases))

    each_py_file(root, exclude_dirs, visit)
    return findings


def _is_wall_clock_sleep(node: ast.AST, tree: ast.Module) -> bool:
    """A ``time.sleep``-style call whose literal argument (or the constant it names) is a real wall-clock interval."""
    if not isinstance(node, ast.Call) or not ImportAliases.from_tree(tree).is_called(node, "sleep"):
        return False
    interval = constant_of(argument(node, 0, "delay"), tree)
    if interval is None or not isinstance(interval.value, (int, float)) or isinstance(interval.value, bool):
        return False
    return interval.value >= _WALL_CLOCK_SLEEP_SECONDS


def scan_sleep_then_assert(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a ``test_*`` function that sleeps a real interval and then asserts on what happened meanwhile.

    Fires only when the sleep is (a) in the test's OWN body rather than in a nested workload stub,
    (b) a literal of at least ``_WALL_CLOCK_SLEEP_SECONDS``, and (c) followed by an assertion. That
    combination is a test waiting out a background worker: how many samples, retries or callbacks it
    observes is set by how much of the interval the runner actually gave that worker, so the number
    the assertion sees is the elapsed time in disguise. A monitor test of exactly this shape counted
    32, 41 and 54 sampling errors on three CI legs while asserting 1.

    The fix is always the same shape: wait on the event the test is really waiting for
    (``assert done.wait(30)``), which is fast when things work and diagnostic when they do not.

    Severity: P2. It can fail on a slow runner and, worse, pass vacuously on a fast one.
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        if not is_test_file(py, root):
            return
        tree = _safe_parse(py)
        if tree is None:
            return
        if "sleep" not in _words(py, tree):
            return
        in_file = {id(call) for call in nodes_of(tree, ast.Call) if _is_wall_clock_sleep(call, tree)}
        if not in_file:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        for fn in _test_functions(tree):
            own = _own_body_nodes(fn)
            sleeps = [node for node in own if isinstance(node, ast.Call) and id(node) in in_file]
            if not sleeps:
                continue
            first_sleep = min(sleeps, key=lambda c: c.lineno)
            if not any(isinstance(node, ast.Assert) and node.lineno > first_sleep.lineno for node in own):
                continue
            findings.append(
                Finding(
                    check="sleep_then_assert",
                    severity="P2",
                    file=rel,
                    line=first_sleep.lineno,
                    snippet=_line_text(src_lines, first_sleep.lineno),
                    detail=(
                        f"{fn.name}() sleeps a real interval and then asserts on what a background worker managed to do in it, so the asserted quantity is the runner's speed in disguise. Wait on the event itself (an Event/Condition with a generous timeout) instead."
                    ),
                )
            )

    each_py_file(root, exclude_dirs, visit)
    return findings


def _deleted_attributes(node: ast.AST, tree: ast.Module) -> list[tuple[ast.AST, str, int]]:
    """``(owner_expression, attribute_name, lineno)`` for each attribute this node removes.

    Two spellings remove an attribute: a bare ``del mod.attr``, and ``monkeypatch.delattr(mod, "attr")``.
    A ``delattr`` carrying ``raising=False`` is EXCLUDED: that keyword is precisely the statement
    "this attribute may legitimately not exist here", which is the missing precondition the rule is
    about, so a test that already declares it is correct by construction.
    """
    if isinstance(node, ast.Delete):
        return [(t.value, t.attr, node.lineno) for t in node.targets if isinstance(t, ast.Attribute)]
    if not isinstance(node, ast.Call) or final_name(node.func) != "delattr":
        return []
    raising = constant_of(argument(node, 2, "raising"), tree)
    owner, name = argument(node, 0, "target"), constant_of(argument(node, 1, "name"), tree)
    if (raising is not None and raising.value is False) or owner is None or name is None or not isinstance(name.value, str):
        return []
    return [(owner, name.value, node.lineno)]


def _is_always_there(owner: ast.AST, attr: str, aliases: ImportAliases, root: Path) -> bool:
    """Whether *owner* is a module of this tree that binds *attr* itself: no interpreter and no install lacks such an attribute."""
    module = aliases.qualified_name(owner)
    file = file_in_tree(module, root) if module else None
    tree = _safe_parse(file) if file is not None else None
    if tree is None:
        return False
    # Direct statements only: a name bound under `if` or `try` can be absent.
    defined = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    return any(
        (isinstance(stmt, defined) and stmt.name == attr)
        or (isinstance(stmt, (ast.Import, ast.ImportFrom)) and any((a.asname or a.name.split(".")[0]) == attr for a in stmt.names))
        or any(isinstance(target, ast.Name) and target.id == attr for target in stored_targets(stmt))
        for stmt in tree.body
    )


def _guarded_lines(fn: ast.AST) -> set[int]:
    """Line numbers inside a ``try`` or an ``if``/``else`` within ``fn`` - i.e. conditionally executed."""
    guarded: set[int] = set()
    for node in nodes_of(fn, *TRY_NODES, ast.If):
        if not isinstance(node, (*TRY_NODES, ast.If)):
            continue
        for inner in walk_nodes(node):
            lineno = getattr(inner, "lineno", None)
            if lineno is not None:
                guarded.add(lineno)
    return guarded


def _unguarded_first_reads(body: list[ast.AST], guarded: set[int]) -> dict[tuple[str, str], int]:
    """First line of each ``(owner, attr)`` attribute load in ``body`` that is not inside a try/if."""
    reads: dict[tuple[str, str], int] = {}
    for node in body:
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load) and node.lineno not in guarded:
            key = (ast.dump(node.value), node.attr)
            reads[key] = min(reads.get(key, node.lineno), node.lineno)
    return reads


def scan_deleted_attribute_read_unconditionally(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find a test that saves an attribute unconditionally and then deletes it to exercise its absence.

    ``unparse = ast.unparse`` followed by ``del ast.unparse`` reads as symmetric bookkeeping, but the
    save is an unguarded attribute access: on the interpreter where the attribute is genuinely
    missing - the one the fallback under test exists FOR - the test raises ``AttributeError`` before
    reaching the code it covers. The dev box, where the attribute exists, is the one environment that
    cannot show this. Exactly this cost a 3.8 leg on a test written to cover 3.8's fallback.

    The correct form states the precondition instead: ``saved = getattr(mod, "attr", None)``, delete
    only when it is there, restore only what was saved - or hand the whole dance to
    ``monkeypatch.delattr(mod, "attr", raising=False)``, which is why that spelling is not flagged.

    Only an UNGUARDED read is reported: a read already inside a ``try`` or an ``if`` has made the
    absence a case it handles. An attribute that a module of the scanned tree binds itself is there
    on every machine, so deleting it tests something else.

    Severity: P1. The test errors, rather than failing, on the one environment it was written for.
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        if not is_test_file(py, root):
            return
        tree = _safe_parse(py)
        if tree is None:
            return
        # Most test files have neither spelling, and their calls need no look.
        spellings = (ast.Delete, ast.Call) if "delattr" in _words(py, tree) else (ast.Delete,)
        if not any(_deleted_attributes(node, tree) for node in nodes_of(tree, *spellings)):
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        for fn in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
            body = list(walk_nodes(fn))
            reads = _unguarded_first_reads(body, _guarded_lines(fn))
            for node in body:
                for owner, attr, lineno in _deleted_attributes(node, tree):
                    first_read: Optional[int] = reads.get((ast.dump(owner), attr))
                    if first_read is None or first_read >= lineno or _is_always_there(owner, attr, aliases, root):
                        continue
                    findings.append(
                        Finding(
                            check="deleted_attribute_read_unconditionally",
                            severity="P1",
                            file=rel,
                            line=lineno,
                            snippet=_line_text(src_lines, lineno),
                            detail=(
                                f"{fn.name}() reads .{attr} unguarded at line {first_read} and deletes it here, so on the interpreter or install where .{attr} is genuinely absent - the very one this fallback covers - the test errors before reaching it. Use getattr(..., None), or monkeypatch.delattr(..., raising=False)."
                            ),
                        )
                    )

    each_py_file(root, exclude_dirs, visit)
    return findings
