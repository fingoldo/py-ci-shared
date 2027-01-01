"""Variance, skewness and kurtosis built from raw power sums cancel catastrophically on large-offset data.

The one-pass textbook formula ``var = sum(x*x)/n - (sum(x)/n)**2`` subtracts two numbers that agree in almost every
digit whenever the data sit far from zero relative to their spread. A float64 carries about 16 digits, so a
mean of 1.7e9 (an epoch-seconds timestamp) with unit noise leaves ``E[x^2] ~ 2.9e18`` and a true variance of 1: the
difference is smaller than one ulp of the operands, and the result is rounding noise, negative or wildly too large.
In a feature pipeline the shipped instance reported a standard deviation of 51 against a true 0.98 on 1.7e9 plus unit
noise: no exception, a plausible-looking positive number, a feature silently carrying the wrong scale. The same
cancellation, worse, hits the third and fourth moments (``s3 - 3*m*s2 + 2*n*m**3``) that skewness and kurtosis expand
into, and the textbook fix is the same everywhere: centre first (two passes) or update with Welford's recurrence.

What is reported, per function (and module level), is a subtraction chain that combines
a raw power sum with a squared or cubed mean:

* the power sum is an accumulator fed by ``x*x``, ``x**2``, ``x**3`` or ``x**4`` (``s2 += x[i] * x[i]``), or a direct
  ``np.sum(x**2)`` / ``np.mean(x**2)`` / ``(x*x).sum()`` / ``np.dot(x, x)``;
* the subtracted term holds a mean (a ``sum``/``mean``/``average`` call, a first-power accumulator, or a name derived
  from either) squared or cubed: ``(s1/n)**2``, ``mean*mean``, ``n*mean*mean``, ``s1*s1/n``, ``np.mean(x)**2``.

So ``s2/n - (s1/n)**2``, ``s2 - n*mean*mean``, ``(s2 - s1*s1/n)/(n-1)``, ``np.mean(x**2) - np.mean(x)**2`` and the
binomial expansion of ``sum(x**3)`` are reported. Not reported: the centred two-pass form
(``np.sum((x - mean)**2)``, whose power base is itself a difference), Welford updates (no power sum), and
``np.var``/``np.std``.

Known false-positive shape: data that is provably small-offset (a z-scored column, a probability) computed with the
raw formula is reported too, since the parse cannot see the scale; suppress it on the statement with
``# moment-ok: <reason>``.

Usage in a consumer's meta test::

    from py_ci_shared.cancellation_prone_moments import assert_cancellation_prone_moments

    def test_no_cancellation_prone_moments():
        assert_cancellation_prone_moments("src")
"""

from __future__ import annotations

import ast
from ._core.scopes import functions_around
from ._core.unparse import unparse_stable
from collections.abc import Iterable
from pathlib import Path
from typing import Optional, Union

from ._core.scopes import function_nodes
from ._core import Baseline, Finding, nodes_of, parent_of
from ._core.markers import has_marker, own_lines
from ._core.call_names import call_name as _call_name
from ._core.scan import by_line
from ._core import ParsedFile
from ._core.shared_helpers import dotted_key
from ._core.perfile import FileCheck, checked_per_file, run_check, under_check
from typing import Any

__all__ = ["RULE", "assert_cancellation_prone_moments", "find_cancellation_prone_moments"]

RULE = "cancellation-prone-moments"
SUPPRESSION = "# moment-ok:"

_FIRST_SUM_CALLS = frozenset({"sum", "mean", "average", "nansum", "nanmean", "fsum"})


def _same(a: ast.AST, b: ast.AST) -> bool:
    if a.__class__ is not b.__class__:
        return False
    if isinstance(a, ast.Name) and isinstance(b, ast.Name):
        return a.id == b.id  # nearly every question, answered without a dump
    if isinstance(a, ast.Attribute) and isinstance(b, ast.Attribute):
        return a.attr == b.attr and _same(a.value, b.value)
    return ast.dump(a) == ast.dump(b)


def _is_power(node: ast.AST) -> bool:
    """``x*x``, ``x**2``/``**3``/``**4`` (also ``x*x*x``) where the base is not a difference, i.e. not centred."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
        exponent = node.right
        return isinstance(exponent, ast.Constant) and exponent.value in (2, 3, 4) and not _centred(node.left) and not isinstance(node.left, ast.Constant)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        factors = _factors(node)
        return (
            len(factors) >= 2
            and not any(isinstance(f, ast.Constant) or _centred(f) for f in factors)
            and any(_same(f, g) for f in factors for g in factors if f is not g)
        )
    return False


def _centred(node: ast.AST) -> bool:
    return isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Sub, ast.Add))


def _factors(node: ast.AST) -> list[ast.AST]:
    """Operands of a ``*``/``/`` chain, flattened: ``n * m * m / k`` -> ``[n, m, m, k]``."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mult, ast.Div)):
        return _factors(node.left) + _factors(node.right)
    return [node]


