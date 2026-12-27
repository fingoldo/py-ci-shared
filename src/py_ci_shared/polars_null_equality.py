"""Advisory: polars comparisons whose null handling silently changes the answer.

In polars, ``==`` propagates nulls and ``min()``/``max()`` skip them. So a constant-column check written as
``s.min() == s.max()`` returns null, not True, for an all-null column (it is not detected as constant) and True for
``[1, null]`` (a column with a missing value reads as constant), and ``pl.col("a") == pl.col("b")`` drops every row where
either side is null instead of matching null to null. ``eq_missing``/``ne_missing`` treat null as a value.

Three rules, in files that import polars:

* ``polars-minmax-constant``: ``X.min() == X.max()`` (or ``!=``, either order) on the same receiver, when ``X`` is
  visibly polars: a chain starting at any polars callable (``pl.col``, ``pl.Series``, ``cs.numeric()``...), a
  ``.get_column(...)``/``.to_series()`` chain, or a name assigned once from one in the same function (numpy arrays
  and pandas columns skip NaN the same way, but are not polars and are left alone: a file importing polars also
  handles plenty of numpy);
* ``polars-compare-none``: ``pl.col(...) == None`` / ``!= None`` / ``== pl.lit(None)`` / ``.eq(None)`` and
  ``pl.col(...).is_in([None])``: always null (or never matching), never True; the intent is ``is_null()``/``is_not_null()``. A name stands for ``None``
  only when nothing else can give it a value: a parameter that is set to ``None`` in one branch does not;
* ``polars-null-propagating-eq``: ``==``/``!=``/``.eq()``/``.ne()`` between two ``pl.col(...)`` expressions, or between two
  ``frame["a"]`` / ``frame["b"]`` columns of a visibly polars frame, where a null on either side drops the row.

The first two are almost always bugs; the third is sometimes intended, which is why the gate is advisory by default:
``assert_polars_null_equality`` warns (``PolarsNullEqualityWarning``) instead of failing, unless ``advisory=False``. A
broken walk (no files, unparsable files) always fails. A line carrying ``# null-eq-ok`` is an opt-out.

Usage::

    from py_ci_shared.polars_null_equality import assert_polars_null_equality

    def test_polars_null_equality_advisory():
        assert_polars_null_equality(REPO / "src")
"""

from __future__ import annotations

import ast
from ._core.unparse import unparse_stable
import warnings
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ImportAliases, ParsedFile, ScanResult, child_nodes, nodes_of
from ._core.node_index import walk as _fast_walk
from ._core.markers import has_marker, own_lines
from ._core.shared_helpers import name_bindings, text_of, value_behind
from ._gate_report import enclosing_functions, report, skip_set
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._gate_report import tree_check

__all__ = [
    "RULE_MINMAX",
    "RULE_NONE",
    "RULE_COLUMNS",
    "REFRESH_FLAG",
    "PolarsNullEqualityWarning",
    "find_polars_null_equality",
    "assert_polars_null_equality",
]

RULE_MINMAX = "polars-minmax-constant"
RULE_NONE = "polars-compare-none"
RULE_COLUMNS = "polars-null-propagating-eq"
REFRESH_FLAG = "--refresh-polars-null-equality-baseline"
MARKER = "null-eq-ok"
_POLARS_ACCESSORS = frozenset({"get_column", "to_series", "drop_nulls", "fill_null"})
#: Methods and attributes that give no polars object: what follows compares numpy, pandas or Python values, or data types.
_LEAVES_POLARS = frozenset(
    {"to_numpy", "to_list", "to_pandas", "to_arrow", "to_torch", "to_jax", "to_dict", "to_dicts", "to_init_repr", "item", "row", "rows", "iter_rows"}
    | {"rows_by_key", "schema", "collect_schema", "dtypes", "flags"}
)
#: How many calls, attributes and names of one expression are followed: a name may stand for a value that is made from the name itself.
_MOST_LINKS = 100


class PolarsNullEqualityWarning(UserWarning):
    """A polars comparison whose null handling may change the answer."""


def _imports_polars(aliases: ImportAliases) -> bool:
    return any(target == "polars" or target.startswith("polars.") for target in aliases.mapping.values())


