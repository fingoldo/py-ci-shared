"""Shared check: a test double reaching duck-typed production code must be spec-bound.

2026-09-05 glossum agent wave, findings 02-F1 through 02-F5. ``advisory_lock.claim_lock``
resolves the session it runs lock SQL against through ``getattr(target, "session", None)``
-- the indirection exists because one caller swaps its session mid-flight. A bare
``AsyncMock()`` AUTO-CREATES that attribute, so every lock statement went to a different
child mock whose ``scalar()`` was a truthy Mock: the lock always appeared acquired, the
conflict never raised, and a test named "exits early on lock conflict" never reached one.
Five tests across four files were affected, and one of them fell through into the batch
loop it was protecting and span for over two hours, growing to 82 GiB.

The production-side alternative was considered and rejected there: making the resolver
follow ``.session`` only when it is a real session would break legitimate hand-written
holder fakes, and no attribute test can distinguish a Mock from a holder. The rule belongs
on the test side, which is what this enforces.

SCOPE, deliberately narrow
--------------------------
``Mock()``/``AsyncMock()`` with no spec is the right tool for a commit coroutine, a context
manager or an HTTP client, and a file-wide ban flagged five files whose doubles never reach
a lock. Two shapes are reported instead:

* a spec-less mock bound to a name matching ``name_hints`` (e.g. anything with "session" in
  it) -- plainly, by tuple unpacking, or as ``with patch(...) as session`` -- and
* a spec-less mock reaching one of ``entry_points`` -- the functions that take the duck-typed
  object -- directly or through any name bound to one in the same scope (``m = AsyncMock();
  claim_lock(m)``).

``spec=None`` is spec-less, and the mock classes resolve through imports (``AsyncMock as AM``).

Usage::

    from py_ci_shared.spec_bound_doubles import assert_doubles_are_spec_bound

    def test_no_bare_mock_reaches_the_lock():
        assert_doubles_are_spec_bound(
            files=lock_driving_tests,
            entry_points={"claim_lock", "try_claim_lock"},
            name_hints={"session"},
            repo_root=REPO,
        )
"""

from __future__ import annotations

import ast
import logging
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Optional

from ._core.node_index import nodes_of
from ._core import ImportAliases, SourceError, parse_file, read_source, relative_posix
from ._core.source import spelled_out
from ._core.scopes import statement_nodes
from ._core.visit_cache import call_gate, visit_files

__all__ = ["DEFAULT_MOCK_NAMES", "assert_doubles_are_spec_bound", "files_driving", "find_unbound_doubles", "is_bare_mock"]

_LOG = logging.getLogger(__name__)

DEFAULT_MOCK_NAMES = frozenset({"Mock", "MagicMock", "AsyncMock", "NonCallableMock"})
#: ``patch(...)`` spellings whose ``as`` target is a MagicMock unless given a spec.
_PATCHERS = frozenset({"patch", "patch.object", "patch.multiple"})
_SPEC_KEYWORDS = ("spec", "spec_set", "autospec")


def _truthy_keyword(call: ast.Call, names: Iterable[str]) -> bool:
    wanted = set(names)
    return any(kw.arg in wanted and not (isinstance(kw.value, ast.Constant) and not kw.value.value) for kw in call.keywords)


