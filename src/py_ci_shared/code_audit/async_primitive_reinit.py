"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from .._core.shared_helpers import bindings, name_bindings
from ._base import (
    _rel,
    _DEFAULT_EXCLUDE_DIRS,
    Finding,
    each_py_file,
    _line_text,
    _read_src_lines,
    _safe_parse,
    _words,
    child_nodes,
    is_cached,
    module_level_names,
    walk_nodes,
)

__all__ = ["DEFAULT_PRIMITIVE_NAMES", "scan_async_primitive_reinit_per_call"]

# asyncio coordination primitives whose whole purpose is being SHARED across
# concurrent callers -- one created fresh per call is a private, useless copy.
DEFAULT_PRIMITIVE_NAMES: frozenset[str] = frozenset({"Lock", "Event", "Semaphore", "BoundedSemaphore", "Condition"})


def _asyncio_bindings(tree: ast.Module, primitive_names: frozenset[str]) -> tuple[frozenset[str], frozenset[str]]:
    """(module aliases, directly-bound primitive names) for ``asyncio`` in this file.

    ``import asyncio as aio`` binds the module under another name, and ``from asyncio import Lock``
    binds the constructor with no module qualifier at all -- both spell the very construction this
    scanner exists to find, so neither may be invisible to the matcher.
    """
    aliases: set[str] = set()
    direct: set[str] = set()
    for node in nodes_of(tree, ast.Import, ast.ImportFrom):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "asyncio":
                    aliases.add(alias.asname if alias.asname is not None else "asyncio")
        elif isinstance(node, ast.ImportFrom) and node.module == "asyncio" and not node.level:
            for alias in node.names:
                if alias.name in primitive_names:
                    direct.add(alias.asname or alias.name)
    aliases.add("asyncio")
    return frozenset(aliases), frozenset(direct)


