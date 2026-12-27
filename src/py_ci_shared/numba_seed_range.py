"""A full-64-bit seed handed to numba, which types seeds as int64 and rejects half of them.

``np.random.seed`` inside ``@njit`` (and helpers such as ``set_numba_random_seed``) types the seed as int64: anything
``>= 2**63`` raises ``OverflowError: int too big to convert``. The idiom for "an RNG stream the caller did not choose",
``struct.unpack("<Q", os.urandom(8))[0]``, crosses that limit about half the time, and because a save/restore scope
must not mask the guarded block's own error, the failure is normally caught into a debug log. The scope then
silently does nothing on half its calls, which surfaced as run-order flakiness across tests and fits.

Flagged: a call to a numba seeding function (a callee whose name contains ``seed`` and ``numba``/``nb``/``njit``, or
a ``seed``-named function defined with ``@njit``/``@jit`` in the same file) whose argument is, or is a local/module
name assigned from, a value that can reach ``2**63``:

* ``struct.unpack("<Q", ...)``/``unpack_from`` of an unsigned 64-bit field;
* ``getrandbits(n)``/``secrets.randbits(n)`` with ``n >= 64``; ``int.from_bytes`` of ``os.urandom(n >= 8)``,
  ``secrets.token_bytes(n >= 8)`` or a hash digest;
* ``randint``/``randrange``/``integers`` with a literal bound above ``2**63`` (``2**64``, ``1 << 64``,
  ``np.iinfo(np.uint64).max``) or ``dtype=np.uint64``.

A number, a format or a byte count may stand behind a name that is bound once (``BITS = 64`` above ``getrandbits(BITS)``).
A value masked to 63 bits (``& ((1 << 63) - 1)``, ``& _SEED_MASK``, ``% 2**63``, ``>> 1``) is safe; ``int(...)``
around a wide value does not narrow it. A line carrying ``# seed-range-ok: <reason>`` is an explicit opt-out; the marker without a reason does not suppress.

Usage::

    from py_ci_shared.numba_seed_range import assert_numba_seeds_fit_int64

    def test_numba_seeds_fit_int64():
        assert_numba_seeds_fit_int64(REPO / "src")
"""

from __future__ import annotations

import ast
from ._core.unparse import unparse_stable
import operator
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ImportAliases, ParsedFile, ScanResult, child_nodes, tree_cached
from ._core.node_index import nodes_of, parent_map
from ._core.markers import has_marker, own_lines
from ._core.source import spelled_out
from ._core.shared_helpers import argument, assigned_names, value_behind
from ._gate_report import enclosing_functions, report
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._gate_report import collect_check

__all__ = ["RULE", "REFRESH_FLAG", "find_wide_numba_seeds", "assert_numba_seeds_fit_int64"]

RULE = "numba-seed-exceeds-int64"
REFRESH_FLAG = "--refresh-numba-seed-range-baseline"
MARKER = "seed-range-ok"
INT64_LIMIT = 2**63
_SINK_NAME = re.compile(r"(?i)seed")
_NUMBA_NAME = re.compile(r"(?i)numba|njit|(?:^|_)nb(?:_|$)")
_MASK_NAME = re.compile(r"(?i)mask|max_seed|int63|int64_max")
_UNSIGNED_64 = re.compile(r"^[<>=!@]?Q$")
#: How deep an integer expression is evaluated: a name in it may stand for an expression that holds the name again.
_MOST_NESTED = 8


_FOLDS: "dict[type, Callable[[int, int], Optional[int]]]" = {
    ast.Pow: lambda a, b: a**b if 0 <= b <= 256 else None,
    ast.LShift: lambda a, b: a << b if 0 <= b <= 256 else None,
    ast.RShift: lambda a, b: a >> b if 0 <= b <= 256 else None,
    ast.Sub: operator.sub,
    ast.Add: operator.add,
    ast.Mult: operator.mul,
}
_BOUNDED = frozenset({"randint", "randrange", "integers", "random_integers"})