def _callee(call: ast.Call, aliases: Optional[ImportAliases]) -> set[str]:
    func = call.func
    names = {func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")}
    if aliases is not None:
        qualified = aliases.qualified_name(call)
        if qualified:
            names.add(qualified.rsplit(".", 1)[-1])
    return names


def is_bare_mock(node: ast.AST, mock_names: frozenset[str] = DEFAULT_MOCK_NAMES, aliases: Optional[ImportAliases] = None) -> bool:
    """True for ``Mock()`` / ``AsyncMock()`` with no positional spec and no truthy ``spec``/``spec_set``
    (``spec=None`` is bare). With *aliases*, ``AsyncMock as AM`` is recognised too."""
    if not isinstance(node, ast.Call):
        return False
    if not (_callee(node, aliases) & mock_names):
        return False
    return not node.args and not _truthy_keyword(node, ("spec", "spec_set"))


def _is_bare_patch(node: ast.AST, aliases: ImportAliases) -> bool:
    """``patch("x")`` / ``patch.object(o, "a")`` whose replacement is an unspecced MagicMock."""
    if not isinstance(node, ast.Call):
        return False
    qualified = aliases.qualified_name(node) or ""
    tail = ".".join(qualified.split(".")[-2:]) if qualified.endswith((".object", ".multiple")) else qualified.rsplit(".", 1)[-1]
    if tail not in _PATCHERS:
        return False
    if any(kw.arg in ("new", "new_callable") for kw in node.keywords):
        return False
    return not _truthy_keyword(node, _SPEC_KEYWORDS)


def _scopes(tree: ast.Module) -> Iterator[list[ast.AST]]:
    """The nodes of the module scope and of every function, each without its nested scopes, in source order."""
    for scope in (tree, *nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef)):
        yield sorted(statement_nodes(scope), key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0)))


def _bindings(node: ast.AST) -> list[tuple[ast.expr, ast.expr]]:
    """``(target, value)`` pairs a statement binds, tuple unpacking paired element by element."""
    pairs: list[tuple[ast.expr, ast.expr]] = []
    if isinstance(node, ast.Assign):
        for target in node.targets:
            pairs.extend(_pair(target, node.value))
    elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
        pairs.extend(_pair(node.target, node.value))
    return pairs


def _pair(target: ast.expr, value: ast.expr) -> list[tuple[ast.expr, ast.expr]]:
    if isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) and len(target.elts) == len(value.elts):
        out: list[tuple[ast.expr, ast.expr]] = []
        for t, v in zip(target.elts, value.elts):
            out.extend(_pair(t, v))
        return out
    return [(target, value)]


def _name_of(target: ast.expr) -> Optional[str]:
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return None


def _named_bindings(node: ast.AST, aliases: ImportAliases, mock_names: frozenset[str]) -> list[tuple[str, ast.expr, bool]]:
    """``(name, value, value is a bare mock)`` for every named binding a statement makes, ``with ... as`` included."""
    bound = list(_bindings(node))
    is_with = isinstance(node, (ast.With, ast.AsyncWith))
    if isinstance(node, (ast.With, ast.AsyncWith)):
        bound += [(item.optional_vars, item.context_expr) for item in node.items if item.optional_vars is not None]
    out: list[tuple[str, ast.expr, bool]] = []
    for target, value in bound:
        is_bare = is_bare_mock(value, mock_names, aliases) or (is_with and _is_bare_patch(value, aliases))
        name = _name_of(target)
        if name is not None:
            out.append((name, value, is_bare))
    return out


def _bare_argument_lines(call: ast.Call, bare: set[str], hints: frozenset[str], aliases: ImportAliases, mock_names: frozenset[str]) -> list[int]:
    """Lines of the arguments of an entry-point *call* that are a bare mock, or a name bound to one without a spec hint."""
    lines: list[int] = []
    for arg in list(call.args) + [kw.value for kw in call.keywords]:
        if is_bare_mock(arg, mock_names, aliases):
            lines.append(arg.lineno)
        elif isinstance(arg, ast.Name) and arg.id in bare and not _hinted(arg.id, hints):
            lines.append(arg.lineno)
    return lines


def _hinted(name: str, hints: frozenset[str]) -> bool:
    return any(h in name.lower() for h in hints)


def _unbound_lines(tree: ast.Module, entry_points: frozenset[str], name_hints: frozenset[str], mock_names: frozenset[str]) -> list[int]:
    aliases = ImportAliases.from_tree(tree)
    hints = frozenset(h.lower() for h in name_hints)
    lines: set[int] = set()
    for nodes in _scopes(tree):
        bare: set[str] = set()
        for node in nodes:
            for name, value, is_bare in _named_bindings(node, aliases, mock_names):
                if is_bare:
                    bare.add(name)
                    if _hinted(name, hints):
                        lines.add(value.lineno)
                else:
                    bare.discard(name)
            if isinstance(node, ast.Call) and _callee(node, aliases) & entry_points:
                lines.update(_bare_argument_lines(node, bare, hints, aliases, mock_names))
    return sorted(lines)


