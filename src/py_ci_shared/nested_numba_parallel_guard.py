"""A thread pool whose workers can reach a numba ``parallel=True`` / ``prange`` kernel must pass one process-wide guard.

numba's default threading layer (``workqueue``) is not safe to enter from several Python threads at once. Linux mostly tolerates it; macOS aborts the process with ``Fatal Python error: Aborted`` and
no Python traceback. mlframe's first three-OS CI run crashed 92 xdist workers that way (several pool threads stopped at one ``parallel=True`` call site), and 29 unguarded paths had to be taken to
0 by hand. The check lived only in mlframe's own meta tests; this is its shared form.

The scan is a name-based call graph over the corpus: a function that starts a pool is followed up to ``max_depth`` call hops (default 6: the crash that motivated the check was four hops from the pool,
and CI then found a fifth-hop path, so a depth fitted to the last known bug finds only that bug) through plain calls, functions handed to a call (``pool.map(work, xs)``, ``Thread(target=work)``, ``delayed(work)``) and the members of a module-level
``{"name": fn}`` dispatch table the function mentions. A call lexically inside ``with <guard>():`` is not followed (holding the guard around a call covers everything below it). Rules, by how the
pool starts:

* ``nested-parallel-via-executor``: ``ThreadPoolExecutor(...)`` / ``ThreadPool(...)``.
* ``nested-parallel-via-thread``: ``threading.Thread(...)``.
* ``nested-parallel-via-joblib``: ``joblib.Parallel(..., backend="threading")`` or ``prefer="threads"``.

A kernel is a function decorated with a call named ``njit``/``jit``/``vectorize``/``guvectorize``/``stencil`` carrying ``parallel=True``. The finding sits on the pool line and names the kernel and the hops.

Suppression: ``# parallel-guarded: <reason>`` on the pool line or the ``def`` line of the function that starts it (a one-worker watchdog whose caller blocks on the future cannot race; say so).

*allow* takes relative paths of modules whose pools cannot race (the consumer keeps the reason beside each).

Options for a consumer whose pools are written differently:

* ``joblib_any_backend``: every ``Parallel(...)`` call counts as a pool, also when the backend is a runtime value (a process backend refusing to nest inside a worker thread falls back to threads);
* ``fan_out_calls``: names of project wrappers around ``Parallel`` that count the same way;
* ``prefer_own_module``: a call to a name defined in the caller's own module follows only that definition, not same-named functions elsewhere;
* ``argument_callees=False``: of the bare names handed to a call, only those given to ``delayed(...)`` are followed, for code where local variable names collide with function names.

Limits: calls are matched by name, so a common method name defined in several modules can add a false path (at most two definitions per name are followed, as in the original check); a kernel called through
an attribute of an object the scan cannot see is missed. The guard's own implementation, and whether it is held at exactly the right call, are not judged.

Usage in a consumer's meta test::

    from py_ci_shared.nested_numba_parallel_guard import assert_nested_numba_parallel_guard

    def test_no_unguarded_nested_parallel():
        assert_nested_numba_parallel_guard("src", guard_name="parallel_kernel_entry", baseline_path="the consumer's own baseline file")
"""

from __future__ import annotations

import ast
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

from ._core.packed import LateDict
from ._core.node_index import nodes_of
from ._core import Baseline, Finding, ImportAliases
from ._core.markers import has_marker, own_lines
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._core.shared_helpers import name_bindings
from ._core.vocabulary import BENCHMARK_AND_LEGACY_DIRS, NUMBA_JIT_NAMES

__all__ = [
    "DEFAULT_GUARD",
    "MARKER",
    "RULE_EXECUTOR",
    "RULE_JOBLIB",
    "RULE_THREAD",
    "RULES",
    "assert_nested_numba_parallel_guard",
    "find_nested_numba_parallel_guard",
]

