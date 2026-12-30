"""Constructor parameters nothing ever reads: a knob that is accepted, stored, documented and ignored.

An estimator's ``__init__`` parameter is a public promise. When the value is stored on the instance and never read, the
parameter still shows up in ``get_params()``, in a repr and in a grid search, so tuning or disabling it changes nothing
and reports no error - the shipped instance was five ``moe_*`` parameters whose gate was configured from a different
object entirely, one of them documented as "Default ON ... never worse than the lag failsafe".

A parameter counts as read when it is used in the ``__init__`` body beyond a plain store (validated, combined, passed
on), or when the attribute it was stored into - under whatever name, ``self._p = p`` included - is read anywhere in the
scanned package, through any receiver, since a wrapper commonly reads ``est.p`` off the estimator it holds.

Usage from a repository's meta tests::

    from py_ci_shared.unread_init_params import assert_no_unread_init_params

    def test_no_unread_constructor_parameters():
        assert_no_unread_init_params(files=PACKAGE_FILES, repo_root=REPO_ROOT, allowlist={"random_state": "sklearn clone"})
"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path

from ._core.node_index import docstring_ids
from ._core import nodes_of, relative_posix
from ._core.shared_helpers import ASSIGNMENTS, assigned
from ._core.perfile import FileCheck, checked_per_file, listed_check, run_check
from ._core import ParsedFile, ScanResult
from dataclasses import dataclass

__all__ = ["UnreadParam", "find_unread_init_params", "assert_no_unread_init_params"]

_SELF_NAMES = frozenset({"self", "cls"})


class UnreadParam:
    """One accepted-and-ignored parameter: where its class is, and what it is called."""

    __slots__ = ("cls", "lineno", "param", "path")

    def __init__(self, path: str, cls: str, param: str, lineno: int) -> None:
        self.path = path
        self.cls = cls
        self.param = param
        self.lineno = lineno

    def __repr__(self) -> str:
        return f"{self.path}:{self.lineno} {self.cls}.{self.param}"


def _init_of(node: ast.ClassDef) -> ast.FunctionDef | None:
    """The class's own ``__init__``, or None."""
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "__init__":
            return item  # type: ignore[return-value]
    return None


def _param_names(init: ast.FunctionDef) -> list[str]:
    """The declared parameter names, without ``self`` and without ``*args`` / ``**kwargs``."""
    a = init.args
    names = [p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs)]
    return [n for n in names if n not in _SELF_NAMES]


def _store_targets(param: str, uses: int, assigned_pairs: "list[list[tuple[ast.expr, ast.expr]]]") -> set[str] | None:
    """The attribute names ``param`` is plainly stored into by the *assigned_pairs* of each assignment, or None when the body, which reads it *uses* times, does anything else with it.

    The attribute is often renamed on the way in (``self._sampler = sampler``), so the stored-under name is what the rest
    of the package reads - checking the parameter's own name there would report every renamed store as dead.
    """
    stored: set[str] = set()
    plain_stores = 0
    for of_one in assigned_pairs if uses else ():
        pairs = [(target, value) for target, value in of_one if isinstance(value, ast.Name) and value.id == param]
        if pairs and all(isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id in _SELF_NAMES for t, _ in pairs):
            stored.update(t.attr for t, _ in pairs if isinstance(t, ast.Attribute))  # `self.a = self.b = p` stores one read twice
            plain_stores += len({id(value) for _, value in pairs})
    return stored if uses and uses == plain_stores else None


def _declaration_strings(tree: ast.Module) -> set[int]:
    """``id()`` of string constants that DECLARE names rather than read them: ``__slots__``/``__all__`` entries and
    docstrings. ``__slots__ = ("alpha",)`` makes ``alpha`` storable, it does not read it."""
    out = set(docstring_ids(tree))
    for node in nodes_of(tree, ast.Assign, ast.AnnAssign):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if node.value is not None and any(isinstance(t, ast.Name) and t.id in ("__slots__", "__all__") for t in targets):
            out.update(id(n) for n in nodes_of(node.value, ast.Constant))
    return out


def _read_attributes(trees: Iterable[ast.Module]) -> set[str]:
    """Attribute names read anywhere: ``x.p`` in a load context, ``getattr(x, "p")``, and any string literal used as a key.

    The string literals are deliberately generous: a parameter named in ``get_params`` lists, in a ``__getstate__`` key set
    or in a config-copy dict is being used, and no repository should have to allowlist those one by one.
    """
    names: set[str] = set()
    for tree in trees:
        declarations = _declaration_strings(tree)
        names.update(node.attr for node in nodes_of(tree, ast.Attribute) if isinstance(node.ctx, ast.Load))
        names.update(node.value for node in nodes_of(tree, ast.Constant) if isinstance(node.value, str) and id(node) not in declarations)
    return names


