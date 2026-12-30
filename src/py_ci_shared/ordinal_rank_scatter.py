"""Ranks built by scattering ``arange`` through an argsort: ``ranks[order] = np.arange(n)``.

The idiom gives tied values DIFFERENT ranks (decided by input order or sort stability) and ranks NaN as the
largest values. Rank statistics built on it (Spearman, copula/MI transforms, gains and lift tables, bootstrap
resamplers) become row-order dependent on tie-heavy columns, and NaN rows leak into the top ranks. The array passes
every unit test with continuous random data. mlframe hand-fixed the family in 8325a3937, 345f7f9bb, 9edd1a913,
68154252f, acac56157, bc50f7383 and 1de3baf29.

What is reported: an assignment ``<rank-like>[<order>] = <expression containing arange/range>`` where the target
name contains ``rank`` (or is ``r``/``rk``), and ``<order>`` is a name assigned from ``argsort``/``lexsort``/
``argpartition`` in the same function or a direct call of one of them. A function whose code also uses tie vocabulary
(``rankdata``, ``searchsorted``, ``bincount``, ``unique``, ``cumsum``, ``average``, ``tie``) is taken to handle
ties already and is not reported; the word in a comment or a docstring does not count. An ordinal tiebreak chosen on purpose is marked
``# ordinal-rank-ok: <reason>`` on the assignment line.

Usage in a consumer's meta test::

    from py_ci_shared.ordinal_rank_scatter import assert_ordinal_rank_scatter

    def test_ordinal_rank_scatter():
        assert_ordinal_rank_scatter("src", baseline_path=BASELINE_PATH)

``BASELINE_PATH`` is the consumer's own baseline file, kept in the consumer's repository.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Baseline, Finding, ImportAliases, nodes_of
from ._core import walk as shared_walk
from ._core.source import code_text, spelled_out
from ._core.markers import has_marker, own_lines
from ._core.shared_helpers import assigned, name_bindings
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = ["RULE", "SUPPRESSION", "assert_ordinal_rank_scatter", "find_ordinal_rank_scatter"]

RULE = "ordinal-rank-scatter"
SUPPRESSION = "# ordinal-rank-ok:"

_ORDER_CALLS = frozenset({"argsort", "lexsort", "argpartition"})
_RANGE_CALLS = frozenset({"arange", "range"})
_TIE_WORDS = re.compile(r"rankdata|searchsorted|bincount|unique|cumsum|average|\btie|ties\b|tied", re.IGNORECASE)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _rank_like(name: str) -> bool:
    return "rank" in name.lower() or name in {"r", "rk"}


def _is_order_call(node: ast.AST, aliases: ImportAliases) -> bool:
    return isinstance(node, ast.Call) and aliases.is_called(node, _ORDER_CALLS)


def _has_range(node: ast.AST, aliases: ImportAliases) -> bool:
    return any(isinstance(n, ast.Call) and aliases.is_called(n, _RANGE_CALLS) for n in shared_walk(node))


def _scattered(func: ast.AST, aliases: ImportAliases) -> Iterator[tuple[ast.stmt, str]]:
    """``(statement, buffer name)`` of every ``<rank-like>[<order>] = <expression with arange>`` in *func*."""
    orders = {name for name, value in name_bindings(func) if _is_order_call(value, aliases)}
    for node in nodes_of(func, ast.Assign, ast.AnnAssign):
        for target, value in assigned(node):
            if not isinstance(target, ast.Subscript):
                continue
            buffer, index = target.value, target.slice
            via_order = (isinstance(index, ast.Name) and index.id in orders) or _is_order_call(index, aliases)
            if via_order and isinstance(buffer, ast.Name) and _rank_like(buffer.id) and _has_range(value, aliases):
                yield node, buffer.id


def _findings_in(tree: ast.Module, rel: str, source: str, lines: list[str]) -> list[Finding]:
    out: list[Finding] = []
    seen: set[int] = set()
    aliases = ImportAliases.from_tree(tree)
    for func in (n for n in nodes_of(tree, *_FUNCTIONS) if isinstance(n, _FUNCTIONS)):
        scattered = list(_scattered(func, aliases))
        if not scattered or _TIE_WORDS.search(code_text(source, func)):
            continue
        for node, buffer in scattered:
            if node.lineno in seen:
                continue
            seen.add(node.lineno)
            if has_marker(lines, SUPPRESSION, *own_lines(node)):
                continue
            out.append(
                Finding(
                    rel,
                    node.lineno,
                    RULE,
                    f"'{buffer}' is filled by scattering arange through an argsort in '{func.name}': tied values get different ranks "
                    "and NaN ranks highest; use scipy.stats.rankdata (average) or mark `# ordinal-rank-ok: <reason>`",
                )
            )
    return out


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    out: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        text = spelled_out(parsed.source)
        if not any(word in text for word in _ORDER_CALLS):
            return  # a finding scatters through an order call (`_is_order_call`): a file that never spells one has none
        out.extend(_findings_in(parsed.tree, parsed.rel, parsed.source, parsed.lines))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(out, key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_ordinal_rank_scatter(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


def _assert_check(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "use scipy.stats.rankdata(x, method='average') (and mask NaN first), or `# ordinal-rank-ok: <reason>` for a deliberate ordinal tiebreak"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="ordinal_rank_scatter", refresh_command="PY_CI_SHARED_REFRESH=ordinal_rank_scatter")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} ordinal-rank-scatter finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_ordinal_rank_scatter(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(_assert_check(root, baseline_path=baseline_path, refresh=refresh, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