RULE_EXECUTOR = "nested-parallel-via-executor"
RULE_THREAD = "nested-parallel-via-thread"
RULE_JOBLIB = "nested-parallel-via-joblib"
RULES = (RULE_EXECUTOR, RULE_THREAD, RULE_JOBLIB)
DEFAULT_GUARD = "parallel_kernel_entry"
MARKER = "parallel-guarded:"
SKIP_DIRS = BENCHMARK_AND_LEGACY_DIRS | {"tests", "test"}
_JIT_NAMES = NUMBA_JIT_NAMES | {"vectorize", "guvectorize", "stencil"}
_EXECUTORS = frozenset({"ThreadPoolExecutor", "ThreadPool"})
_FOLLOWED_DEFINITIONS = 2


def _is_parallel_true(call: ast.Call) -> bool:
    return any(k.arg == "parallel" and isinstance(k.value, ast.Constant) and k.value.value is True for k in call.keywords)


def _is_kernel(fn: "ast.FunctionDef | ast.AsyncFunctionDef", aliases: ImportAliases) -> bool:
    return any(isinstance(d, ast.Call) and aliases.is_called(d, _JIT_NAMES) and _is_parallel_true(d) for d in fn.decorator_list)


def _is_guard(node: "ast.With | ast.AsyncWith", guard: str, aliases: ImportAliases) -> bool:
    return any(isinstance(i.context_expr, ast.Call) and aliases.is_called(i.context_expr, guard) for i in node.items)


def _guarded_calls(fn: ast.AST, guard: str, aliases: ImportAliases) -> "set[int]":
    """``id()`` of every call lexically inside a ``with <guard>():`` block of *fn*."""
    out: "set[int]" = set()
    for node in nodes_of(fn, ast.With, ast.AsyncWith):
        if not isinstance(node, (ast.With, ast.AsyncWith)):
            continue
        if _is_guard(node, guard, aliases):
            out.update(id(c) for c in nodes_of(node, ast.Call))
    return out


def _joblib_threads(call: ast.Call) -> bool:
    return any(
        isinstance(k.value, ast.Constant) and ((k.arg == "backend" and k.value.value == "threading") or (k.arg == "prefer" and k.value.value == "threads"))
        for k in call.keywords
    )


def _pool_rule(call: ast.Call, aliases: ImportAliases, any_backend: bool = False, fan_out: "frozenset[str]" = frozenset()) -> Optional[str]:
    names = aliases.called_names(call)
    if not _EXECUTORS.isdisjoint(names):
        return RULE_EXECUTOR
    if "Thread" in names:
        return RULE_THREAD
    if not fan_out.isdisjoint(names):
        return RULE_JOBLIB
    return RULE_JOBLIB if "Parallel" in names and (any_backend or _joblib_threads(call)) else None


def _callees(calls: "list[ast.Call]", guarded: "set[int]", aliases: ImportAliases, argument_callees: bool = True) -> "set[str]":
    """Names called by *calls* outside the guard, plus bare names handed to any call (`pool.map(work, xs)`, `Thread(target=work)`, `delayed(work)`): a pool worker calls them."""
    out = {name for c in calls if id(c) not in guarded for name in aliases.defined_names(c)}
    for c in calls:
        if not argument_callees and not aliases.is_called(c, "delayed"):
            continue
        out |= {name for value in (*c.args, *(k.value for k in c.keywords)) if isinstance(value, ast.Name) for name in aliases.defined_names(value)}
    return out


def _dispatch_tables(tree: ast.AST) -> "dict[str, set[str]]":
    """``{table: function names it holds}`` for ``NAME = {"key": fn, ...}`` literals: a lookup then a call hides the callee from a plain call graph."""
    tables: "dict[str, set[str]]" = {}
    for name, value in name_bindings(tree):
        members = {v.id for v in value.values if isinstance(v, ast.Name)} if isinstance(value, ast.Dict) else set()
        if members:
            tables.setdefault(name, set()).update(members)
    return tables


