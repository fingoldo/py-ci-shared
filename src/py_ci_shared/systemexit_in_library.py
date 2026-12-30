"""``sys.exit()`` / ``raise SystemExit`` inside a function that is not a script entry: a library helper that a background thread can reach.

``SystemExit`` is not an ``Exception``, so ``except Exception`` lets it through and it ends only the thread that raised it: a dashboard helper
written for a CLI (``_get_dsn`` calling ``sys.exit(1)``) was later imported and called from background threads, and a missing DSN silently killed
the cache scheduler and the health alerter while the service looked alive.

Reported, for a ``sys.exit``/``exit``/``quit``/``os._exit`` call or a ``raise SystemExit`` inside a function, when EITHER the module has no
``if __name__ == "__main__":`` guard (it is a library) OR the function's name is imported by name from another scanned module (a CLI helper
that became shared).

A library module (no ``__main__`` guard, not a ``__main__.py``) is also judged at import time: an exit at module or class level, or in a
lambda, is a finding whatever its name, since importing the module runs it (``os.abort`` included). ``__main__`` guarded modules are scripts.

Test files (``tests/`` directories, ``test_*.py``, ``conftest.py``) are skipped unless *include_tests*.

Not reported: functions named like an entry (*entry_names* regex, default anchored: exactly ``main``/``cli``/``run_cli``/``parse_args``/``entry`` (leading underscores allowed) or a ``main_``/``cli_`` prefix, so ``get_domain_dsn`` and ``client_config`` are not exempt); a function with a
parameter whose name matches *opt_in_param_regex* (default ``exit``: an opt-in ``exit_on_fail`` flag); a line carrying
``# exit-ok: <reason>`` (on the line or the line above); an exit at module level inside the guard.

Usage::

    from py_ci_shared.systemexit_in_library import assert_no_systemexit_in_library

    def test_no_systemexit_in_library():
        assert_no_systemexit_in_library(REPO / "src")
"""

from __future__ import annotations

import ast
import re
from pathlib import Path, PurePosixPath
from collections.abc import Iterable, Iterator
from typing import Optional, Union

from ._core.packed import FactLog
from ._core import Baseline, Finding, ImportAliases, child_nodes, nodes_of
from ._core.markers import has_marker, own_lines
from ._core.scopes import iter_scopes
from ._core.shared_helpers import is_main_guard, is_test_path as _is_test_path
from ._core.source import spelled_out
from ._core.vocabulary import EXIT_BUILTINS
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = ["RULE", "assert_no_systemexit_in_library", "find_systemexit_in_library"]

RULE = "systemexit-in-library"
MARKER = "exit-ok"
DEFAULT_ENTRY_NAMES = r"^_*(?:main|cli|run_cli|parse_args|entry|entrypoint)$|^_*(?:main|cli)_"
DEFAULT_OPT_IN_PARAM = r"exit"
_EXIT_CALLS = EXIT_BUILTINS | {"_exit"}
_EXIT_WORDS = ("exit", "quit", "abort")  # `SystemExit` matches through `exit`


def _has_main_guard(tree: ast.Module) -> bool:
    return any(map(is_main_guard, tree.body))


def _imported_names(trees: dict) -> dict:
    """``{name: {rel paths that import it by name}}`` over every scanned module."""
    out: dict = {}
    for rel, tree in trees.items():
        modules: set = set()
        for node in nodes_of(tree, ast.ImportFrom, ast.Import):  # the index query, not two walks of every node of every module
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    out.setdefault(alias.name, set()).add(rel)
            else:
                modules.update((a.asname or a.name).split(".")[0] for a in node.names)
        if modules:  # `import cli_tool; cli_tool.get_dsn()`
            for attribute in nodes_of(tree, ast.Attribute):
                if isinstance(attribute.value, ast.Name) and attribute.value.id in modules:
                    out.setdefault(attribute.attr, set()).add(rel)
    return out


