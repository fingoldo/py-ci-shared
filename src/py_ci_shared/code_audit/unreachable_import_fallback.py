"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from .._core.ast_try import TRY_NODES
from pathlib import Path
from collections.abc import Iterator
from typing import Optional

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of
from .._core.scopes import functions_around, own_nodes
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, child_nodes, file_in_tree, module_level_names, walk_nodes

__all__ = ["scan_unreachable_import_fallback"]

# --- a defensive import guard for a module already imported unconditionally --------------------
#
# `try: from X import Y / except ImportError: <fallback>` below an import of `X` with no guard at all,
# at module scope or at the top of the same function. The code cannot get here without `X`, so the handler is unreachable -- and its
# comment usually advertises a degradation path ("minimal test environment", "optional dependency")
# that does not exist and has never run.
#
# Confirmed instance: a scraper's dead `except ImportError` whose comment claimed a tested
# minimal-environment fallback, in a file that imports the same package unconditionally fifteen
# lines above.
#
# One instance, and worth automating anyway, for a specific reason: the defensive-lazy-import idiom
# is ubiquitous, and a package whose `__init__` re-exports names through a loop makes "is this name
# importable" genuinely hard for a READER to answer while remaining a single pass for a checker.
# That asymmetry is the argument, not the count.


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
#: What an import statement asks for: the module, and the name in it (empty for ``import module``).
_Imported = tuple[str, str]


def _is_type_checking_guard(test: ast.expr, aliases: ImportAliases) -> bool:
    """True for ``if TYPE_CHECKING:`` / ``if typing.TYPE_CHECKING:``.

    Only those two plain forms. A compound condition (``if TYPE_CHECKING or X:``)
    may well execute at runtime, and treating it as type-only would hide a
    genuinely dead handler -- the thing this rule exists to find.
    """
    return aliases.is_called(test, "TYPE_CHECKING")


def _package_of(rel: str) -> str:
    """The dotted PACKAGE a repo-relative file's relative imports resolve against."""
    stem = rel[:-3] if rel.endswith(".py") else rel
    parts = stem.split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    else:
        parts = parts[:-1]
    return ".".join(parts)


def _resolved_module(node: ast.ImportFrom, package: str) -> "str | None":
    """The absolute dotted module an ``ImportFrom`` names, resolving ``from . import x`` too.

    Excluding relative imports outright made the rule blind in BOTH directions: a genuinely dead
    handler around `from . import util` was invisible, and a relative unconditional import never
    counted as certain.
    """
    if node.level == 0:
        return node.module
    base = package.split(".") if package else []
    prefix = base[: len(base) - node.level + 1] if len(base) >= node.level else []
    parts = [*prefix, *(node.module.split(".") if node.module else [])]
    return ".".join(parts) if parts else None


def _unconditional_imports(body: "list[ast.stmt]", package: str = "") -> "list[tuple[_Imported, int]]":
    """``((module, name), line)`` for every FULL dotted module path that *body* imports OUTSIDE any try block.

    The full path, not the top-level package. `import pyutilz.distributed` can fail on a missing
    optional dependency even where `import pyutilz` is certain, so comparing only the package
    reported every optional-submodule guard in a test suite as dead -- thirteen of this rule's
    fourteen first hits.
    """
    # DIRECT STATEMENTS OF THE BODY ONLY. Walking the whole tree counted a function-local
    # lazy import, a `if sys.platform == "win32":` branch import and a TYPE_CHECKING-only import
    # as unconditional, declaring live `except ImportError` handlers dead. A statement nested in
    # ANY compound statement is conditional by construction, which subsumes the try-block and
    # TYPE_CHECKING special cases the previous version needed.
    return [(imported, stmt.lineno) for stmt in body for imported in _imported(stmt, package)]


def _guarded_again(tree: ast.Module, package: str) -> "Iterator[tuple[ast.Try, set[_Imported]]]":
    """Every ``try`` that catches an ``ImportError``, with the imports that are certain where it runs.

    An import further down makes no handler dead: ``try: import numpy / except ImportError: sys.exit("...")`` above
    ``import numpy as np`` is what prints the message. A function runs after the module body, so all of that counts there."""
    guards = [node for node in nodes_of(tree, *TRY_NODES) if _catches_import_error(node)]
    if not guards:
        return
    at_module_level = _unconditional_imports(tree.body, package)
    for scope in (tree, *functions_around(tree, guards)):
        own = at_module_level if scope is tree else _unconditional_imports(scope.body, package)
        always = set() if scope is tree else {imported for imported, _ in at_module_level}
        if not own and not always:
            continue
        for node in own_nodes(scope.body, _FUNCTIONS):
            if isinstance(node, TRY_NODES) and _catches_import_error(node):
                yield node, always | {imported for imported, line in own if line < node.lineno}


def _statements_in(body: "list[ast.stmt]") -> "Iterator[ast.stmt]":
    """Every statement in ``body``, descending into compound statements but not into nested defs."""
    todo: list[ast.stmt] = list(body)
    while todo:
        node = todo.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        todo.extend(child for child in child_nodes(node) if isinstance(child, ast.stmt))