def _is_asyncio_primitive_call(
    node: ast.AST,
    primitive_names: frozenset[str],
    module_aliases: frozenset[str] = frozenset({"asyncio"}),
    direct_names: frozenset[str] = frozenset(),
) -> bool:
    """True if ``node`` is a call shaped like ``asyncio.Lock()`` / ``aio.Semaphore(n)`` / a bare
    ``Lock()`` where ``Lock`` was imported from ``asyncio``."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr in primitive_names and isinstance(func.value, ast.Name) and func.value.id in module_aliases
    return isinstance(func, ast.Name) and func.id in direct_names


def _is_persistent_target(
    target: ast.expr,
    global_names: frozenset[str],
    module_names: frozenset[str] = frozenset(),
    *,
    via_subscript: bool = False,
) -> bool:
    """True for an assignment target that persists PAST the current function
    call -- an object attribute (``self._lock``, ``cls.sem``), a subscript
    into one (``instance.__dict__[self._name]``, a lazy-descriptor memoization
    pattern; ``self._cache[key]``), or a bare Name declared ``global`` in this
    function (the ``global _sem; if _sem is None: _sem = asyncio.Lock()``
    lazy-module-singleton idiom -- the module-level binding is exactly the
    safe "one shared instance" case, not a fresh-per-call local). A subscript
    into a plain function-LOCAL Name (``local_dict[key] = ...`` where
    ``local_dict`` is itself function-scoped) is NOT persistent and stays
    unflagged-by-this-exemption; a subscript into a MODULE-level container
    is, because such a container is shared by every caller."""
    if isinstance(target, ast.Attribute):
        return True
    if isinstance(target, (ast.Tuple, ast.List)):
        # `self.a, self.b = asyncio.Lock(), asyncio.Event()` persists both halves.
        return bool(target.elts) and all(_is_persistent_target(el, global_names, module_names, via_subscript=via_subscript) for el in target.elts)
    if isinstance(target, ast.Subscript):
        return _is_persistent_target(target.value, global_names, module_names, via_subscript=True)
    if isinstance(target, ast.Name):
        # A module-level container mutated in place (`_inflight[key] = asyncio.Event()`,
        # the single-flight/per-key coordination idiom) needs no `global` declaration,
        # because rebinding never happens -- only subscript assignment. Such a primitive
        # is published into shared state for other callers to find, which is the exact
        # OPPOSITE of the private-per-call copy this scanner exists to catch.
        if target.id in global_names:
            return True
        # Only for in-place mutation of an existing container, never for a bare
        # rebinding: a LOCAL named the same as a module-level global shadows it,
        # so `sem = asyncio.Semaphore()` must stay flagged even if some module
        # attribute happens to share the name.
        return via_subscript and target.id in module_names
    return False


def _module_backed_local_names(func: ast.AST, module_names: frozenset[str]) -> frozenset[str]:
    """Local names bound to an entry of a module-level container: ``locks = _CACHE.setdefault(loop, {})``,
    ``entry = _CACHE.get(key)``, ``entry = _CACHE[key]``. Storing into such a local (``locks[name] = lock``) writes
    the shared cache, so it is a persistent target exactly as a direct write to the module container is.
    A local bound to a fresh literal or constructor is not module-backed and stays private to the call."""
    if not module_names:
        return frozenset()
    names: set[str] = set()
    for name, value in name_bindings(func):
        root: ast.AST = value
        while isinstance(root, (ast.Call, ast.Attribute, ast.Subscript)):
            root = root.func if isinstance(root, ast.Call) else root.value
        if isinstance(root, ast.Name) and root.id in module_names and not isinstance(value, ast.Name):
            names.add(name)
    return frozenset(names)


def _held_calls(value: ast.AST) -> "set[ast.AST]":
    """*value* and every call written inside it: ``lock or asyncio.Lock()``, a dict or a list of primitives. A ``lambda`` builds a new one on each call."""
    held: set[ast.AST] = set()
    todo = [value]
    while todo:
        node = todo.pop()
        if isinstance(node, ast.Lambda):
            continue
        if isinstance(node, ast.Call):
            held.add(node)
        todo.extend(child_nodes(node))
    return held


def _waited_on_at_once(func: ast.AST) -> "set[ast.AST]":
    """The primitives of a statement ``await asyncio.Event().wait()``: the idiom for waiting until cancelled, which nobody else is meant to reach."""
    found: set[ast.AST] = set()
    for node in nodes_of(func, ast.Expr):
        if not isinstance(node, ast.Expr):
            continue
        value = node.value.value if isinstance(node.value, ast.Await) else node.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "wait":
            found.add(value.func.value)
    # The same through a name that nothing else reads: nobody can set such an event.
    names = [node.id for node in nodes_of(func, ast.Name) if isinstance(node, ast.Name)]
    waited = {node.id for node in found if isinstance(node, ast.Name) and names.count(node.id) == 2}
    return found.union(value for name, value in name_bindings(func) if name in waited)


def _attribute_assigned_primitive_calls(func: ast.AST, module_names: frozenset[str] = frozenset()) -> set[ast.AST]:
    """Primitive-constructor call nodes that eventually reach a persistent
    target (see ``_is_persistent_target``) ANYWHERE inside ``func`` --
    either directly (``self._lock = asyncio.Lock()``, ``global _sem; _sem =
    asyncio.Lock()``) or via one level of local-variable indirection
    (``value = asyncio.Semaphore(...); ...; instance.__dict__[key] =
    value``, the lazy-descriptor memoization shape). Such an assignment
    persists past the current call, exactly the safe "create once, share"
    pattern (``__init__``, a lazy-descriptor's ``__get__``, or a
    global-declared module-level lazy singleton), so these are never
    flagged regardless of which method they appear in."""
    global_names = frozenset(name for node in nodes_of(func, ast.Global) for name in node.names)
    module_backed = _module_backed_local_names(func, module_names)
    module_names = module_names | module_backed
    direct: set[ast.AST] = set()
    local_var_of_call: dict[str, ast.AST] = {}
    persisted_var_names: set[str] = set()
    for target, value in bindings(func):
        if _is_persistent_target(target, global_names, module_names):
            direct.update(_held_calls(value))
            if isinstance(value, ast.Name):
                persisted_var_names.add(value.id)
        if isinstance(target, ast.Name):
            local_var_of_call[target.id] = value
    aliased = {local_var_of_call[name] for name in persisted_var_names if name in local_var_of_call}
    return direct.union(*map(_held_calls, aliased))


def _fanout_limiter_calls(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    nested_defs: set[ast.FunctionDef | ast.AsyncFunctionDef],
) -> set[ast.AST]:
    """Primitive-constructor calls assigned to a local that a closure defined in
    the SAME invocation then reads -- the bounded-fan-out idiom::

        sem = asyncio.Semaphore(limit)

        async def _run(factory):
            async with sem:
                return await factory()

        return await asyncio.gather(*[_run(f) for f in factories])

    Here the primitive is meant to bound the tasks THIS call spawns, not to
    coordinate separate callers, so a fresh instance per call is correct and
    deliberate. Cross-caller coordination through a closure-captured local is
    not expressible anyway -- each call builds its own closures too -- so this
    exemption cannot mask a genuine shared-primitive bug.
    """
    closure_reads = {n.id for nested in nested_defs for n in nodes_of(nested, ast.Name) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    # Same idiom, written with a helper instead of a closure:
    #     sem = asyncio.Semaphore(n); await _run_pipeline_for(session, sem, ...)
    # The primitive is created here and handed to the work THIS call starts.
    # Tradeoff, stated plainly: a primitive created per call and passed into a
    # function that stores it somewhere shared would also be exempted. That
    # shape is rare and, unlike fan-out, is not expressible as a local idiom --
    # a genuinely shared primitive is built at module or instance scope, not
    # constructed fresh at each call site and handed off. Everything that uses
    # the primitive DIRECTLY in this body (`async with sem:`) stays flagged.
    handed_off = [arg for node in nodes_of(func, ast.Call) if isinstance(node, ast.Call) for arg in [*node.args, *(kw.value for kw in node.keywords)]]
    consumed_elsewhere = closure_reads | {arg.id for arg in handed_off if isinstance(arg, ast.Name)}
    built_in_place = {arg for arg in handed_off if isinstance(arg, ast.Call)}  # helper(session, asyncio.Semaphore(4))
    return built_in_place.union(*(_held_calls(value) for name, value in name_bindings(func) if name in consumed_elsewhere))


def _private_to_one_call(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    module_names: frozenset[str],
    spellings: "tuple[frozenset[str], frozenset[str], frozenset[str]]",
) -> Iterator[ast.Call]:
    """The primitive constructions of *func*'s own body that no other caller can reach; *spellings* are those of :func:`_is_asyncio_primitive_call`."""
    if not any(_is_asyncio_primitive_call(node, *spellings) for node in nodes_of(func, ast.Call)):
        return  # all that follows only excuses a construction, and most functions have none
    # Only the function's OWN body -- a nested def's primitive calls are
    # reported when THAT nested def is visited on its own turn of the
    # outer walk, so don't double-report by walking into it here.
    nested_defs = {n for n in nodes_of(func, ast.FunctionDef, ast.AsyncFunctionDef) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n is not func}
    attr_assigned = _attribute_assigned_primitive_calls(func, module_names)
    fanout_exempt = _fanout_limiter_calls(func, nested_defs) | _waited_on_at_once(func)
    # A default argument is evaluated ONCE, at `def` time, so such a primitive IS shared by
    # every call -- the opposite of this scanner's defect, and its advice would break it.
    default_nodes = {id(sub) for default in [*func.args.defaults, *func.args.kw_defaults] if default is not None for sub in walk_nodes(default)}
    # Precomputed ONCE per function: `node in walk(nested)` inside the node loop re-walked
    # every nested def from scratch for every node of the enclosing function, which is
    # quadratic in function size -- worst on exactly the large async orchestration functions
    # this scanner exists to audit. 3.80 s -> 2.30 s over src/pyutilz, identical findings.
    nested_node_ids = {id(n) for nested in nested_defs for n in walk_nodes(nested)}
    for node in walk_nodes(func):
        if id(node) in nested_node_ids or id(node) in default_nodes:
            continue
        if not isinstance(node, ast.Call) or not _is_asyncio_primitive_call(node, *spellings):
            continue
        if node not in attr_assigned and node not in fanout_exempt:
            yield node