class _Scope:
    """What the expressions of one function are, as far as the file shows it."""

    def __init__(self, tree: ast.Module, aliases: ImportAliases, local: dict[str, ast.expr]) -> None:
        self.tree = tree
        self.aliases = aliases
        self.local = local

    def _held(self, node: ast.expr) -> ast.expr:
        """What a name holds: its one assignment in the function (a parameter that is rebound counts), else what it stands for outside. Anything else is
        itself. Good enough to tell a polars object; for the value itself see :meth:`_is_none`."""
        return value_behind(self.local.get(node.id, node), self.tree) if isinstance(node, ast.Name) else node

    def _calls(self, node: ast.expr, *functions: str) -> bool:
        return isinstance(node, ast.Call) and self.aliases.qualified_name(node) in functions

    def _receiver(self, node: ast.expr, *methods: str) -> Optional[ast.expr]:
        """The receiver of ``receiver.name()`` (no arguments) for one of *methods*, else ``None``."""
        node = self._held(node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in methods and not node.args:
            return self._held(node.func.value)
        return None

    def is_col(self, node: ast.expr) -> bool:
        """``pl.col(...)`` (however polars is imported), possibly followed by method calls (``pl.col("a").cast(...)``), in place or behind names."""
        for _ in range(_MOST_LINKS):
            node = self._held(node)
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)) or (self.aliases.qualified_name(node) or "").startswith("polars."):
                break
            node = node.func.value
        return self._calls(node, "polars.col", "polars.functions.col")

    def is_value(self, node: ast.expr) -> bool:
        """Is *node* visibly a polars expression or Series (see the module docstring)?"""
        for _ in range(_MOST_LINKS):
            node = self._held(node)
            if isinstance(node, ast.Call):
                qualified = self.aliases.qualified_name(node) or ""
                method = node.func.attr if isinstance(node.func, ast.Attribute) else ""
                if method in _LEAVES_POLARS or qualified.endswith("_schema"):  # pl.read_parquet_schema(path) is a dict of data types
                    return False
                if qualified.startswith("polars.") or method in _POLARS_ACCESSORS:
                    return True
                node = node.func
            elif isinstance(node, (ast.Attribute, ast.Subscript)):
                if isinstance(node, ast.Attribute) and node.attr in _LEAVES_POLARS:
                    return False
                node = node.value
            else:
                return False
        return False

    def _is_none(self, node: ast.expr) -> bool:
        """``None`` or ``pl.lit(None)``, in place or behind a name that is bound nowhere else, not even as a parameter or by a loop."""
        node = value_behind(node, self.tree)
        if isinstance(node, ast.Call) and self._calls(node, "polars.lit", "polars.functions.lit") and len(node.args) == 1:
            node = value_behind(node.args[0], self.tree)
        return isinstance(node, ast.Constant) and node.value is None

    def _holds_none(self, node: ast.expr) -> bool:
        """A list, tuple or set with a ``None`` in it, in place or behind a name that nothing changes (``values.remove(None)``)."""
        if isinstance(node, ast.Name) and any(isinstance(use.value, ast.Name) and use.value.id == node.id for use in self._possible_changes()):
            return False
        items = value_behind(node, self.tree)
        return isinstance(items, (ast.List, ast.Tuple, ast.Set)) and any(isinstance(item, ast.Constant) and item.value is None for item in items.elts)

    def _possible_changes(self) -> list[Union[ast.Attribute, ast.Subscript]]:
        """The methods that are taken from an object and the items that are set: whatever can change a list."""
        return [use for use in nodes_of(self.tree, ast.Attribute, ast.Subscript) if isinstance(use, ast.Attribute) or not isinstance(use.ctx, ast.Load)]

    def _is_column_item(self, node: ast.expr) -> bool:
        """``frame["name"]`` where ``frame`` is visibly a polars DataFrame."""
        node = self._held(node)
        return isinstance(node, ast.Subscript) and text_of(node.slice, self.tree) is not None and self.is_value(node.value)

    def _same_minmax(self, left: ast.expr, right: ast.expr) -> bool:
        """``X.min()`` against ``X.max()`` of the same polars *X*, in either order."""
        for one, other in (("min", "max"), ("max", "min")):
            receivers = self._receiver(left, one), self._receiver(right, other)
            if receivers[0] is not None and receivers[1] is not None and ast.dump(receivers[0]) == ast.dump(receivers[1]):
                return self.is_value(receivers[0])
        return False

    def compared(self, node: ast.Compare) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        left = node.left
        for op, right in zip(node.ops, node.comparators):
            if isinstance(op, (ast.Eq, ast.NotEq)):
                if self._same_minmax(left, right):
                    out.append(
                        (
                            RULE_MINMAX,
                            f"`{unparse_stable(node)}` skips nulls: an all-null column is not constant, [1, null] is; count nulls or compare with eq_missing",
                        )
                    )
                elif (self.is_col(left) and self._is_none(right)) or (self._is_none(left) and self.is_col(right)):
                    out.append((RULE_NONE, f"`{unparse_stable(node)}` is always null; use is_null()/is_not_null()"))
                elif (self.is_col(left) and self.is_col(right)) or (self._is_column_item(left) and self._is_column_item(right)):
                    out.append(
                        (RULE_COLUMNS, f"`{unparse_stable(node)}` drops rows where either side is null; use eq_missing/ne_missing if null should match null")
                    )
            left = right
        return out

    def called(self, node: ast.Call) -> list[tuple[str, str]]:
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr not in ("eq", "ne", "is_in") or len(node.args) != 1 or not self.is_col(func.value):
            return []
        arg = node.args[0]
        if func.attr == "is_in":
            return [(RULE_NONE, f"`{unparse_stable(node)}` never matches a null; test is_null() separately")] if self._holds_none(arg) else []
        if self._is_none(arg):
            return [(RULE_NONE, f"`{unparse_stable(node)}` is always null; use is_null()/is_not_null()")]
        if self.is_col(arg):
            return [(RULE_COLUMNS, f"`{unparse_stable(node)}` drops rows where either side is null; use {func.attr}_missing if null should match null")]
        return []