_QUALIFIED_EXITS = {
    "sys.exit": "sys.exit()",
    "os._exit": "os._exit()",
    "os.abort": "os.abort()",
    "builtins.exit": "exit()",
    "builtins.quit": "quit()",
}


def _mechanism(kind: str) -> str:
    """Why the exit is a problem: ``os._exit`` ends the process at once (41-F2); the others raise SystemExit, which only ends the thread."""
    if "_exit" in kind or "abort" in kind:
        return "os._exit() ends the whole process at once, running no finally blocks or atexit handlers"
    return "SystemExit passes `except Exception` and ends only the calling thread"


def _exit_kind(node: ast.AST, aliases: Optional[ImportAliases] = None) -> Optional[str]:
    if isinstance(node, ast.Call):
        func = node.func
        if aliases is not None:
            for qualified in aliases.qualified_names(func):
                if qualified in _QUALIFIED_EXITS:  # `import sys as _sys`, `from sys import exit as bye`
                    return _QUALIFIED_EXITS[qualified]
        if isinstance(func, ast.Attribute) and func.attr in _EXIT_CALLS and isinstance(func.value, ast.Name) and func.value.id in {"sys", "os", "builtins"}:
            return f"{func.value.id}.{func.attr}()"
        if isinstance(func, ast.Name) and func.id in _EXIT_CALLS:
            return f"{func.id}()"
    if isinstance(node, ast.Raise) and node.exc is not None:
        target = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
        if isinstance(target, ast.Name) and target.id == "SystemExit":
            return "raise SystemExit"
    return None


def _exits_in(nodes: list, aliases: Optional[ImportAliases]) -> list:
    """The ``(node, kind)`` pairs for a function's own nodes (a nested scope is not entered), from the shared scope index."""
    out: list = []
    for node in nodes:
        if not isinstance(node, (ast.Call, ast.Raise)):
            continue
        kind = _exit_kind(node, aliases)
        if kind is not None:
            out.append((node, kind))
    return out


def _import_time_exits(tree: ast.Module, aliases: ImportAliases) -> list:
    """``(node, kind)`` for each exit that runs when the module is imported: module and class bodies, and lambdas. A function body
    runs only when called, so it is not entered (the function rule covers it)."""
    out: list = []
    stack: list = [tree]
    while stack:
        node = stack.pop()
        if node is not tree and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        kind = _exit_kind(node, aliases)
        if kind is not None:
            out.append((node, kind))
        stack.extend(child_nodes(node))
    return out


def _import_time_findings(rel: str, tree: ast.Module, aliases: ImportAliases, lines: list) -> list[Finding]:
    """An exit that runs at import time in a library module ends the importer, so it is a finding whatever its name."""
    return [
        Finding(
            rel,
            node.lineno,
            RULE,
            f"{kind} runs at import time in a library module (no __main__ guard): {_mechanism(kind)}; importing this module ends the importer. "
            "Move the exit into main()",
        )
        for node, kind in _import_time_exits(tree, aliases)
        if not has_marker(lines, MARKER, *own_lines(node))
    ]


def _params(fn: Union[ast.FunctionDef, ast.AsyncFunctionDef]) -> list:
    a = fn.args
    return [p.arg for p in [*a.posonlyargs, *a.args, *a.kwonlyargs, *([a.vararg] if a.vararg else []), *([a.kwarg] if a.kwarg else [])]]


def _functions_in(tree: ast.Module) -> "Iterator[ast.FunctionDef | ast.AsyncFunctionDef]":
    return (node for node in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef))


def _library_exits(
    parsed: ParsedFile, functions: "Iterable[ast.FunctionDef | ast.AsyncFunctionDef]", aliases: ImportAliases, guarded: bool
) -> "Iterator[tuple[str, Optional[str], bool, Finding]]":
    own_of = {id(scope.node): scope.nodes for scope in iter_scopes(parsed.tree) if scope.node is not None}  # the shared per-tree index
    why = "imported by another module" if guarded else "the module has no __main__ guard"
    for fn in functions:
        for node, kind in _exits_in(own_of[id(fn)], aliases):
            if has_marker(parsed.lines, MARKER, *own_lines(node)):
                continue
            message = f"{fn.name}: {kind} in a library function ({why}); {_mechanism(kind)}. Raise a normal exception and exit in main()"
            yield parsed.rel, fn.name, guarded, Finding(parsed.rel, node.lineno, RULE, message)