def scan_async_primitive_reinit_per_call(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
    primitive_names: frozenset[str] = DEFAULT_PRIMITIVE_NAMES,
) -> list[Finding]:
    """Find ``asyncio.Lock()``/``Event()``/``Semaphore()``/``Condition()``
    instantiated INSIDE a function or method body, rather than at module or
    class scope.

    These primitives exist specifically to coordinate MULTIPLE concurrent
    callers -- a fresh instance created on every call of the function gives
    each invocation its own private, unshared copy. Callers still run
    concurrently and still "wait" on their own primitive, so nothing crashes
    and no exception is raised; the coordination semantics (mutual exclusion,
    wait-for-signal, bounded concurrency) simply never engage. This is the
    kind of bug that ships and passes tests run one-at-a-time, then silently
    fails to gate anything the moment two callers overlap in production.

    The fix is to create the primitive once at module scope, as a class
    attribute set in ``__init__``, or via a module-level ``functools.cache``
    /``lru_cache``-wrapped factory -- anywhere that guarantees every caller
    gets the SAME object.

    Three shapes are deliberately NOT flagged, because in each the primitive
    is either shared on purpose or scoped to the fan-out it exists to bound:
    assignment to a persistent target (``self._lock``, a ``global``-declared
    module singleton), publication into a MODULE-level container
    (``_inflight[key] = asyncio.Event()`` -- the single-flight idiom), and a
    local consumed by work this same call starts -- captured by a closure, or
    handed to a helper as an argument (the bounded-gather idiom; see
    ``_fanout_limiter_calls``).

    Otherwise deliberately narrow: only flags the primitive-constructor call
    appearing directly inside a ``def``/``async def`` body (as an assignment target,
    a default-arg expression, or a bare expression) -- it does not attempt
    to determine whether the enclosing function is actually ever called
    concurrently, since that requires call-graph analysis this scanner
    doesn't do. A function-scoped primitive is a smell whether or not this
    scanner can prove the specific call site is dangerous.

    Severity: P1 (silent coordination no-op under concurrency, not an
    immediate crash -- surfaces only under load).
    """
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None or "asyncio" not in _words(py, tree):
            return
        module_aliases, direct_names = _asyncio_bindings(tree, primitive_names)
        if not any(_is_asyncio_primitive_call(node, primitive_names, module_aliases, direct_names) for node in nodes_of(tree, ast.Call)):
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        module_names = module_level_names(tree)
        aliases = ImportAliases.from_tree(tree)

        for func in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
            if is_cached(func, aliases):
                continue  # one object for every caller: the cached factory that the message asks for
            for node in _private_to_one_call(func, module_names, (primitive_names, module_aliases, direct_names)):
                callee = node.func
                primitive = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "?")
                findings.append(
                    Finding(
                        check="async_primitive_reinit_per_call",
                        severity="P1",
                        file=rel,
                        line=node.lineno,
                        snippet=_line_text(src_lines, node.lineno),
                        detail=(
                            f"asyncio.{primitive}() created inside {func.name}()'s body -- every call gets its "
                            "own private instance, so concurrent callers never actually coordinate through it. Create "
                            "the primitive once (module scope, an __init__-set instance attribute, or a cached "
                            "factory) so every caller shares the SAME object."
                        ),
                    )
                )

    each_py_file(root, exclude_dirs, visit)
    return findings
