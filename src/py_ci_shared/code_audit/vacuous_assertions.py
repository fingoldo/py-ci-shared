"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""
from __future__ import annotations

import ast
from pathlib import Path

from ._base import walk_tree, Finding, is_test_file, _DEFAULT_EXCLUDE_DIRS, _iter_py_files, _line_text, _read_src_lines, _safe_parse, walk_nodes

__all__ = ["scan_tautological_is_not_none_only_tests", "scan_vacuous_assertions"]

# --- vacuous / tautological test assertions -------------------------------
#
# Class of bug confirmed repeatedly in the 2026-07-21 test-suite-quality audit:
# `assert result is None or isinstance(result, dict)` when the function's only possible outcomes
# ARE `None` or a dict (a pyutilz serialization test); `assert len(d) > 0 or d == {}` -- a logical
# tautology for a dict, since `len(d)==0` and `d=={}` are equivalent (a pyutilz web test); a bare
# `assert True` after a block that would already have failed via pytest.fail in its own except
# clause (a pyutilz numba test). These pass regardless of what the tested code actually does,
# so a real regression sails through silently.


def _looks_like_full_domain_or(node: ast.BoolOp) -> bool:
    """Heuristic: an ``A or B`` (or longer) boolop where every operand is a comparison of the
    SAME left-hand target against ``None``/an empty-collection-literal, or an ``isinstance(X, T)``
    call on that same target -- i.e. the assertion accepts "None, empty, or any instance of T",
    which is every value that target's static type could plausibly hold. Conservative: only
    flags when there are >=2 operands and every operand matches one of the known-vacuous shapes.
    """
    if not isinstance(node.op, ast.Or) or len(node.values) < 2:
        return False
    targets: set[str] = set()
    for operand in node.values:
        target = _vacuous_operand_target(operand)
        if target is None:
            return False
        targets.add(target)
    # All operands matched a known-vacuous shape AND they all refer to the same target
    # (otherwise it's a legitimate multi-variable check, not a single-value "accept anything").
    return len(targets) == 1


def _vacuous_operand_target(operand: ast.expr) -> str | None:
    """The dumped target of an operand in a known-vacuous shape (``X is None``, ``X == {}``, ``isinstance(X, T)``,
    ``len(X) > 0``), or None when the operand is not one of those shapes."""
    if isinstance(operand, ast.Compare) and len(operand.ops) == 1:
        left = operand.left
        op = operand.ops[0]
        right = operand.comparators[0]
        # X is None / X == {} / X == [] / X == ""
        if isinstance(op, ast.Is) and isinstance(right, ast.Constant) and right.value is None:
            return ast.dump(left)
        if isinstance(op, ast.Eq) and isinstance(right, (ast.Dict, ast.List, ast.Constant)) and _is_empty_literal(right):
            return ast.dump(left)
        # Shape: the length of X compared as greater than zero (paired with X == {} elsewhere -- tautology for any Sized)
        if isinstance(op, (ast.Gt, ast.GtE)) and isinstance(left, ast.Call) and isinstance(left.func, ast.Name) and left.func.id == "len" and left.args:
            return ast.dump(left.args[0])
        return None
    # Shape: an isinstance call on some subject X with a type T.
    if isinstance(operand, ast.Call) and isinstance(operand.func, ast.Name) and operand.func.id == "isinstance" and len(operand.args) == 2:
        return ast.dump(operand.args[0])
    return None


def _always_true(expr: ast.expr) -> bool:
    """``True``, or a length compared as at least zero."""
    if isinstance(expr, ast.Constant):
        return expr.value is True
    return (
        isinstance(expr, ast.Compare)
        and len(expr.ops) == 1
        and isinstance(expr.ops[0], ast.GtE)
        and isinstance(expr.left, ast.Call)
        and isinstance(expr.left.func, ast.Name)
        and expr.left.func.id == "len"
        and isinstance(expr.comparators[0], ast.Constant)
        and expr.comparators[0].value == 0
    )


def _weak_tail(node: ast.BoolOp) -> bool:
    """``<something about X> or X is not None``: whatever the other operands say about X, the whole only says that X is not None."""
    for index, operand in enumerate(node.values):
        if not (isinstance(operand, ast.Compare) and _is_bare_is_not_none(operand)):
            continue
        subject = ast.dump(operand.left)
        others = node.values[:index] + node.values[index + 1 :]
        if all(any(isinstance(sub, ast.expr) and ast.dump(sub) == subject for sub in walk_nodes(other)) for other in others):
            return True
    return False


def _is_empty_literal(right: ast.expr) -> bool:
    """True for ``{}``, ``[]``, ``None``, ``""`` and ``0`` -- the literals a vacuous "any empty" shape compares to."""
    if isinstance(right, ast.Dict):
        return not right.keys  # a non-empty literal is not a vacuous "any empty" shape
    if isinstance(right, ast.List):
        return not right.elts
    if isinstance(right, ast.Constant):
        return right.value in (None, "", 0)
    return False


