"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs.

Shared-gate counterpart: py_ci_shared.pickle_state_completeness judges a live resource assigned OUTSIDE
__init__ and a copy-form __getstate__ that forgets a cache. This scanner also reports a lock, event or
process handle created in __init__ of a class with no __getstate__, so it stays.
"""
from __future__ import annotations

import ast
from pathlib import Path

from .._core.aliases import ImportAliases
from .._core.shared_helpers import assigned
from ._base import walk_tree, Finding, _DEFAULT_EXCLUDE_DIRS, _iter_py_files, _line_text, _read_src_lines, _safe_parse, is_line_exempt
from .._core.vocabulary import OPEN_SPELLINGS

__all__ = ["scan_unpicklable_resource_state"]

# --- unpicklable live-resource state without __getstate__ ----------------

# Constructor calls that produce a live, process-bound, unpicklable object when assigned to
# ``self.<attr>``. Matched on the last name of what the call resolves to, so ``threading.Lock()``, a bare
# ``Lock()`` and the ``L()`` of ``from threading import Lock as L`` are all caught.
_UNPICKLABLE_CTORS = frozenset({
    "Lock", "RLock", "BoundedSemaphore",
    "Thread", "Process", "SimpleQueue", "JoinableQueue",
    "Popen",
})

# Names that ALSO name ordinary picklable domain objects -- `catboost.Pool(X, y)` is the obvious
# one in this codebase's ML domain, and a domain `Event`/`Queue`/`Condition` dataclass is routine.
# These need a known concurrency module (by the import they come from), the same discipline
# `_UNPICKLABLE_DOTTED_CTORS` already applies to the ambiguous `Stream`/`Event` spellings.
_AMBIGUOUS_CTORS = frozenset({"Pool", "Queue", "Event", "Condition", "Barrier", "Semaphore"})
_RESOURCE_MODULES = frozenset({"threading", "multiprocessing", "asyncio", "subprocess", "queue", "mp"})

# Attribute-access chains (e.g. ``torch.cuda.Stream()``) whose LAST component alone is ambiguous
# (``Stream`` could be anything) -- matched by the fully dotted call name instead.
_UNPICKLABLE_DOTTED_CTORS = frozenset({
    "torch.cuda.Stream",
    "torch.cuda.Event",
    "cuda.Stream",
})

# Builtin ``open(...)`` calls assigned to ``self.<attr>`` are the same "live resource held past
# construction" shape -- a file handle can't survive pickling either, whichever module opens it.
_OPENERS = OPEN_SPELLINGS | {"gzip.open", "bz2.open", "lzma.open"}


def _is_unpicklable_ctor_call(call: ast.Call, aliases: ImportAliases) -> bool:
    """True if ``call`` constructs a live, process-bound resource (lock, thread, open file, CUDA
    stream/event) that can't survive a plain pickle round-trip."""
    dotted = aliases.qualified_name(call)
    if not dotted:
        return False
    module, _, name = dotted.rpartition(".")
    if name in _AMBIGUOUS_CTORS and module.split(".")[0] in _RESOURCE_MODULES:
        return True
    return name in _UNPICKLABLE_CTORS or dotted in _UNPICKLABLE_DOTTED_CTORS or dotted in _OPENERS


def _self_attr_target(target: ast.AST) -> "str | None":
    """Return ``attr`` if ``target`` is ``self.<attr>`` (an ``ast.Attribute`` whose value is the
    ``self`` Name), else None. Only the conventional first-parameter name ``self`` is matched --
    a differently-named instance parameter is out of scope for this heuristic scanner."""
    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
        return target.attr
    return None


def _find_unpicklable_self_assignments(init_body: list[ast.stmt], aliases: ImportAliases) -> list[tuple[str, ast.stmt]]:
    """Walk an ``__init__`` body for ``self.<attr> = <unpicklable ctor call>`` assignments (top-level
    assignments only -- doesn't descend into nested function/lambda scopes, matching this
    scanner's other heuristics' conservative-false-negative bias). Returns ``[(attr, node), ...]``."""
    hits: list[tuple[str, ast.stmt]] = []
    for stmt in init_body:
        for target, value in assigned(stmt):
            attr = _self_attr_target(target)
            if attr is not None and isinstance(value, ast.Call) and _is_unpicklable_ctor_call(value, aliases):
                hits.append((attr, stmt))
    return hits


def _class_defines_getstate(class_node: ast.ClassDef) -> bool:
    """True if ``class_node`` (only -- not its base classes, which this static scanner can't
    resolve across module boundaries) defines ``__getstate__``."""
    return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "__getstate__" for n in class_node.body)


def scan_unpicklable_resource_state(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find classes whose ``__init__`` assigns a live, process-bound, unpicklable resource
    (``threading.Lock``/``RLock``/``Event``/etc., a ``Thread``/``Process``/``Pool``, an ``open()``
    file handle, or a CUDA stream/event) directly to ``self.<attr>`` with no ``__getstate__``
    defined on the class to drop it before a pickle round-trip.

    A plain ``pickle.dumps(instance)`` on such a class raises ``TypeError: cannot pickle
    '_thread.lock' object`` (or the CUDA/file-handle equivalent) the moment anything upstream
    tries to cache, checkpoint, or ship the instance across a process boundary -- often long after
    the class was written, when a caller neither knows nor should need to know about the internal
    lock. The fix is ``__getstate__``/``__setstate__`` dropping/recreating the live attribute
    (see e.g. mlframe's ``FeatureCache`` and ``training/neural/ranker.py``'s trainer_/CUDA-tensor
    exclusion for the established pattern this scanner generalizes).

    False-negative-biased by design (matches this package's other heuristic scanners): does not
    resolve inherited ``__getstate__`` across module boundaries, does not follow attribute
    assignment outside ``__init__``, and only recognizes the constructor-call shapes listed above
    -- a class assigning an unpicklable resource via a differently-named factory function is not
    flagged. Severity P2: real but usually latent until something actually pickles the instance.
    """
    findings: list[Finding] = []
    for py in _iter_py_files(root, exclude_dirs):
        tree = _safe_parse(py)
        if tree is None:
            continue
        src_lines = _read_src_lines(py)
        rel = py.relative_to(root).as_posix()
        aliases = ImportAliases.from_tree(tree)
        for node in walk_tree(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            init_fn = next(
                (n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "__init__"),
                None,
            )
            if init_fn is None:
                continue
            hits = _find_unpicklable_self_assignments(init_fn.body, aliases)
            if not hits:
                continue
            if _class_defines_getstate(node):
                continue
            for attr, assign_node in hits:
                if is_line_exempt(src_lines, assign_node.lineno, "unpicklable_resource_state"):
                    continue
                findings.append(Finding(
                    check="unpicklable_resource_state",
                    severity="P2",
                    file=rel,
                    line=assign_node.lineno,
                    snippet=_line_text(src_lines, assign_node.lineno),
                    detail=(
                        f"class {node.name!r} assigns self.{attr} from an unpicklable live resource "
                        f"constructor with no __getstate__ defined on the class; pickle.dumps(instance) "
                        f"will raise TypeError the first time anything caches/ships this instance."
                    ),
                ))
    return findings