def find_unbound_doubles(
    path: Path,
    *,
    entry_points: frozenset[str],
    name_hints: frozenset[str],
    mock_names: frozenset[str] = DEFAULT_MOCK_NAMES,
) -> list[int]:
    """Lines where a spec-less mock is used as the duck-typed object: bound to a hinted name (plain, tuple-unpacked or
    ``with patch(...) as session``), or reaching an entry point directly or through any name bound to one. Raises
    ``SourceError`` for a file that cannot be read or parsed: an empty answer for it would read as clean."""
    return _unbound_lines(parse_file(path), frozenset(entry_points), frozenset(name_hints), mock_names)


def _text_or_none(path: Path) -> Optional[str]:
    """The file's text, or None when it cannot be read: the caller keeps such a file so the check reports it by path."""
    try:
        return read_source(path)
    except SourceError as exc:
        _LOG.warning("%s: unreadable, kept so the entry-point scan reports it by path: %s", path, exc)
        return None


def files_driving(files: Iterable[Path], entry_points: Iterable[str]) -> list[Path]:
    """The test files that mention one of the duck-typed entry points. A file that cannot be read is kept, so the
    check reports it rather than dropping it."""
    wanted = tuple(entry_points)
    return [path for path in files if _drives(path, wanted)]


def _drives(path: Path, wanted: Iterable[str]) -> bool:
    text = _text_or_none(path)
    spelled = spelled_out(text or "")
    return text is None or any(name in spelled for name in wanted)


def _problem_of(path: Path, rel: str, entry_points: frozenset[str], name_hints: frozenset[str], allow_unparsed: bool) -> Optional[str]:
    """What is wrong with the doubles of one test file, or that they could not be checked unless *allow_unparsed*."""
    try:
        lines = find_unbound_doubles(path, entry_points=entry_points, name_hints=name_hints)
    except SourceError as exc:
        return None if allow_unparsed else f"{rel}:{(exc.line if exc.line is not None else 1)}: {exc.kind}: {exc.message} - its doubles were not checked"
    if not lines:
        return None
    return (
        f"{rel} builds a spec-less mock at line(s) {lines} and hands it to duck-typed "
        f"code; a bare Mock auto-creates whatever attribute that code resolves through, "
        f"which silently routes the call to a different object"
    )


def _judged(files: Sequence[Path], repo_root: Path, entry_points: frozenset[str], name_hints: frozenset[str], allow_unparsed: bool) -> list[Optional[str]]:
    """For each of *files* that mentions an entry point: its problem, or None."""
    subjects: list[Optional[str]] = []

    def visit(path: Path) -> None:
        if _drives(path, entry_points):
            subjects.append(_problem_of(path, relative_posix(path, repo_root), entry_points, name_hints, allow_unparsed))

    visit_files(files, visit, repo_root)
    return subjects


def assert_doubles_are_spec_bound(
    *,
    files: Iterable[Path],
    entry_points: Iterable[str],
    name_hints: Iterable[str],
    repo_root: Path,
    min_subjects: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail when a spec-less mock is used where production duck-types on an attribute, or a subject file cannot
    be parsed (unless *allow_unparsed*)."""
    import pytest

    entries = frozenset(entry_points)
    hints = frozenset(h.lower() for h in name_hints)
    corpus = list(files)
    subjects = call_gate(lambda: _judged(corpus, repo_root, entries, hints, allow_unparsed))

    if len(subjects) < min_subjects:
        pytest.fail(f"only {len(subjects)} test file(s) mention {sorted(entries)} -- expected at least " f"{min_subjects}. The scan lost its subject.")

    problems = [problem for problem in subjects if problem is not None]
    if problems:
        pytest.fail(f"{len(problems)} file(s) with unbound doubles:\n  " + "\n  ".join(problems))