def _is_power_sum_call(node: ast.AST) -> bool:
    """``np.sum(x**2)``, ``np.mean(x*x)``, ``(x**2).sum()``, ``np.dot(x, x)``."""
    if not isinstance(node, ast.Call):
        return False
    name = _call_name(node)
    if name in ("dot", "vdot", "inner") and len(node.args) == 2:
        return _same(node.args[0], node.args[1]) and not _centred(node.args[0])
    if name not in _FIRST_SUM_CALLS:
        return False
    if isinstance(node.func, ast.Attribute) and _is_power(node.func.value):
        return True
    if not node.args:
        return False
    arg = node.args[0]
    return _is_power(arg.elt if isinstance(arg, ast.GeneratorExp) else arg)


def _is_first_sum_call(node: ast.AST) -> bool:
    """A ``sum``/``mean``/``average`` call that is not a power sum and not over a centred argument."""
    if not isinstance(node, ast.Call) or _call_name(node) not in _FIRST_SUM_CALLS or _is_power_sum_call(node):
        return False
    arg = node.args[0] if node.args else (node.func.value if isinstance(node.func, ast.Attribute) else None)
    if arg is None:
        return False
    if isinstance(arg, ast.GeneratorExp):
        return not _is_power(arg.elt) and not _centred(arg.elt)
    return not _centred(arg)


def _contains(node: ast.AST, pred) -> bool:
    """Does *pred* hold for a call in *node*?"""
    return any(pred(call) for call in nodes_of(node, ast.Call))


def _reads_one_of(node: ast.AST, names: set[str]) -> bool:
    return bool(names) and any(dotted_key(n) in names for n in nodes_of(node, ast.Name, ast.Attribute))


def _record_accumulator(node: ast.AugAssign, power: set[str], first: set[str]) -> None:
    """File the target of ``acc += value`` as a power-sum or a first-power accumulator."""
    if _is_power(node.value) or _is_power_sum_call(node.value):
        power.add(dotted_key(node.target))
    elif isinstance(node.value, (ast.Name, ast.Subscript, ast.Attribute)):
        first.add(dotted_key(node.target))


def _named_assignments(node: ast.AST) -> list[tuple[str, ast.AST]]:
    """``(name, value)`` pairs of a plain or annotated assignment, skipping subscript targets and unnamed ones."""
    if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
        return []
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return [(dotted_key(t), node.value) for t in targets if dotted_key(t) and not isinstance(t, ast.Subscript)]


def _propagate_names(assigns: list[tuple[str, ast.AST]], power: set[str], first: set[str]) -> None:
    """Three rounds of: a name assigned from a power sum (or power-sum name) is one too, likewise for mean-like names."""
    for _ in range(3):
        known = len(power) + len(first)
        for name, value in assigns:
            if name in power or name in first:
                continue
            if _contains(value, _is_power_sum_call) or _reads_one_of(value, power):
                power.add(name)
            elif _contains(value, _is_first_sum_call) or _reads_one_of(value, first):
                first.add(name)
        if len(power) + len(first) == known:
            return


def _classify(own: list[ast.AST]) -> tuple[set[str], set[str]]:
    """``(power-sum names, mean-like names)`` of one scope: accumulators and derived names."""
    power: set[str] = set()
    first: set[str] = set()
    assigns: list[tuple[str, ast.AST]] = []
    for node in own:
        if isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add) and dotted_key(node.target):
            _record_accumulator(node, power, first)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            assigns.extend(_named_assignments(node))
    _propagate_names(assigns, power, first)
    return power, first