@dataclass
class _Graph:
    guard: str
    any_backend: bool = False
    fan_out: "frozenset[str]" = frozenset()
    own_module_first: bool = False
    argument_callees: bool = True
    kernels: "set[str]" = field(default_factory=set)
    calls: "LateDict[tuple[str, str], set[str]]" = field(default_factory=LateDict)
    where: "dict[str, list[str]]" = field(default_factory=dict)
    pools: "list[tuple[str, str, int, str]]" = field(default_factory=list)

    def add_function(
        self, rel: str, fn: "ast.FunctionDef | ast.AsyncFunctionDef", tables: "dict[str, set[str]]", lines: "list[str]", aliases: ImportAliases, guards: bool, pools: bool
    ) -> None:
        """*guards*: whether the module has a guard block at all; *pools*: whether it names anything that starts a pool."""
        self.where.setdefault(fn.name, []).append(rel)
        calls = [node for node in nodes_of(fn, ast.Call) if isinstance(node, ast.Call)]
        guarded = _guarded_calls(fn, self.guard, aliases) if guards else set()
        edges = _callees(calls, guarded, aliases, self.argument_callees)
        if tables and not guarded:
            mentioned = {n.id for n in nodes_of(fn, ast.Name) if isinstance(n, ast.Name)}
            for table, members in tables.items():
                if table in mentioned:
                    edges |= members
        self.calls[(rel, fn.name)] = edges
        if _is_kernel(fn, aliases):
            self.kernels.add(fn.name)
        for call in calls if pools else ():
            rule = _pool_rule(call, aliases, self.any_backend, self.fan_out)
            if rule is not None and not any(has_marker(lines, MARKER, *own_lines(n)) for n in (call, fn)):
                self.pools.append((rel, fn.name, call.lineno, rule))

    def reachable(self, rel: str, name: str, depth: int) -> "dict[str, str]":
        """``{kernel: hop trail}`` of every kernel an unguarded path from this function reaches within *depth* hops."""
        found: "dict[str, str]" = {}
        # a node is skipped only when it was already expanded with at least this much depth left: first reached through a long chain, it must be expanded again from a shorter one
        seen: "dict[tuple[str, str], int]" = {}
        stack: "list[tuple[str, str, int, tuple[str, ...]]]" = [(rel, name, depth, (name,))]
        while stack:
            r, f, left, trail = stack.pop()
            if left == 0 or seen.get((r, f), 0) >= left:
                continue
            seen[(r, f)] = left
            for callee in sorted(self.calls.get((r, f), ())):
                if callee in self.kernels:
                    found.setdefault(callee, " -> ".join((*trail, callee)))
                modules = self.where.get(callee, [])
                followed = [r] if self.own_module_first and r in modules else modules[:_FOLLOWED_DEFINITIONS]
                for other in followed:
                    stack.append((other, callee, left - 1, (*trail, callee)))
        return found


def _add_module(graph: _Graph, parsed: ParsedFile, skip_dirs: "frozenset[str]") -> None:
    if skip_dirs & set(parsed.rel.split("/")):
        return
    tables = _dispatch_tables(parsed.tree)
    lines, aliases = parsed.lines, ImportAliases.from_tree(parsed.tree)
    guards = any(_is_guard(node, graph.guard, aliases) for node in nodes_of(parsed.tree, ast.With, ast.AsyncWith))
    pools = not parsed.words.isdisjoint(_EXECUTORS | {"Thread", "Parallel"} | graph.fan_out)
    for node in nodes_of(parsed.tree, ast.FunctionDef, ast.AsyncFunctionDef):
        graph.add_function(parsed.rel, node, tables, lines, aliases, guards, pools)


def _path_findings(graph: _Graph, max_depth: int, allow: "frozenset[str]") -> "list[Finding]":
    out: "list[Finding]" = []
    for rel, fname, line, rule in graph.pools:
        if rel in allow:
            continue
        for kernel, trail in sorted(graph.reachable(rel, fname, max_depth).items()):
            out.append(
                Finding(
                    rel,
                    line,
                    rule,
                    f"`{fname}` starts a thread pool and reaches the parallel=True kernel `{kernel}` ({trail}) without `with {graph.guard}():`; two threads in one prange region abort the process on macOS",
                )
            )
    return sorted(out, key=lambda f: (f.path, f.line, f.rule, f.message))