def _catches_import_error(node: ast.Try) -> bool:
    """True if any handler of ``node`` names ``ImportError`` or ``ModuleNotFoundError``."""
    return any(
        (isinstance(h.type, ast.Name) and h.type.id in ("ImportError", "ModuleNotFoundError"))
        or (isinstance(h.type, ast.Tuple) and any(isinstance(e, ast.Name) and e.id in ("ImportError", "ModuleNotFoundError") for e in h.type.elts))
        for h in node.handlers
    )


def _imported(stmt: ast.stmt, package: str) -> "set[_Imported]":
    """What a single import statement asks for (empty for any other statement, and for a relative import that leaves the tree)."""
    if isinstance(stmt, ast.Import):
        return {(a.name, "") for a in stmt.names}
    if isinstance(stmt, ast.ImportFrom):
        resolved = _resolved_module(stmt, package)
        return {(resolved, a.name) for a in stmt.names} if resolved else set()
    return set()


def _cannot_fail(wanted: "_Imported", certain: "set[_Imported]") -> "Optional[bool]":
    """Whether an import is sure to work where *certain* ones have worked; None when that hangs on what the module binds, see :func:`_bound_in_tree`.

    ``from pkg import name`` raises ``ImportError`` for a missing NAME too, and another release of ``pkg`` may lack it
    (``from sklearn.metrics import root_mean_squared_error``). So the name has to be imported above as well, unless ``pkg`` is
    part of this tree and has one version. A submodule can always fail by itself."""
    module, name = wanted
    if module not in {known for known, _ in certain}:
        return False
    return True if not name or name == "*" or wanted in certain else None


def _bound_in_tree(wanted: "_Imported", root: Path) -> bool:
    """Whether the module of *wanted* is part of this tree and binds the name itself."""
    module, name = wanted
    own = file_in_tree(module, root)
    if own is None or file_in_tree(f"{module}.{name}", root) is not None:
        return False
    tree = _safe_parse(own)
    return tree is not None and not {name, "*"}.isdisjoint(module_level_names(tree))


def scan_unreachable_import_fallback(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find `except ImportError` guards around a module the file already imports unconditionally.

    The handler cannot run, and the comment beside it typically describes a degradation path that
    has never executed -- which is worse than no comment, because a reader takes it as evidence
    that the path is supported.

    For a package of this tree the MODULE is compared, not the individual name: one that re-exports
    through its `__init__` can bind a name no `from X import Y` in the tree mentions. For any other
    package the name counts as well, because another release may lack it. The FULL dotted path is
    used, because `import pkg.optional_submodule` can fail where `import pkg` cannot, and every
    import of the guarded block has to be certain, because one of them is enough to need the handler.
    """
    found: "list[tuple[Finding, tuple[_Imported, ...]]]" = []  # with what has to be bound in other files of the tree

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        rel = _rel(py, root)
        package = _package_of(rel)
        guards = list(_guarded_again(tree, package))
        if not guards:
            return
        src_lines = _read_src_lines(py)
        aliases = ImportAliases.from_tree(tree)

        # A try inside `if TYPE_CHECKING:` never runs, so it is a stub-import guard for the type checker, not a
        # runtime handler that can be dead. Its import is not counted as certain above; the handler is skipped here.
        type_only_tries = {
            id(inner) for guard in nodes_of(tree, ast.If) if _is_type_checking_guard(guard.test, aliases) for stmt in guard.body for inner in walk_nodes(stmt)
        }
        for node, certain in guards:
            if id(node) in type_only_tries:
                continue

            # The whole guarded block, not only its direct children: `try:` / `if True:` /
            # `import numpy` is the same guarded import one level deeper.
            guarded = [(stmt, _imported(stmt, package)) for stmt in _statements_in(node.body) if isinstance(stmt, (ast.Import, ast.ImportFrom))]
            sure = {one: _cannot_fail(one, certain) for _, wanted in guarded for one in wanted}
            if not all(wanted for _, wanted in guarded) or False in sure.values():
                continue
            open_questions = tuple(sorted(one for one, answer in sure.items() if answer is None))
            for stmt, wanted in guarded:
                already = sorted({module for module, _ in wanted})
                found.append((
                    Finding(
                        check="unreachable_import_fallback",
                        severity="Low",
                        file=rel,
                        line=stmt.lineno,
                        snippet=_line_text(src_lines, stmt.lineno),
                        detail=(
                            f"`{already[0]}` is imported unconditionally above, so this "
                            "`except ImportError` cannot fire. The handler is dead code, and any comment "
                            "beside it describes a degradation path that has never run -- which reads as "
                            "evidence that the path is supported."
                        ),
                    ), open_questions)
                )

    each_py_file(root, exclude_dirs, visit)
    # The other files are read after the walk, so that what a visit found can be remembered.
    bound = {one: _bound_in_tree(one, root) for one in sorted({one for _, questions in found for one in questions})}
    return [finding for finding, questions in found if all(bound[one] for one in questions)]
