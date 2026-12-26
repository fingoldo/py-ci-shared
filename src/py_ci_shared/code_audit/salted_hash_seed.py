"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import unicodedata
from collections import Counter
from pathlib import Path

from .._core.aliases import ImportAliases
from .._core.node_index import nodes_of
from .._core.node_index import walk as walk_nodes
from .._core.scopes import Scope, function_param_names, iter_scopes
from .._core.shared_helpers import ASSIGNMENTS, assigned, assigned_names, final_name, target_parts
from ._base import Finding, _DEFAULT_EXCLUDE_DIRS, _line_text, _read_src_lines, _walk_py_files, is_line_exempt
from .._core.vocabulary import SEED_KEYWORDS
from .._core.perfile import FileCheck, checked_per_file, run_check
from .._core.scan import ParsedFile, ScanResult

__all__ = ["scan_salted_hash_seeds"]

# --- the builtin hash() feeding a random seed ---------------------------------------------------------
#
# ``hash(str)`` is salted per process (PYTHONHASHSEED), so a seed derived from it changes on every run: the benchmark
# that "reproduces" a result reproduces it only inside one interpreter (mlframe audit 01-F2, 40-F12). ``zlib.crc32`` or
# ``hashlib`` is the stable substitute. The scanner cannot tell a str from an int argument, and ``hash(int)`` is stable,
# so it reports every ``hash(...)`` that feeds a seed. Exempt a genuinely integer-only use with a reasoned marker:
# ``# audit-exempt: salted_hash_seed -- <reason of 20+ chars>``.

_SEED_CALLEES = frozenset(
    {"default_rng", "RandomState", "seed", "manual_seed", "SeedSequence", "Random", "PCG64", "PCG64DXSM", "MT19937", "Philox", "SFC64", "PRNGKey"}
)
_SEED_KEYWORDS = SEED_KEYWORDS
_CHECK = "salted_hash_seed"


def _seeds(call: ast.Call, aliases: ImportAliases) -> bool:
    """Whether the callee takes a seed, by the name it is called with or, for ``from random import seed as sd``, by the name it was imported under."""
    resolved = (aliases.qualified_name(call.func) or "").rsplit(".", 1)[-1]
    return resolved in _SEED_CALLEES or final_name(call.func) in _SEED_CALLEES


def _has_builtin_hash(node: ast.AST, salted: frozenset[str] = frozenset()) -> bool:
    """True when ``hash(...)`` (the builtin, by bare name) is called anywhere inside *node*, or one of the *salted* names is read there."""
    nodes = list(walk_nodes(node))
    if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "hash" for n in nodes):
        return True
    return bool(salted) and any(isinstance(n, ast.Name) and n.id in salted for n in nodes)


def _salted_names(scope: Scope) -> frozenset[str]:
    """The names that *scope* binds once, to a value with a ``hash(...)`` in it. One hop; a ``seed``-named target is reported itself."""
    pairs = [pair for n in scope.nodes if isinstance(n, ASSIGNMENTS) for pair in assigned_names(n)]
    names = {name for name, value in pairs if "seed" not in name.lower() and _has_builtin_hash(value)}
    if not names:
        return frozenset()
    bound = Counter(n.id for n in scope.nodes if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load))
    parameters = function_param_names(scope.node) if scope.node is not None else set()
    return frozenset(name for name in names - parameters if bound[name] == 1)


def _names_a_seed(target: ast.expr) -> bool:
    """Whether an assignment target, or a part of the tuple it is, is a name or an attribute with ``seed`` in it."""
    return any("seed" in (final_name(part) or "").lower() for part in target_parts(target))


def _feeds_seed(node: ast.AST, aliases: ImportAliases, salted: frozenset[str]) -> bool:
    """True when *node* is a seed-consuming call or a seed assignment whose value calls the builtin ``hash`` or reads one of the *salted* names."""
    if isinstance(node, ast.Call):
        if any(_has_builtin_hash(arg, salted) for arg in (*node.args, *(kw.value for kw in node.keywords))) and _seeds(node, aliases):
            return True
        return any(kw.arg in _SEED_KEYWORDS and _has_builtin_hash(kw.value, salted) for kw in node.keywords)
    return any(_names_a_seed(target) and _has_builtin_hash(value, salted) for target, value in assigned(node))


def _seed_lines(tree: ast.Module) -> list[int]:
    """The lines on which a ``hash(...)`` feeds a seed, each once, in order."""
    aliases = ImportAliases.from_tree(tree)
    salted_in = {id(node): names for scope in iter_scopes(tree) for names in (_salted_names(scope),) if names for node in scope.nodes}
    nodes = nodes_of(tree, ast.Call, *ASSIGNMENTS)
    return sorted({node.lineno for node in nodes if _feeds_seed(node, aliases, salted_in.get(id(node), frozenset()))})


def _salted_check(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> FileCheck:
    order = {path: number for number, path in enumerate(_walk_py_files(root, exclude_dirs))}
    found: "list[tuple[int, list[Finding]]]" = []

    def visit(parsed: ParsedFile) -> None:
        py = parsed.path
        src_lines = _read_src_lines(py)
        if not any("hash" in (line if line.isascii() else unicodedata.normalize("NFKC", line)) for line in src_lines):
            return  # no call of the builtin without its name in the text
        rel = py.relative_to(root).as_posix()
        hits = [
            Finding(
                check=_CHECK,
                severity="P2",
                file=rel,
                line=lineno,
                snippet=_line_text(src_lines, lineno),
                detail=(
                    "builtin hash() feeds a random seed. hash(str) is salted per process, so the seed (and any result it "
                    "produces) changes on every run. Use zlib.crc32 or hashlib for a stable seed."
                ),
            )
            for lineno in _seed_lines(parsed.tree)
            if not is_line_exempt(src_lines, lineno, _CHECK)
        ]
        found.append((order[py], hits))

    def finish(_scan: ScanResult) -> "list[Finding]":
        # a file that cannot be read or parsed is left out, as every code_audit scanner leaves it
        return [finding for _, hits in sorted(found, key=lambda item: item[0]) for finding in hits]

    return FileCheck(list(order), visit, finish, min_files=0)


@checked_per_file(_salted_check)
def scan_salted_hash_seeds(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find builtin ``hash(...)`` calls whose value reaches a random seed, in a call's seed argument or keyword or in an
    assignment to a ``seed``-named target, directly or through one name that the same function binds once.

    Each offending line is reported once. Severity P2: the run is reproducible only inside one interpreter, so a result
    quoted from it cannot be re-derived in another process.
    """
    return run_check(_salted_check(root, exclude_dirs))