def _terms(node: ast.AST, sign: int = 1) -> list[tuple[ast.AST, int]]:
    """A ``+``/``-`` chain flattened to signed terms."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _terms(node.left, sign) + _terms(node.right, sign)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
        return _terms(node.left, sign) + _terms(node.right, -sign)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return _terms(node.operand, -sign)
    return [(node, sign)]


def _squared_mean(term: ast.AST, first: set[str]) -> bool:
    """Does the term hold a mean-like quantity to the second or third power (``m**2``, ``m*m``, ``n*m*m``, ``s*s/n``)?"""

    def meanlike(node: ast.AST) -> bool:
        return not _centred(node) and (_reads_one_of(node, first) or _contains(node, _is_first_sum_call))

    for node in nodes_of(term, ast.BinOp):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            if isinstance(node.right, ast.Constant) and node.right.value in (2, 3) and meanlike(node.left):
                return True
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mult, ast.Div)):
            factors = [f for f in _factors(node) if not isinstance(f, ast.Constant)]
            for i, f in enumerate(factors):
                if meanlike(f) and any(_same(f, g) for g in factors[i + 1 :]):
                    return True
    return False


def _power_term(term: ast.AST, power: set[str]) -> bool:
    """A term built on ONE power sum; a product of two distinct ones (``M00*M11 - M01*M01``) is a 2x2 determinant."""
    names = {dotted_key(n) for n in nodes_of(term, ast.Name, ast.Attribute) if isinstance(n, (ast.Name, ast.Attribute)) and dotted_key(n) in power}
    if len(names) > 1:
        return False
    return bool(names) or _contains(term, _is_power_sum_call)


def _is_additive(node: ast.AST) -> bool:
    return isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub))


def _scope_may_cancel(own: list[ast.AST]) -> bool:
    """Does the scope hold both a ``+``/``-`` and a power or power-sum call, the two ingredients of a cancelling moment?"""
    if not any(_is_additive(n) for n in own):
        return False
    return any(_is_power(n) or _is_power_sum_call(n) for n in own if isinstance(n, (ast.BinOp, ast.Call)))


def _powers(tree: ast.Module) -> list[ast.AST]:
    """The powers and power sums of the whole file, none when it holds no ``+``/``-``: without either no scope of it can cancel."""
    operations = nodes_of(tree, ast.BinOp)
    if not any(_is_additive(n) for n in operations):
        return []
    return [*(n for n in operations if _is_power(n)), *(n for n in nodes_of(tree, ast.Call) if _is_power_sum_call(n))]


def _statement_anchor(node: ast.AST, tree: ast.Module) -> ast.AST:
    """The enclosing statement of *node*."""
    anchor: Optional[ast.AST] = node
    while anchor is not None and not isinstance(anchor, ast.stmt):
        anchor = parent_of(tree, anchor)
    return anchor or node


def _cancelling_term(signed: list[tuple[ast.AST, int]], power: set[str], first: set[str]) -> bool:
    """Is some term a power sum while a term of the opposite sign holds a squared or cubed mean?"""
    return any(_power_term(term, power) and any(s != sign and _squared_mean(t, first) for t, s in signed) for term, sign in signed)


def _moment_finding(node: ast.BinOp, anchor: ast.AST, rel: str, lines: list[str]) -> Optional[Finding]:
    """The finding for a cancelling chain, or None when its statement carries the suppression comment."""
    if has_marker(lines, SUPPRESSION, *own_lines(anchor)):
        return None
    shown = unparse_stable(node)
    shown = shown if len(shown) <= 100 else shown[:97] + "..."
    return Finding(rel, node.lineno, RULE, f"moment from raw power sums cancels catastrophically on large-offset data: {shown}")


def _scope_findings(tree: ast.Module, own: list[ast.AST], rel: str, lines: list[str]) -> list[Finding]:
    """The findings of one scope of *tree* whose own nodes are *own*."""
    out: list[Finding] = []
    power, first = _classify(own)
    seen: set[int] = set()
    for node in own:
        if not isinstance(node, ast.BinOp) or not _is_additive(node):
            continue
        signed = _terms(node)
        if len(signed) < 2 or not _cancelling_term(signed, power, first):
            continue
        anchor = _statement_anchor(node, tree)
        if id(anchor) in seen:
            continue
        seen.add(id(anchor))
        finding = _moment_finding(node, anchor, rel, lines)
        if finding is not None:
            out.append(finding)
    return out


def _findings_in(parsed: ParsedFile) -> list[Finding]:
    """The findings in one parsed file. ``lines`` are its source lines, for the suppression comment."""
    tree, rel, lines = parsed.tree, parsed.rel, parsed.lines
    lines = lines or []
    out: list[Finding] = []
    powers = _powers(tree)
    if not powers:
        return out
    for scope in (tree, *functions_around(tree, powers)):
        own = function_nodes(scope)
        if _scope_may_cancel(own):
            out.extend(_scope_findings(tree, own, rel, lines))
    return out


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = (),
) -> FileCheck:
    return under_check(root, _findings_in, order=by_line, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, exclude=exclude)


@checked_per_file(_find_check)
def find_cancellation_prone_moments(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = (),
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line.

    *exclude* holds path fragments (matched against the POSIX relative path) of files to skip. Raises ``EmptyScanError``
    when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless
    *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, exclude=exclude))


def _assert_check(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = (),
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "centre first (np.sum((x - x.mean())**2)) or use Welford's update; or `# moment-ok: <reason>` when the data is provably small-offset"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="cancellation_prone_moments", refresh_command="PY_CI_SHARED_REFRESH=cancellation_prone_moments")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} cancellation-prone-moments finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, exclude=exclude).then(report)


@checked_per_file(_assert_check)
def assert_cancellation_prone_moments(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = (),
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(
        _assert_check(root, baseline_path=baseline_path, refresh=refresh, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, exclude=exclude)
    )