def _single_assignments(tree: ast.Module) -> dict[int, dict[str, ast.expr]]:
    """``{id(function): {name: value}}`` for names assigned exactly once in a function (a rebound name is ambiguous, and so is one that a loop or a ``with``
    binds as well)."""
    out: dict[int, dict[str, ast.expr]] = {}
    for func in _fast_walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        seen: dict[str, list[ast.expr]] = {}
        for name, value in name_bindings(func):
            seen.setdefault(name, []).append(value)
        stored = Counter(name.id for name in nodes_of(func, ast.Name) if isinstance(name.ctx, ast.Store))
        out[id(func)] = {k: v[0] for k, v in seen.items() if len(v) == stored[k] == 1}
    return out


def _scope_ids(tree: ast.Module) -> dict[int, int]:
    """``{id(node): id(innermost enclosing function)}`` (0 at module scope)."""
    out: dict[int, int] = {}

    def visit(node: ast.AST, scope: int) -> None:
        for child in child_nodes(node):
            out[id(child)] = scope
            visit(child, id(child) if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else scope)

    visit(tree, 0)
    return out


def _file_findings(parsed: ParsedFile) -> list[Finding]:
    aliases = ImportAliases.from_tree(parsed.tree)
    if not _imports_polars(aliases):
        return []
    lines = parsed.lines
    functions = enclosing_functions(parsed.tree)
    out: list[Finding] = []
    local_by_scope = _single_assignments(parsed.tree)
    scope_of = _scope_ids(parsed.tree)
    for node in _fast_walk(parsed.tree):
        if isinstance(node, ast.Compare):
            hits = _Scope(parsed.tree, aliases, local_by_scope.get(scope_of.get(id(node), 0), {})).compared(node)
        elif isinstance(node, ast.Call):
            hits = _Scope(parsed.tree, aliases, local_by_scope.get(scope_of.get(id(node), 0), {})).called(node)
        else:
            continue
        if hits and has_marker(lines, MARKER, *own_lines(node), bare=True):
            continue
        where = functions.get(id(node), "<module>")
        out += [Finding(parsed.rel, node.lineno, rule, f"{where}: {message}") for rule, message in hits]
    return out


def _collect_check(root: Union[str, Path], *, skip_dir_names: Iterable[str], include_tests: bool, use_git: Optional[bool]) -> FileCheck:
    findings: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        findings.extend(_file_findings(parsed))

    def finish(scan: ScanResult) -> "tuple[list[Finding], ScanResult]":
        return sorted(findings, key=lambda f: (f.path, f.line, f.rule)), scan

    return tree_check(root, visit, finish, skip=skip_set(skip_dir_names, include_tests=include_tests), use_git=use_git)


def _find_check(root: Union[str, Path], *, skip_dir_names: Iterable[str] = (), include_tests: bool = False, use_git: Optional[bool] = None) -> FileCheck:
    def verdict(result: "tuple[list[Finding], ScanResult]") -> "list[Finding]":
        findings, scan = result
        return findings + scan.unparsed_findings()

    return _collect_check(root, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git).then(verdict)


def find_polars_null_equality(
    root: Union[str, Path], *, skip_dir_names: Iterable[str] = (), include_tests: bool = False, use_git: Optional[bool] = None
) -> list[Finding]:
    """Every null-sensitive polars comparison under *root*, plus one ``unparsed-file`` finding per unparsable file."""
    return run_check(_find_check(root, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git))


def _assert_check(
    root: Union[str, Path],
    *,
    advisory: bool = True,
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    min_files: int = 1,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
    allow_unparsed: bool = False,
) -> FileCheck:
    def verdict(result: Any) -> "None":
        findings, scan = result
        if advisory:
            for f in findings:
                warnings.warn(f.render(), PolarsNullEqualityWarning, stacklevel=2)
            findings = []
        report(
            findings,
            gate="polars-null-equality",
            flag=REFRESH_FLAG,
            guidance="null handling differs between ==/min/max and eq_missing; decide which one the check means; accept one with `# null-eq-ok: <reason>`",
            parsed_count=scan.parsed_count,
            problems=scan.unparsed,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            root=root,
            baseline_path=None if advisory else baseline_path,
            refresh=refresh,
            request=request,
        )

    return _collect_check(root, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git).then(verdict)


@checked_per_file(_assert_check)
def assert_polars_null_equality(
    root: Union[str, Path],
    *,
    advisory: bool = True,
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    min_files: int = 1,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
    allow_unparsed: bool = False,
) -> None:
    """Warn on each finding (``advisory=True``, the default) or fail on it (new against *baseline_path* when given).
    Fewer than *min_files* parsed files, or any unparsable file, fails either way."""
    run_check(
        _assert_check(
            root,
            advisory=advisory,
            skip_dir_names=skip_dir_names,
            include_tests=include_tests,
            min_files=min_files,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
            use_git=use_git,
            allow_unparsed=allow_unparsed,
        )
    )