def _is_bare_is_not_none(test: ast.AST) -> bool:
    """True if ``test`` is exactly ``X is not None`` or ``X != None`` (a single comparison, no
    boolop) -- the weakest possible "something came back" check, distinct from the ``A or B or ...``
    tautology shape ``_looks_like_full_domain_or`` targets."""
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1):
        return False
    op = test.ops[0]
    right = test.comparators[0]
    if not (isinstance(right, ast.Constant) and right.value is None):
        return False
    return isinstance(op, ast.IsNot) or isinstance(op, ast.NotEq)


def _collect_top_level_asserts(body: list[ast.stmt]) -> list[ast.Assert]:
    """Return every ``ast.Assert`` directly in ``body`` (not nested inside ``if``/``for``/``with``/
    ``try`` -- a function that conditionally asserts something stronger in a branch isn't vacuous,
    so only unconditional top-level asserts count toward "is this the ONLY check")."""
    return [s for s in body if isinstance(s, ast.Assert)]


def scan_tautological_is_not_none_only_tests(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find ``test_*`` functions whose ONLY unconditional assertion(s) are a bare ``X is not
    None``/``X != None`` check -- the function calls the code under test and confirms only that
    SOMETHING non-None came back, never any attribute/value/behavioral property of it. A regression
    that returns a different-but-still-non-None wrong value sails through undetected.

    Deliberately narrower than a raw grep for `is not None`: a function with an is-not-None assert
    PLUS at least one other, stronger assertion is not flagged -- only when EVERY top-level assert
    in the function is this one weak shape. Nested asserts (inside if/for/with/try) are not counted
    either way, matching this scanner's conservative-false-negative bias.

    Severity: P2, same tier as ``scan_vacuous_assertions``'s other tautology shapes.
    """
    findings: list[Finding] = []
    for py in _iter_py_files(root, exclude_dirs):
        if not py.name.startswith("test_"):
            continue
        tree = _safe_parse(py)
        if tree is None:
            continue
        src_lines = _read_src_lines(py)
        rel = py.relative_to(root).as_posix()
        for node in walk_tree(tree):
            if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")):
                continue
            asserts = _collect_top_level_asserts(node.body)
            if not asserts:
                continue
            if all(_is_bare_is_not_none(a.test) for a in asserts):
                findings.append(Finding(
                    check="tautological_is_not_none_only_test",
                    severity="P2",
                    file=rel,
                    line=node.lineno,
                    snippet=_line_text(src_lines, node.lineno),
                    detail=(
                        f"test function {node.name!r}'s only unconditional assertion(s) are a bare "
                        f"'is not None'/'!= None' check -- confirms something came back, never that "
                        f"it's the RIGHT thing. A regression returning a different wrong value passes."
                    ),
                ))
    return findings


def scan_vacuous_assertions(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
    test_glob: str = "test_*.py",
) -> list[Finding]:
    """Find `assert` statements in test files whose condition is true regardless of what the
    tested code actually does: a same-target ``A or B or ...`` boolop where every operand is a
    known-vacuous shape (``X is None``, ``X == {}``/``[]``/``""``, ``isinstance(X, T)``,
    ``len(X) > 0`` alongside ``X == {}``), or a bare ``assert True``/``assert 1``.

    Severity: P2 (the test runs and "passes" but verifies nothing about the code under test --
    a real regression in that code path goes undetected).
    """
    findings: list[Finding] = []
    for py in _iter_py_files(root, exclude_dirs):
        # `test_glob` is a GLOB, matched with fnmatch. It used to be compared for equality against
        # its own default, so any other value (`"check_*.py"`) scanned every .py file in the tree,
        # production modules included -- the exact inverse of what the parameter name promises.
        if not is_test_file(py, root, (test_glob,)):
            continue
        tree = _safe_parse(py)
        if tree is None:
            continue
        src_lines = _read_src_lines(py)
        rel = py.relative_to(root).as_posix()
        for node in walk_tree(tree):
            if not isinstance(node, ast.Assert):
                continue
            test = node.test
            if isinstance(test, ast.Constant) and test.value is True:
                findings.append(Finding(
                    check="vacuous_assertion",
                    severity="P2",
                    file=rel,
                    line=node.lineno,
                    snippet=_line_text(src_lines, node.lineno),
                    detail="`assert True` -- verifies nothing; if this follows a try/except that already pytest.fail()s on error, the assert is dead weight.",
                ))
            elif _always_true(test) or (isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or) and (any(map(_always_true, test.values)) or _weak_tail(test))):
                findings.append(Finding(
                    check="vacuous_assertion",
                    severity="P2",
                    file=rel,
                    line=node.lineno,
                    snippet=_line_text(src_lines, node.lineno),
                    detail="an operand is always true (`True`, `len(x) >= 0`), or the assertion says no more than `x is not None`. Assert the expected value instead.",
                ))
            elif isinstance(test, ast.BoolOp) and _looks_like_full_domain_or(test):
                findings.append(Finding(
                    check="vacuous_assertion",
                    severity="P2",
                    file=rel,
                    line=node.lineno,
                    snippet=_line_text(src_lines, node.lineno),
                    detail=(
                        "`A or B or ...` where every operand is a known-vacuous shape (is None / "
                        "== empty-literal / isinstance(X, T) / len(X)>0) on the SAME target -- "
                        "this accepts nearly any value the target could hold, so the assertion "
                        "passes regardless of what the tested code returns. Assert the actual "
                        "expected value instead."
                    ),
                ))
    return findings
