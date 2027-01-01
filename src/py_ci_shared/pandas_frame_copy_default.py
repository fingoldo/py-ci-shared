"""``pd.DataFrame(data, ...)`` over an existing array or dict of arrays, without ``copy=``: pandas copies the data.

pandas 3 copies an ndarray (and consolidates a dict of arrays into blocks, about twice) unless ``copy=False`` is passed. On a frame of a few GB the copy
doubles the peak memory of the step that builds it: an MRMR fit at 1M x 1000 died of it at three different call sites, one after another. The gate lists every
``pandas.DataFrame(...)`` call that is given data (a first positional argument or ``data=``) without a ``copy=`` keyword, also when the array is built in the
call itself: nothing else holds it, so ``copy=False`` halves the peak there without a risk.

Data that ``copy=False`` makes no cheaper is not reported:

* Python values, which pandas always converts: a list, tuple or set display or comprehension, a sum or a repetition of lists, ``list(...)``, ``tuple(...)``,
  ``sorted(...)``, a constant, and a Series that is built from one of these in the call itself (under a name it is an array, which pandas copies);
* a dict or a dict comprehension whose values are all of that kind;
* an existing DataFrame or Series, which pandas shares anyway.

A name counts as what it is bound to when every binding in its scope is of that kind; a dict must also only be read afterwards, since ``d[key] = array`` fills
it.

ADVISORY by default: most frames are small and the copy is harmless, and ``copy=False`` shares memory with the source, which is wrong when the caller will write
to the source afterwards. ``assert_pandas_frame_copy_default`` WARNS (``PandasFrameCopyWarning``) per finding; ``advisory=False`` fails, or with *baseline_path*
ratchets, so a large code base can freeze its count and let it only fall. A reviewed exception is ``# copy-ok: <reason>`` on the line of the call.

Usage in a consumer's meta test::

    from py_ci_shared.pandas_frame_copy_default import assert_pandas_frame_copy_default

    def test_pandas_frame_copy_default():
        assert_pandas_frame_copy_default("src", advisory=False, baseline_path="pandas_frame_copy_baseline.json")
"""

from __future__ import annotations

import ast
import warnings
from collections import Counter
from collections.abc import Collection, Iterable, Iterator
from pathlib import Path
from typing import Callable, Optional, Union

from ._core import Baseline, Finding, ImportAliases, nodes_of
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check
from ._core.scan import ParsedFile
from ._core.markers import has_marker, own_lines
from ._core.node_index import binop_operands, parent_of
from ._core.scopes import Scope, function_param_names, iter_scopes
from ._core.shared_helpers import ASSIGNMENTS, assigned_names

__all__ = ["DEFAULT_RECORD_NAMES", "RULE", "SUPPRESSION", "PandasFrameCopyWarning", "assert_pandas_frame_copy_default", "find_pandas_frame_copy_default"]

RULE = "pandas-frame-copy-default"
SUPPRESSION = "# copy-ok:"
_DISPLAYS = (ast.List, ast.Tuple, ast.Set, ast.ListComp, ast.SetComp, ast.GeneratorExp)


class PandasFrameCopyWarning(UserWarning):
    """One ``pandas.DataFrame`` call over existing data without ``copy=``, reported in advisory mode."""


DEFAULT_RECORD_NAMES = ("rows", "records")
_LIST_BUILDERS = frozenset({"list", "tuple", "sorted", "reversed"})
_MOST_NAMES = 50
_ASSIGNING = frozenset(ASSIGNMENTS)
_BINDING = frozenset((ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.alias, ast.ExceptHandler))
_READING_METHODS = frozenset({"keys", "values", "items", "get", "copy"})


class _Names:
    """What the plain names of one file are bound to, scope by scope."""

    def __init__(self, tree: ast.Module) -> None:
        self._tree = tree
        self._scope_of = {id(node): scope for scope in iter_scopes(tree) for node in scope.nodes}
        self._tables: dict[int, dict[str, list[Optional[ast.expr]]]] = {}

    def _table(self, scope: Scope) -> dict[str, list[Optional[ast.expr]]]:
        """``{name: the values assigned to it in *scope*}``, with ``None`` for a binding that is no plain assignment (a parameter, a loop, an import)."""
        table = self._tables.get(id(scope))
        if table is None:
            table = self._tables[id(scope)] = {}
            pairs = [pair for node in scope.nodes if node.__class__ in _ASSIGNING for pair in assigned_names(node)]
            sums = [node.target for node in scope.nodes if node.__class__ is ast.AugAssign and isinstance(node.op, ast.Add)]  # type: ignore[attr-defined]
            grown = [target.id for target in sums if isinstance(target, ast.Name)]
            others = Counter([node.id for node in scope.nodes if node.__class__ is ast.Name and node.ctx.__class__ is not ast.Load])  # type: ignore[attr-defined]
            others.subtract([name for name, _ in pairs] + grown)  # ``rows += more`` leaves a list a list
            others.update(list(_bound_otherwise(scope)))
            for name, value in pairs:
                table.setdefault(name, []).append(value)
            for name in others:
                if others[name] > 0:
                    table.setdefault(name, []).append(None)
        return table

    def _home(self, name: ast.Name) -> Optional[Scope]:
        """The scope whose binding of *name* the code reads there: its own, else the nearest enclosing function or the module."""
        own = scope = self._scope_of.get(id(name))
        while scope is not None and (name.id not in self._table(scope) or (scope is not own and isinstance(scope.node, ast.ClassDef))):
            scope = scope.parent
        return scope

    def values(self, name: ast.Name) -> list[Optional[ast.expr]]:
        """Everything *name* is bound to; empty when that is not known."""
        home = self._home(name)
        return self._table(home)[name.id] if home is not None else []

    def uses(self, name: ast.Name) -> list[ast.Name]:
        """Every place that reads the same variable as *name*."""
        home = self._home(name)
        return [n for n in nodes_of(self._tree, ast.Name) if n.id == name.id and isinstance(n.ctx, ast.Load) and self._home(n) is home]