@dataclass(frozen=True)
class _InitFacts:
    """One file's attribute reads, and the ``__init__`` parameters it stores with the attributes they are stored in."""

    read: "set[str]"
    stored: "list[tuple[str, str, str, int, set[str]]]"


def _init_facts(parsed: ParsedFile, repo_root: Path) -> _InitFacts:
    rel = relative_posix(parsed.path, repo_root)
    stored_in: "list[tuple[str, str, str, int, set[str]]]" = []
    for node in nodes_of(parsed.tree, ast.ClassDef):
        init = _init_of(node)
        if init is None:
            continue
        reads = Counter(n.id for n in nodes_of(init, ast.Name) if isinstance(n.ctx, ast.Load))
        pairs = [pairs for n in nodes_of(init, *ASSIGNMENTS) if (pairs := assigned(n))]
        for param in _param_names(init):
            stored = _store_targets(param, reads[param], pairs)
            if stored is not None:
                stored_in.append((rel, node.name, param, init.lineno, stored))
    return _InitFacts(_read_attributes((parsed.tree,)), stored_in)


def _unread(facts: "list[_InitFacts]") -> "list[UnreadParam]":
    read: "set[str]" = set().union(*(one.read for one in facts))
    out = [UnreadParam(rel, cls, param, line) for one in facts for rel, cls, param, line, stored in one.stored if not stored & read]
    return sorted(out, key=lambda u: (u.path, u.cls, u.param))


def _find_check(files: Iterable[Path], repo_root: Path, *, allow_unparsed: bool = False) -> FileCheck:
    def report(facts: "list[_InitFacts]", scan: ScanResult) -> "list[UnreadParam]":
        if scan.unparsed and not allow_unparsed:
            scan.check_unparsed()
        return _unread(facts)

    return listed_check([Path(p) for p in files], lambda parsed: [_init_facts(parsed, repo_root)], report, min_files=0, rel_root=repo_root)


@checked_per_file(_find_check)
def find_unread_init_params(files: Iterable[Path], repo_root: Path, *, allow_unparsed: bool = False) -> list[UnreadParam]:
    """Every ``__init__`` parameter that is only stored on the instance and read nowhere in the scanned files.

    A file that cannot be read or parsed raises :class:`py_ci_shared._core.UnparsedFilesError`: its reads are unknown, so
    every parameter it reads would be reported unread. ``allow_unparsed=True`` skips such files instead. Paths outside
    *repo_root* are reported by their absolute POSIX path rather than raising.
    """
    return run_check(_find_check(files, repo_root, allow_unparsed=allow_unparsed))


def _assert_check(
    files: Iterable[Path], repo_root: Path, allowlist: Mapping[str, str] | None = None, min_files: int = 1, allow_unparsed: bool = False
) -> FileCheck:
    def report(facts: "list[_InitFacts]", scan: ScanResult) -> None:
        if scan.parsed_count < min_files:
            raise AssertionError(f"scanned only {scan.parsed_count} parsed files (< {min_files}); the scan lost its subject")
        if not allow_unparsed:
            scan.check_unparsed()
        accepted = dict(allowlist or {})
        empty = sorted(k for k, v in accepted.items() if not str(v).strip())
        if empty:
            raise AssertionError(f"allowlisted parameters need a reason: {empty}")
        unread = _unread(facts)
        bad = [u for u in unread if u.param not in accepted]
        stale = sorted(set(accepted) - {u.param for u in unread})
        msgs = []
        if bad:
            msgs.append(
                "constructor parameters that nothing reads (they still appear in get_params, in a repr and in a grid "
                "search, so setting them changes nothing and reports nothing): " + "; ".join(map(repr, bad))
            )
        if stale:
            msgs.append(f"allowlisted parameters that are read after all: {stale}")
        if msgs:
            raise AssertionError("\n".join(msgs))

    return listed_check([Path(p) for p in files], lambda parsed: [_init_facts(parsed, repo_root)], report, min_files=min_files, rel_root=repo_root)


@checked_per_file(_assert_check)
def assert_no_unread_init_params(
    files: Iterable[Path], repo_root: Path, allowlist: Mapping[str, str] | None = None, min_files: int = 1, allow_unparsed: bool = False
) -> None:
    """Fail on a constructor parameter that nothing reads.

    ``allowlist`` maps a parameter name to the reason it is accepted unread (a sklearn meta-parameter consumed by
    ``get_params`` alone, say); an empty reason is rejected, and an entry with nothing left to excuse must be removed.
    A file that cannot be parsed fails unless *allow_unparsed*.
    """
    run_check(_assert_check(files, repo_root, allowlist, min_files, allow_unparsed))
