"""A test module must not train a model while it is imported (audit 50-T5).

Every CI shard imports every test module to collect it. One full ``.fit(`` at module level, or in a class body, runs
on every shard that collects the file, so a slow fit keeps the macOS shards in collection until the job cap cancels
them (mlframe: three hours with nothing run). Calls inside a ``def`` body or a ``lambda`` run only when the test runs
and are not reported. Decorators and default argument values are evaluated at import and are reported.

Scope: ``test_*.py``, ``*_test.py`` and ``conftest.py`` under the tests root. A call is waived by a comment
``# import-fit-ok: <reason>`` on any line the call spans. The body of ``if __name__ == "__main__":`` does not run on import and is not judged.

``name_calls=True`` also judges plain calls of a listed name (``train_suite(...)``), and ``follow_helpers=True`` also reports a module-level call of a
function of the same module whose body trains: collection pays for that fit as much as for a direct one.
"""

from __future__ import annotations

import ast
import fnmatch
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Union

from ._core import Finding, child_nodes
from ._core.corpus import iter_files_pruned
from ._core.markers import has_marker, own_lines
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._core.unparse import unparse_stable

__all__ = ["DEFAULT_HEAVY_CALLS", "RULE", "WAIVER", "assert_no_fit_at_test_module_import", "find_fit_at_test_module_import"]

RULE = "fit-at-test-module-import"
WAIVER = "import-fit-ok:"
DEFAULT_HEAVY_CALLS: tuple[str, ...] = ("fit", "fit_transform", "fit_predict")
_TEST_PATTERNS = ("test_*.py", "*_test.py", "conftest.py")


def _test_modules(root: Path) -> list[Path]:
    """The test modules under *root*, never entering ``.claude`` worktrees or other pruned trees (a full repo copy each)."""
    return [p for p in iter_files_pruned(root, (".py",)) if any(fnmatch.fnmatch(p.name, pat) for pat in _TEST_PATTERNS)]

PathLike = Union[str, Path]
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _is_main_guard(node: ast.AST) -> bool:
    """``if __name__ == "__main__":``."""
    return isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and isinstance(node.test.left, ast.Name) and node.test.left.id == "__name__"


def _import_time_nodes(tree: ast.Module) -> Iterator[ast.AST]:
    """Every node evaluated when the module is imported: module and class bodies, decorators and defaults, not bodies."""
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, _FUNCS):
            if not isinstance(node, ast.Lambda):
                stack.extend(node.decorator_list)
            stack.extend(node.args.defaults)
            stack.extend(d for d in node.args.kw_defaults if d is not None)
            continue
        if isinstance(node, ast.If) and _is_main_guard(node):
            stack.extend(node.orelse)
            continue
        yield node
        stack.extend(child_nodes(node))


def _callee(call: ast.Call, name_calls: bool) -> str:
    """The name a call is judged by: the method name, or with *name_calls* also a plain function name."""
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return call.func.id if name_calls and isinstance(call.func, ast.Name) else ""


def _trains(body: "list[ast.stmt]", heavy: frozenset[str], name_calls: bool) -> bool:
    """Whether running *body* makes a heavy call, looking through nested blocks but not into nested definitions."""
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, (*_FUNCS, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call) and _callee(node, name_calls) in heavy:
            return True
        stack.extend(child_nodes(node))
    return False


def _heavy_import_time_calls(tree: ast.Module, heavy: frozenset[str], name_calls: bool, follow_helpers: bool) -> Iterator[ast.Call]:
    defined = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))} if follow_helpers else {}
    trains: dict[str, bool] = {}
    for node in _import_time_nodes(tree):
        if not isinstance(node, ast.Call):
            continue
        if _callee(node, name_calls) in heavy:
            yield node
        elif isinstance(node.func, ast.Name) and node.func.id in defined:
            name = node.func.id
            if name not in trains:
                trains[name] = _trains(defined[name].body, heavy, name_calls)
            if trains[name]:
                yield node


def _file_findings(parsed: ParsedFile, heavy: frozenset[str], name_calls: bool, follow_helpers: bool) -> "list[Finding]":
    out: list[Finding] = []
    for call in _heavy_import_time_calls(parsed.tree, heavy, name_calls, follow_helpers):
        if has_marker(parsed.lines, WAIVER, *own_lines(call)):
            continue
        text = unparse_stable(call)[:120]
        out.append(
            Finding(
                parsed.rel,
                call.lineno,
                RULE,
                f"`{text}` runs when this test module is imported, so every shard that collects it pays for it; move it into a "
                f"fixture or the test body, or waive it with `# {WAIVER} <reason>`",
            )
        )
    return out


def _find_check(tests_root: PathLike, *, heavy_calls: Sequence[str] = DEFAULT_HEAVY_CALLS, name_calls: bool = False, follow_helpers: bool = False) -> FileCheck:
    root = Path(tests_root)
    heavy = frozenset(heavy_calls)
    out: list[Finding] = []
    return FileCheck(
        _test_modules(root),
        lambda parsed: out.extend(_file_findings(parsed, heavy, name_calls, follow_helpers)),
        lambda scan: sorted(out, key=lambda f: (f.path, f.line)),
        rel_root=root,
        min_files=0,
    )


def find_fit_at_test_module_import(
    tests_root: PathLike, *, heavy_calls: Sequence[str] = DEFAULT_HEAVY_CALLS, name_calls: bool = False, follow_helpers: bool = False
) -> list[Finding]:
    """Every import-time call to a name in *heavy_calls* in a test module under *tests_root* that is not waived.

    An unparsable test module is not reported here; :func:`assert_no_fit_at_test_module_import` fails on it."""
    check = _find_check(tests_root, heavy_calls=heavy_calls, name_calls=name_calls, follow_helpers=follow_helpers)
    found: list[Finding] = run_check(check)
    return found


def _assert_check(
    tests_root: PathLike,
    *,
    heavy_calls: Sequence[str] = DEFAULT_HEAVY_CALLS,
    min_files: int = 1,
    allow_unparsed: bool = False,
    name_calls: bool = False,
    follow_helpers: bool = False,
) -> FileCheck:
    check = _find_check(tests_root, heavy_calls=heavy_calls, name_calls=name_calls, follow_helpers=follow_helpers)
    finish = check.finish

    def verdict(scan: ScanResult) -> None:
        scan.assert_ok(allow_unparsed=allow_unparsed)
        found = finish(scan)
        if found:
            raise AssertionError(f"{len(found)} import-time fit call(s) in test modules:\n  " + "\n  ".join(f.render() for f in found))

    check.finish = verdict
    check.min_files = min_files
    return check


@checked_per_file(_assert_check)
def assert_no_fit_at_test_module_import(
    tests_root: PathLike,
    *,
    heavy_calls: Sequence[str] = DEFAULT_HEAVY_CALLS,
    min_files: int = 1,
    allow_unparsed: bool = False,
    name_calls: bool = False,
    follow_helpers: bool = False,
) -> None:
    """Fail on any import-time heavy call, on an unparsable test module, and on a tree with fewer than *min_files* test modules."""
    run_check(
        _assert_check(
            tests_root,
            heavy_calls=heavy_calls,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            name_calls=name_calls,
            follow_helpers=follow_helpers,
        )
    )