class _Widths:
    """Which expressions of one file can reach ``2**63``."""

    def __init__(self, tree: ast.Module, aliases: ImportAliases) -> None:
        self.tree = tree
        self.aliases = aliases

    def const(self, node: ast.expr, depth: int = 0) -> Optional[int]:
        """The value of a small integer expression (``2**64``, ``(1 << 63) - 1``, ``np.iinfo(np.uint64).max``), its numbers written in place or bound once
        to a name."""
        node = value_behind(node, self.tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            return node.value
        if depth > _MOST_NESTED:
            return None
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            inner = self.const(node.operand, depth + 1)
            return -inner if inner is not None else None
        if isinstance(node, ast.BinOp):
            left, right, fold = self.const(node.left, depth + 1), self.const(node.right, depth + 1), _FOLDS.get(type(node.op))
            return fold(left, right) if fold is not None and left is not None and right is not None else None
        return self._iinfo_max(node)

    def _iinfo_max(self, node: ast.expr) -> Optional[int]:
        if not (isinstance(node, ast.Attribute) and node.attr == "max" and isinstance(node.value, ast.Call) and node.value.args):
            return None
        of_uint64 = (self.aliases.qualified_name(node.value) or "").endswith("iinfo") and "uint64" in unparse_stable(node.value.args[0])
        return 2**64 - 1 if of_uint64 else None

    def _byte_width(self, node: ast.expr) -> Optional[int]:
        """Bytes produced by ``os.urandom(n)``/``token_bytes(n)`` (``n``), a digest (8+), else ``None``."""
        node = value_behind(node, self.tree)
        if not isinstance(node, ast.Call):
            return None
        name = _call_name(node, self.aliases)
        if name.endswith(("urandom", "token_bytes", "randbytes")) and node.args:
            return self.const(node.args[0])
        return 8 if name.endswith("digest") else None

    def source(self, node: ast.expr) -> Optional[str]:
        """A short description of why *node* can reach ``2**63``, or ``None`` when it cannot (or is masked)."""
        while isinstance(node, (ast.Subscript, ast.BinOp)):
            if isinstance(node, ast.BinOp) and self._narrowed(node):
                return None
            node = node.left if isinstance(node, ast.BinOp) else node.value
        return self._call(node) if isinstance(node, ast.Call) else None

    def _narrowed(self, node: ast.BinOp) -> bool:
        """Whether the operation leaves at most 63 bits: a shift to the right, a mask or a modulus."""
        if isinstance(node.op, ast.RShift):
            return True
        if not isinstance(node.op, (ast.BitAnd, ast.Mod)):
            return False
        bound = self.const(node.right)
        if bound is not None and bound <= INT64_LIMIT:
            return True
        return isinstance(node.right, (ast.Name, ast.Attribute)) and bool(_MASK_NAME.search(unparse_stable(node.right)))

    def _unsigned_64_format(self, fmt: ast.expr) -> Optional[str]:
        """The ``struct`` format as it is written, when it unpacks an unsigned 64-bit field."""
        fmt = value_behind(fmt, self.tree)
        if not isinstance(fmt, ast.Constant) or not isinstance(fmt.value, (str, bytes)):
            return None
        text = fmt.value if isinstance(fmt.value, str) else fmt.value.decode("ascii", "replace")
        return unparse_stable(fmt) if _UNSIGNED_64.match(text) else None

    def _bound(self, node: ast.Call, short: str) -> Optional[str]:
        if any(k.arg == "dtype" and "uint64" in unparse_stable(k.value) for k in node.keywords):
            return f"{short}(..., dtype=uint64)"
        candidates = [*node.args[:2], *(k.value for k in node.keywords if k.arg in ("high", "b", "stop"))]
        bounds = [b for b in (self.const(a) for a in candidates) if b is not None]
        return f"{short} up to {max(bounds)}" if bounds and max(bounds) > INT64_LIMIT else None

    def _call(self, node: ast.Call) -> Optional[str]:
        short = _call_name(node, self.aliases).rsplit(".", 1)[-1]
        if short in _BOUNDED:
            return self._bound(node, short)
        first = argument(node, 0, "bytes")
        if first is None:
            return None
        if short == "int":
            return self.source(first)
        if short in ("unpack", "unpack_from"):
            fmt = self._unsigned_64_format(first)
            return f"struct.{short}({fmt})" if fmt is not None else None
        if short in ("getrandbits", "randbits"):
            bits = self.const(first)
            return f"{short}({bits})" if bits is not None and bits >= 64 else None
        width = self._byte_width(first) if short == "from_bytes" else None
        return f"int.from_bytes of {width}+ bytes" if width is not None and width >= 8 else None


def _call_name(call: ast.Call, aliases: ImportAliases) -> str:
    return aliases.qualified_name(call) or (call.func.attr if isinstance(call.func, ast.Attribute) else "")


def _njit_seeders(tree: ast.Module, aliases: ImportAliases) -> set[str]:
    out: set[str] = set()
    for node in nodes_of(tree, ast.FunctionDef):
        if _SINK_NAME.search(node.name):
            for deco in node.decorator_list:
                target = deco.func if isinstance(deco, ast.Call) else deco
                if (aliases.qualified_name(target) or "").rsplit(".", 1)[-1] in ("njit", "jit", "generated_jit"):
                    out.add(node.name)
    return out


@tree_cached
def _assigned(tree: ast.Module) -> dict[int, dict[str, list[ast.expr]]]:
    """``{id(scope): {name: [values]}}`` for module scope and each function."""
    out: dict[int, dict[str, list[ast.expr]]] = {}

    # An explicit stack in source order, not recursion: a deep expression in a generated module must not reach the recursion limit.
    pending: list[tuple[ast.AST, int]] = [(child, id(tree)) for child in reversed(child_nodes(tree))]
    while pending:
        child, scope = pending.pop()
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pending.extend((grandchild, id(child)) for grandchild in reversed(child_nodes(child)))
            continue
        for name, value in assigned_names(child):
            out.setdefault(scope, {}).setdefault(name, []).append(value)
        pending.extend((grandchild, scope) for grandchild in reversed(child_nodes(child)))
    return out


class _FileCheck:
    """Numba seeding calls in one file whose argument can reach ``2**63``.

    Only a call can be a sink, so the calls are read from the tree's node index instead of by a walk of every node that carries a scope list down it; the scope chain of a call is
    read from its parents, and the tables that only a candidate call needs (the assignments of each scope, the enclosing function names, the source lines) are built when the first candidate
    appears. Findings are the same, in the same order (calls in walk order are in source order up to the nesting the old walk shared)."""

    def __init__(self, parsed: ParsedFile) -> None:
        self.parsed = parsed
        self.tree = parsed.tree
        self.aliases = ImportAliases.from_tree(parsed.tree)
        self.widths = _Widths(parsed.tree, self.aliases)
        self.njit_seeders = _njit_seeders(parsed.tree, self.aliases)
        self.out: list[Finding] = []

    def run(self) -> list[Finding]:
        sinks = [call for call in nodes_of(self.tree, ast.Call) if self._is_sink(call)]
        if not sinks:
            return self.out
        self.assigned = _assigned(self.tree)
        self.functions = enclosing_functions(self.tree)
        self.lines = self.parsed.lines
        parents = parent_map(self.tree)
        for call in sorted(sinks, key=lambda c: (c.lineno, c.col_offset)):
            scopes: list[int] = []
            parent = parents.get(id(call))
            while parent is not None:
                if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    scopes.append(id(parent))
                parent = parents.get(id(parent))
            scopes.append(id(self.tree))
            self._check(call, scopes)
        return self.out

    def _source_of(self, arg: ast.expr, scopes: list[int]) -> Optional[str]:
        direct = self.widths.source(arg)
        if direct:
            return direct
        unwrapped = arg.args[0] if isinstance(arg, ast.Call) and _call_name(arg, self.aliases) == "int" and arg.args else arg
        if not isinstance(unwrapped, ast.Name):
            return None
        for scope in scopes:
            for value in self.assigned.get(scope, {}).get(unwrapped.id, []):
                why = self.widths.source(value)
                if why:
                    return f"{unwrapped.id} = {why}"
        return None

    def _is_sink(self, call: ast.Call) -> bool:
        name = _call_name(call, self.aliases)
        short = name.rsplit(".", 1)[-1]
        return short in self.njit_seeders or bool(_SINK_NAME.search(short) and _NUMBA_NAME.search(name))

    def _check(self, call: ast.Call, scopes: list[int]) -> None:
        if not self._is_sink(call) or has_marker(self.lines, MARKER, *own_lines(call)):
            return
        short = _call_name(call, self.aliases).rsplit(".", 1)[-1]
        for arg in [*call.args, *(k.value for k in call.keywords)]:
            why = self._source_of(arg, scopes)
            if why:
                where = self.functions.get(id(call), "<module>")
                msg = f"{where}: {short}({unparse_stable(arg)}) can receive a seed >= 2**63 ({why}); mask it to 63 bits"
                self.out.append(Finding(self.parsed.rel, call.lineno, RULE, msg))
                return


def _file_findings(parsed: ParsedFile) -> list[Finding]:
    if not _SINK_NAME.search(spelled_out(parsed.source)):
        return []  # a sink is named like a seed, directly or through the import it was aliased from: a file that never says `seed` has none
    return _FileCheck(parsed).run()


def _find_check(
    root: Union[str, Path],
    *,
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    use_git: Optional[bool] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    def verdict(result: "tuple[list[Finding], ScanResult]") -> "list[Finding]":
        findings, scan = result
        scan.min_files = min_files
        scan.check_floor()
        return findings if allow_unparsed else findings + scan.unparsed_findings()

    return collect_check(root, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git, file_findings=_file_findings).then(verdict)


def find_wide_numba_seeds(
    root: Union[str, Path],
    *,
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    use_git: Optional[bool] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> list[Finding]:
    """Every numba seeding call that can receive a value ``>= 2**63`` under *root*, plus one ``unparsed-file``
    finding per unparsable file (none with *allow_unparsed*).

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed: a gate that does not reach the code must not pass it."""
    return run_check(
        _find_check(root, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git, min_files=min_files, allow_unparsed=allow_unparsed)
    )


def _assert_check(
    root: Union[str, Path],
    *,
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def verdict(result: Any) -> "None":
        findings, scan = result
        report(
            findings,
            gate="numba-seed-range",
            flag=REFRESH_FLAG,
            guidance="mask entropy-derived seeds before numba sees them: seed & ((1 << 63) - 1); accept one with `# seed-range-ok: <reason>`",
            parsed_count=scan.parsed_count,
            problems=scan.unparsed,
            min_files=min_files,
            root=root,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
            allow_unparsed=allow_unparsed,
        )

    return collect_check(root, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git, file_findings=_file_findings).then(verdict)


@checked_per_file(_assert_check)
def assert_numba_seeds_fit_int64(
    root: Union[str, Path],
    *,
    skip_dir_names: Iterable[str] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a wide numba seed (new against *baseline_path* when given), on fewer than *min_files* parsed files, and
    on any unparsable file. Refresh with ``--refresh-numba-seed-range-baseline``."""
    run_check(
        _assert_check(
            root,
            skip_dir_names=skip_dir_names,
            include_tests=include_tests,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
            use_git=use_git,
        )
    )