def _find_check(
    root: Union[str, Path],
    *,
    entry_names: str = DEFAULT_ENTRY_NAMES,
    opt_in_param_regex: str = DEFAULT_OPT_IN_PARAM,
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    imports: "FactLog[tuple[str, list[str]]]" = FactLog()
    entry, opt_in = re.compile(entry_names, re.IGNORECASE), re.compile(opt_in_param_regex, re.IGNORECASE)
    # (file, function, whether its module has a __main__ guard, finding) in report order; an import-time finding has no function
    candidates: "list[tuple[str, Optional[str], bool, Finding]]" = []

    def visit(parsed: ParsedFile) -> None:
        imports.append((parsed.rel, sorted(_imported_names({parsed.rel: parsed.tree}))))
        # Every exit spells exit, quit, abort or SystemExit, under whatever alias it was imported: a file without them has none.
        if not include_tests and _is_test_path(parsed.rel):
            return
        text = spelled_out(parsed.source).lower()
        if not any(word in text for word in _EXIT_WORDS):
            return
        guarded = _has_main_guard(parsed.tree)
        aliases = ImportAliases.from_tree(parsed.tree, scoped=True)
        lines = parsed.lines
        if not guarded and PurePosixPath(parsed.rel).name != "__main__.py":
            candidates.extend((parsed.rel, None, guarded, found) for found in _import_time_findings(parsed.rel, parsed.tree, aliases, lines))
        library = (fn for fn in _functions_in(parsed.tree) if not entry.search(fn.name) and not any(opt_in.search(p) for p in _params(fn)))
        candidates.extend(_library_exits(parsed, library, aliases, guarded))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        imported: "dict[str, set[str]]" = {}
        for importer, names in imports:
            for name in names:
                imported.setdefault(name, set()).add(importer)
        # in a guarded module a function is a library one only when another module imports it
        out = [found for rel, name, guarded, found in candidates if name is None or not guarded or imported.get(name, set()) - {rel}]
        return sorted(out, key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git, include_stubs=True)


def find_systemexit_in_library(
    root: Union[str, Path],
    *,
    entry_names: str = DEFAULT_ENTRY_NAMES,
    opt_in_param_regex: str = DEFAULT_OPT_IN_PARAM,
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every exit inside a library function under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(
        _find_check(
            root,
            entry_names=entry_names,
            opt_in_param_regex=opt_in_param_regex,
            include_tests=include_tests,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )


def _assert_check(
    root: Union[str, Path],
    *,
    entry_names: str = DEFAULT_ENTRY_NAMES,
    opt_in_param_regex: str = DEFAULT_OPT_IN_PARAM,
    include_tests: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: "list[Finding]") -> None:
        guidance = "raise a normal exception from the helper and exit only in main() (or mark `# exit-ok: reason`)"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="systemexit_in_library", refresh_command="PY_CI_SHARED_REFRESH=systemexit_in_library")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} systemexit-in-library finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(
        root,
        entry_names=entry_names,
        opt_in_param_regex=opt_in_param_regex,
        include_tests=include_tests,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    ).then(report)


@checked_per_file(_assert_check)
def assert_no_systemexit_in_library(
    root: Union[str, Path],
    *,
    entry_names: str = DEFAULT_ENTRY_NAMES,
    opt_in_param_regex: str = DEFAULT_OPT_IN_PARAM,
    include_tests: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any exit inside a library function, or with *baseline_path* on any the baseline does not accept."""
    run_check(
        _assert_check(
            root,
            entry_names=entry_names,
            opt_in_param_regex=opt_in_param_regex,
            include_tests=include_tests,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