def _find_check(
    root: Union[str, Path],
    *,
    guard_name: str = DEFAULT_GUARD,
    max_depth: int = 6,
    skip_dirs: "frozenset[str]" = SKIP_DIRS,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    allow: "Collection[str]" = (),
    joblib_any_backend: bool = False,
    fan_out_calls: "Collection[str]" = (),
    prefer_own_module: bool = False,
    argument_callees: bool = True,
) -> FileCheck:
    graph = _Graph(guard_name, joblib_any_backend, frozenset(fan_out_calls), prefer_own_module, argument_callees)
    skipped, allowed = frozenset(skip_dirs), frozenset(allow)

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return _path_findings(graph, max_depth, allowed)

    return FileCheck(root, lambda parsed: _add_module(graph, parsed, skipped), finish, min_files=min_files, use_git=use_git)


def find_nested_numba_parallel_guard(
    root: Union[str, Path],
    *,
    guard_name: str = DEFAULT_GUARD,
    max_depth: int = 6,
    skip_dirs: "frozenset[str]" = SKIP_DIRS,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    allow: "Collection[str]" = (),
    joblib_any_backend: bool = False,
    fan_out_calls: "Collection[str]" = (),
    prefer_own_module: bool = False,
    argument_callees: bool = True,
) -> "list[Finding]":
    """Every thread-pool start under *root* with an unguarded path to a ``parallel=True`` kernel, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code
    must not pass it.
    """
    found: "list[Finding]" = run_check(
        _find_check(
            root,
            guard_name=guard_name,
            max_depth=max_depth,
            skip_dirs=skip_dirs,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
            allow=allow,
            joblib_any_backend=joblib_any_backend,
            fan_out_calls=fan_out_calls,
            prefer_own_module=prefer_own_module,
            argument_callees=argument_callees,
        )
    )
    return found


def _assert_check(
    root: Union[str, Path],
    *,
    guard_name: str = DEFAULT_GUARD,
    max_depth: int = 6,
    skip_dirs: "frozenset[str]" = SKIP_DIRS,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    allow: "Collection[str]" = (),
    joblib_any_backend: bool = False,
    fan_out_calls: "Collection[str]" = (),
    prefer_own_module: bool = False,
    argument_callees: bool = True,
) -> FileCheck:
    def report(found: "list[Finding]") -> None:
        guidance = f"hold `with {guard_name}():` around the kernel call (preferably at the shared dispatcher), or mark the pool `# parallel-guarded: <reason>`"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="nested_numba_parallel_guard", refresh_command="PY_CI_SHARED_REFRESH=nested_numba_parallel_guard")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} unguarded pool-to-parallel-kernel path(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    check = _find_check(
        root,
        guard_name=guard_name,
        max_depth=max_depth,
        skip_dirs=skip_dirs,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
        allow=allow,
        joblib_any_backend=joblib_any_backend,
        fan_out_calls=fan_out_calls,
        prefer_own_module=prefer_own_module,
        argument_callees=argument_callees,
    )
    return check.then(report)


@checked_per_file(_assert_check)
def assert_nested_numba_parallel_guard(
    root: Union[str, Path],
    *,
    guard_name: str = DEFAULT_GUARD,
    max_depth: int = 6,
    skip_dirs: "frozenset[str]" = SKIP_DIRS,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    allow: "Collection[str]" = (),
    joblib_any_backend: bool = False,
    fan_out_calls: "Collection[str]" = (),
    prefer_own_module: bool = False,
    argument_callees: bool = True,
) -> None:
    """Fail on any unguarded pool-to-kernel path, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(
        _assert_check(
            root,
            guard_name=guard_name,
            max_depth=max_depth,
            skip_dirs=skip_dirs,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
            allow=allow,
            joblib_any_backend=joblib_any_backend,
            fan_out_calls=fan_out_calls,
            prefer_own_module=prefer_own_module,
            argument_callees=argument_callees,
        )
    )