def _bound_otherwise(scope: Scope) -> Iterator[str]:
    """The names *scope* binds by something else than an assignment to a name: its parameters, nested definitions, imports and ``except ... as``."""
    if isinstance(scope.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        yield from function_param_names(scope.node)
        if scope.node.args.kwarg is not None:
            yield scope.node.args.kwarg.arg
    for node in scope.nodes:
        if node.__class__ not in _BINDING:
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name
        elif isinstance(node, ast.alias):
            yield (node.asname or node.name).split(".")[0]
        elif isinstance(node, ast.ExceptHandler) and node.name:
            yield node.name


class _Data:
    """Which data ``copy=False`` makes no cheaper: Python values, which pandas always converts, and an existing Series or DataFrame, which it shares."""

    def __init__(self, tree: ast.Module, aliases: ImportAliases) -> None:
        self._tree = tree
        self._aliases = aliases
        self._cached: Optional[_Names] = None

    @property
    def _names(self) -> _Names:
        if self._cached is None:
            self._cached = _Names(self._tree)
        return self._cached

    def costs_the_same(self, data: ast.expr) -> bool:
        """Whether a frame over *data* needs the same memory with and without ``copy=False``."""
        return self._no_array_yet(data) or self._dict_of_lists(data) or self._frame(data)

    def _always(self, name: ast.Name, test: "Callable[[ast.expr, frozenset[str]], bool]", seen: "frozenset[str]") -> bool:
        """Whether *test* holds for every value *name* is bound to; a name that a value of its own mentions (``x = x + [1]``) is taken to pass there.
        Behind more than :data:`_MOST_NAMES` names nothing is known."""
        if name.id in seen:
            return True
        if len(seen) >= _MOST_NAMES:
            return False
        values = self._names.values(name)
        return bool(values) and all(value is not None and test(value, seen | {name.id}) for value in values)

    def _is_list(self, node: ast.expr, seen: "frozenset[str]" = frozenset()) -> bool:
        """A Python sequence for certain: a display, a comprehension, a sum or a repetition of such, ``list(...)``, a name that holds nothing else."""
        if isinstance(node, ast.BinOp):
            parts = binop_operands(node, (type(node.op),))
            return {ast.Add: all, ast.Mult: any}.get(type(node.op), _never)(self._is_list(part, seen) for part in parts)
        if isinstance(node, ast.Name):
            return self._always(node, self._is_list, seen)
        return isinstance(node, _DISPLAYS) or (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _LIST_BUILDERS)

    def _no_array(self, node: ast.expr, seen: "frozenset[str]" = frozenset()) -> bool:
        """A Python sequence, a constant, a choice of these, or a name that holds nothing else."""
        if isinstance(node, ast.IfExp):
            return all(self._no_array(choice, seen) for choice in _choices(node))
        if isinstance(node, (ast.Constant, ast.JoinedStr)) or self._is_list(node):
            return True
        return isinstance(node, ast.Name) and self._always(node, self._no_array, seen)

    def _no_array_yet(self, node: ast.expr) -> bool:
        """Also a Series of Python values that is built in the frame's own argument. One that has a name is an array already, and pandas copies it."""
        is_series = isinstance(node, ast.Call) and self._aliases.qualified_name(node.func) == "pandas.Series"
        data = _data_argument(node) if is_series and isinstance(node, ast.Call) else node
        return data is not None and self._no_array(data)

    def _dict_of_lists(self, node: ast.expr, seen: "frozenset[str]" = frozenset()) -> bool:
        """A dict whose values all hold no array: a display, a comprehension, ``dict(name=...)``, or a name that holds nothing else and is only read."""
        holds_none = self._no_array if seen else self._no_array_yet
        if isinstance(node, ast.Dict):
            return None not in node.keys and all(map(holds_none, node.values))
        if isinstance(node, ast.DictComp):
            return holds_none(node.value)
        if isinstance(node, ast.Call):
            named = not node.args and all(kw.arg is not None and holds_none(kw.value) for kw in node.keywords)
            return named and isinstance(node.func, ast.Name) and node.func.id == "dict"
        return isinstance(node, ast.Name) and self._always(node, self._dict_of_lists, seen) and all(map(self._only_reads, self._names.uses(node)))

    def _only_reads(self, use: ast.Name) -> bool:
        """Whether the dict named *use* is only looked at there. Handed to an unknown function it may be filled with arrays."""
        parent = parent_of(self._tree, use)
        if isinstance(parent, ast.keyword):
            parent = parent_of(self._tree, parent)
        if isinstance(parent, ast.Subscript):
            return isinstance(parent.ctx, ast.Load)
        if isinstance(parent, ast.Attribute):
            return parent.attr in _READING_METHODS
        if isinstance(parent, ast.Call):
            return self._aliases.qualified_name(parent.func) in ("pandas.DataFrame", "len")
        return isinstance(parent, (ast.Compare, ast.For, ast.comprehension, ast.Return))

    def _frame(self, node: ast.expr, seen: "frozenset[str]" = frozenset()) -> bool:
        """An existing pandas object: ``pd.Series(...)``, ``pd.DataFrame(...)``, or a name that holds nothing else."""
        if isinstance(node, ast.Name):
            return self._always(node, self._frame, seen)
        return isinstance(node, ast.Call) and self._aliases.qualified_name(node.func) in ("pandas.Series", "pandas.DataFrame")


def _never(_: object) -> bool:
    return False


def _choices(node: ast.IfExp) -> "list[ast.expr]":
    """What ``a if x else b if y else c`` can be."""
    out: "list[ast.expr]" = []
    todo: "list[ast.expr]" = [node]
    while todo:
        part = todo.pop()
        if isinstance(part, ast.IfExp):
            todo.extend([part.orelse, part.body])
        else:
            out.append(part)
    return out


def _data_argument(call: ast.Call) -> "ast.expr | None":
    """The ``data`` argument of the call, ``None`` when it has none."""
    if call.args:
        return call.args[0]
    for kw in call.keywords:
        if kw.arg == "data":
            return kw.value
    return None


def _findings_in(tree: ast.Module, rel: str, aliases: ImportAliases, lines: list[str], record_names: "Collection[str]" = DEFAULT_RECORD_NAMES) -> list[Finding]:
    """The findings in one parsed file."""
    out: list[Finding] = []
    data_of = _Data(tree, aliases)
    for node in nodes_of(tree, ast.Call):
        if aliases.qualified_name(node.func) != "pandas.DataFrame":
            continue
        data = _data_argument(node)
        if data is None or any(kw.arg in ("copy", None) for kw in node.keywords):  # **kwargs may carry copy=
            continue
        if (isinstance(data, ast.Name) and data.id in record_names) or data_of.costs_the_same(data):
            continue
        if has_marker(lines, SUPPRESSION, *own_lines(node)):
            continue
        out.append(
            Finding(
                rel,
                node.lineno,
                RULE,
                "pandas.DataFrame(...) over existing data without copy=: pandas copies the data (pass copy=False when the source is not written to afterwards)",
            )
        )
    return out


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    record_names: "Collection[str]" = DEFAULT_RECORD_NAMES,
) -> FileCheck:
    def per_file(parsed: ParsedFile) -> "Iterable[Finding]":
        if "DataFrame" not in parsed.words:
            return ()
        if "DataFrame" not in parsed.words:
            return []
        return _findings_in(parsed.tree, parsed.rel, ImportAliases.from_tree(parsed.tree), parsed.lines, record_names)

    return findings_check(root, per_file, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


def find_pandas_frame_copy_default(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    record_names: "Collection[str]" = DEFAULT_RECORD_NAMES,
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line. A first argument that is a name in *record_names* (default ``rows``, ``records``) is a list of
    records, not an array, and is not reported, whatever it is bound to.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, record_names=record_names))


def _assert_check(
    root: Union[str, Path],
    *,
    advisory: bool = True,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    record_names: "Collection[str]" = DEFAULT_RECORD_NAMES,
) -> FileCheck:
    def report(found: "list[Finding]") -> None:
        if advisory:
            for f in found:
                warnings.warn(f.render(), PandasFrameCopyWarning, stacklevel=2)
            return
        guidance = "pass copy=False (the source must not be written to afterwards), build the frame from a literal, or `# copy-ok: <reason>`"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="pandas_frame_copy_default", refresh_command="PY_CI_SHARED_REFRESH=pandas_frame_copy_default")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} pandas-frame-copy-default finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, record_names=record_names).then(report)


@checked_per_file(_assert_check)
def assert_pandas_frame_copy_default(
    root: Union[str, Path],
    *,
    advisory: bool = True,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    record_names: "Collection[str]" = DEFAULT_RECORD_NAMES,
) -> None:
    """Warn on each finding (``advisory=True``, the default); with ``advisory=False`` fail on any finding, or on any finding *baseline_path* does not accept."""
    run_check(
        _assert_check(
            root,
            advisory=advisory,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
            record_names=record_names,
        )
    )
