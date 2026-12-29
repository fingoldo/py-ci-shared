"""Write-then-rename staging that does not stage what it renames, and files rewritten in place.

Three rules, per function:

* ``npsave-suffix``: ``np.save(tmp, a)`` appends ``.npy`` to a path that does not already end in it (``np.savez`` and
  ``np.savez_compressed`` append ``.npz``), so a later ``os.replace(tmp, final)`` renames a file that does not exist.
  The shipped instance staged ``x.npy.<pid>.partial``, the rename raised, a swallowed ``OSError`` hid it, and the cache
  never landed: every process re-encoded for two days and 88 orphan ``*.partial.npy`` files (21.9 GB) piled up. The
  staging path is resolved through the function's own assignments (string literal, f-string, ``with_suffix``,
  ``with_name``, ``/``); a path whose suffix cannot be read is not judged, and neither is a file object.
* ``in-place-rewrite``: ``write_text``/``write_bytes``/``open(..., "w")`` on a path whose expression names a cache or
  a baseline (``cache``/``baseline`` in an identifier or literal), in a function that never renames anything into
  place. A reader (another process, a concurrent test) can see the file truncated, and a crash mid-write leaves it
  corrupt; write a temporary sibling and ``os.replace`` it (``_core.atomic_write_text`` does this). A call whose line
  carries ``# atomic-ok: <reason>`` is exempt.
* ``argument-overwrite``: the same writes, and ``gzip``/``bz2``/``lzma.open`` for writing, on a path built from an argument
  of the function, whatever it is called: a write that fails half-way leaves the caller's file broken. A rename counts only
  when it moves this very path. A path named ``.tmp``, ``.part`` or ``.partial`` is itself the staging half, and a path below ``tempfile.mkdtemp``/``mkstemp``/``TemporaryDirectory`` is left out.

Existing findings are ratcheted by the baseline.
"""

from __future__ import annotations

import ast
from ._core.node_index import nodes_of
from ._core.unparse import unparse_stable
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional, Union

from ._core.node_index import walk
from ._core import DEFAULT_EXCLUDE, Finding, ImportAliases, ParsedFile, ScanResult, child_nodes
from ._core.markers import has_marker, own_lines
from ._core.source import spelled_out
from ._core.shared_helpers import ASSIGNMENTS, argument, assigned_names
from ._gate_run import enforce_findings
from ._core.vocabulary import TEST_DIR_NAMES
from ._core.perfile import FileCheck, checked_per_file, run_check

__all__ = ["REFRESH_FLAG", "assert_atomic_write_staging", "find_atomic_write_staging"]

REFRESH_FLAG = "--refresh-atomic-write-staging-baseline"
GATE = "atomic-write-staging"
RULE_NPSAVE = "npsave-suffix"
RULE_REWRITE = "in-place-rewrite"
RULE_ARGUMENT = "argument-overwrite"
_ALL_RULES = (RULE_NPSAVE, RULE_REWRITE, RULE_ARGUMENT)
_OPENERS = ("open", "io.open", "gzip.open", "bz2.open", "lzma.open")
_STAGING_NAME = re.compile(r"\.(?:tmp|part|partial)\b")
_SCRATCH = re.compile(r"\b(mkdtemp|mkstemp|TemporaryDirectory|NamedTemporaryFile|gettempdir)\b")
_DEFAULT_EXCLUDE = TEST_DIR_NAMES | {"testing", "benchmarks", "_benchmarks", "bench", "examples", "scripts", "probes"}
_SAVERS = {"numpy.save": ".npy", "numpy.savez": ".npz", "numpy.savez_compressed": ".npz"}
_RENAMERS = frozenset({"os.replace", "os.rename", "shutil.move"})
_RENAME_METHODS = frozenset({"replace", "rename"})
_CACHE_WORD = re.compile(r"cache|baseline", re.IGNORECASE)
_MARKER = "atomic-ok"
_FunctionNode = Union[ast.FunctionDef, ast.AsyncFunctionDef]


def _suffix_of(expr: ast.expr, assigned: dict[str, ast.expr], depth: int = 0) -> Optional[str]:
    """The literal tail of a path expression (``".partial"``, ``"x.npy"``), or None when it cannot be read."""
    if depth > 5:
        return None
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.JoinedStr) and expr.values:
        last = expr.values[-1]
        return last.value if isinstance(last, ast.Constant) and isinstance(last.value, str) else None
    if isinstance(expr, ast.Name) and expr.id in assigned:
        return _suffix_of(assigned[expr.id], assigned, depth + 1)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, (ast.Div, ast.Add)):
        return _suffix_of(expr.right, assigned, depth + 1)
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.args:
        if expr.func.attr in ("with_suffix", "with_name"):
            return _suffix_of(expr.args[0], assigned, depth + 1)
        if expr.func.attr == "format" and isinstance(expr.func.value, ast.Constant):
            return str(expr.func.value.value)
    if isinstance(expr, ast.Call) and _call_is(expr, ("str", "Path", "os.fspath", "pathlib.Path")) and expr.args:
        return _suffix_of(expr.args[0], assigned, depth + 1)
    return None


def _call_is(call: ast.Call, names: Iterable[str]) -> bool:
    func = call.func
    name = (
        func.id
        if isinstance(func, ast.Name)
        else (f"{func.value.id}.{func.attr}" if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else "")
    )
    return name in names


def _own_nodes(fn: _FunctionNode) -> list[ast.AST]:
    """Nodes of *fn* without descending into nested functions or classes (they are judged on their own)."""
    out: list[ast.AST] = []
    stack: list[ast.AST] = list(fn.body)
    while stack:
        node = stack.pop()
        out.append(node)
        stack.extend(c for c in child_nodes(node) if not isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)))
    return out


def _assignments(nodes: list[ast.AST]) -> tuple[dict[str, ast.expr], set[str]]:
    """``(name -> last assigned value, names bound as file objects by with/open)``."""
    assigned: dict[str, ast.expr] = {}
    handles: set[str] = set()
    for node in sorted((n for n in nodes if isinstance(n, (*ASSIGNMENTS, ast.With, ast.AsyncWith))), key=lambda n: (n.lineno, n.col_offset)):  # type: ignore[attr-defined]
        assigned.update(assigned_names(node))
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if isinstance(item.optional_vars, ast.Name):
                    handles.add(item.optional_vars.id)
    return assigned, handles


def _renamed_sources(nodes: list[ast.AST], aliases: ImportAliases) -> set[str]:
    out: set[str] = set()
    for n in nodes:
        if not isinstance(n, ast.Call):
            continue
        source = argument(n, 0, "src") if aliases.qualified_name(n.func) in _RENAMERS else None
        if source is not None:
            out.add(unparse_stable(source))
        elif isinstance(n.func, ast.Attribute) and n.func.attr in _RENAME_METHODS and n.args and not isinstance(n.func.value, ast.Constant):
            out.add(unparse_stable(n.func.value))
    return out


def _npsave_findings(f: ParsedFile, fn: _FunctionNode, nodes: list[ast.AST], aliases: ImportAliases) -> list[Finding]:
    assigned, handles = _assignments(nodes)
    renamed = _renamed_sources(nodes, aliases)
    out: list[Finding] = []
    for n in nodes:
        if not isinstance(n, ast.Call):
            continue
        want = _SAVERS.get(aliases.qualified_name(n.func) or "")
        target = argument(n, 0, "file")
        if want is None or target is None or unparse_stable(target) not in renamed:
            continue
        if isinstance(target, ast.Name) and (target.id in handles or _is_open_call(assigned.get(target.id))):
            continue
        tail = _suffix_of(target, assigned)
        if tail is None or tail.endswith(want):
            continue
        message = (
            f"{fn.name}: np.save-family writes `{unparse_stable(target)}` + '{want}' (its path ends {tail[-24:]!r}), then renames `{unparse_stable(target)}`"
        )
        out.append(Finding(f.rel, n.lineno, RULE_NPSAVE, message))
    return out


def _is_open_call(expr: Optional[ast.expr]) -> bool:
    return isinstance(expr, ast.Call) and _call_is(expr, ("open", "io.open"))


def _write_target(call: ast.Call) -> Optional[ast.expr]:
    """The path a text/bytes rewrite goes to: ``p.write_text(...)`` -> ``p``; ``open(p, "w")`` -> ``p``."""
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in ("write_text", "write_bytes"):
        return func.value
    if _call_is(call, _OPENERS):
        mode = argument(call, 1, "mode")
        if isinstance(mode, ast.Constant) and isinstance(mode.value, str) and "w" in mode.value:
            return argument(call, 0, "file")
    return None


def _names_cache(expr: ast.expr, assigned: dict[str, ast.expr]) -> bool:
    text = unparse_stable(expr)
    if isinstance(expr, ast.Name) and expr.id in assigned:
        text += " " + unparse_stable(assigned[expr.id])
    return bool(_CACHE_WORD.search(text))


def _rewrite_findings(f: ParsedFile, fn: _FunctionNode, nodes: list[ast.AST], aliases: ImportAliases, lines: list[str]) -> list[Finding]:
    if _renamed_sources(nodes, aliases):
        return []  # the function stages and renames: the write is (at least meant to be) the staging half
    assigned, _ = _assignments(nodes)
    out: list[Finding] = []
    for n in nodes:
        if not isinstance(n, ast.Call):
            continue
        target = _write_target(n)
        if target is None or not _names_cache(target, assigned):
            continue
        if has_marker(lines, _MARKER, *own_lines(n)):
            continue
        out.append(Finding(f.rel, n.lineno, RULE_REWRITE, f"{fn.name}: rewrites `{unparse_stable(target)}` in place; write a sibling and os.replace it"))
    return out


def _origin(expr: ast.expr, assigned: dict[str, ast.expr]) -> tuple[set[str], str]:
    """``(names the path is built from, the source of every expression on the way)``, through the function's assignments."""
    names: set[str] = set()
    texts: list[str] = []
    todo = [expr]
    while todo:
        current = todo.pop()
        texts.append(unparse_stable(current))
        for node in walk(current):
            if isinstance(node, ast.Name) and node.id not in names:
                names.add(node.id)
                if node.id in assigned:
                    todo.append(assigned[node.id])
    return names, " ".join(texts)


def _scratch_names(nodes: list[ast.AST]) -> set[str]:
    """Names bound to a temporary file or folder, by assignment (tuples too) or ``with ... as``."""
    out: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Assign) and _SCRATCH.search(unparse_stable(node.value)):
            out.update(n.id for t in node.targets for n in walk(t) if isinstance(n, ast.Name))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            out.update(i.optional_vars.id for i in node.items if isinstance(i.optional_vars, ast.Name) and _SCRATCH.search(unparse_stable(i.context_expr)))
    return out


def _argument_findings(f: ParsedFile, fn: _FunctionNode, nodes: list[ast.AST], aliases: ImportAliases, lines: list[str]) -> list[Finding]:
    a = fn.args
    params = {p.arg for p in a.posonlyargs + a.args + a.kwonlyargs} - {"self", "cls"}
    if not params:
        return []
    assigned, _ = _assignments(nodes)
    renamed = _renamed_sources(nodes, aliases)
    scratch = _scratch_names(nodes)
    out: list[Finding] = []
    for n in nodes:
        if not isinstance(n, ast.Call):
            continue
        target = _write_target(n)
        if target is None or unparse_stable(target) in renamed or _names_cache(target, assigned):
            continue  # a cache or baseline path is the business of in-place-rewrite
        names, text = _origin(target, assigned)
        if not names & params or names & scratch or _SCRATCH.search(text) or _STAGING_NAME.search(text):
            continue
        if has_marker(lines, _MARKER, *own_lines(n)):
            continue
        message = f"{fn.name}: overwrites `{unparse_stable(target)}`, a path from an argument, in place; write a sibling and os.replace it"
        out.append(Finding(f.rel, n.lineno, RULE_ARGUMENT, message))
    return out


def _can_fire(source: str) -> bool:
    """Whether the text spells what a rule needs, so a file that does not is not walked.

    ``npsave-suffix`` needs an np.save-family call (``save``) whose first argument is renamed (``replace``, ``rename`` or ``move``);
    ``in-place-rewrite`` needs a ``write_text``/``write_bytes``/``open`` write to a path that mentions cache or baseline."""
    saves_and_renames = "save" in source and ("replace" in source or "rename" in source or "move" in source)
    rewrites = "write_text" in source or "write_bytes" in source or "open" in source
    return saves_and_renames or rewrites


def _find_check(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    rules: Iterable[str] = _ALL_RULES,
    use_git: Optional[bool] = None,
) -> FileCheck:
    wanted = set(rules)
    findings: list[Finding] = []

    def visit(f: ParsedFile) -> None:
        if not _can_fire(spelled_out(f.source)):
            return
        aliases = ImportAliases.from_tree(f.tree)
        lines = f.lines
        for fn in (n for n in nodes_of(f.tree, ast.FunctionDef, ast.AsyncFunctionDef)):
            nodes = _own_nodes(fn)
            if RULE_NPSAVE in wanted:
                findings.extend(_npsave_findings(f, fn, nodes, aliases))
            if RULE_REWRITE in wanted:
                findings.extend(_rewrite_findings(f, fn, nodes, aliases, lines))
            if RULE_ARGUMENT in wanted:
                findings.extend(_argument_findings(f, fn, nodes, aliases, lines))

    def finish(scan: ScanResult) -> "tuple[list[Finding], ScanResult]":
        findings.sort(key=lambda x: (x.path, x.line))
        return findings, scan

    return FileCheck(root, visit, finish, keep_files=True, exclude=DEFAULT_EXCLUDE | frozenset(exclude_parts), use_git=use_git)


def find_atomic_write_staging(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    rules: Iterable[str] = _ALL_RULES,
    use_git: Optional[bool] = None,
) -> tuple[list[Finding], ScanResult]:
    """``(findings, scan)`` over the production files under *root*."""
    return run_check(_find_check(root, exclude_parts=exclude_parts, rules=rules, use_git=use_git))


def _assert_check(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    rules: Iterable[str] = _ALL_RULES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(result: Any) -> "None":
        findings, scan = result
        if allow_unparsed:
            scan.unparsed = []
        enforce_findings(
            findings,
            scan,
            gate=GATE,
            flag=REFRESH_FLAG,
            min_files=min_files,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
            guidance="stage to a sibling whose name keeps the saver's suffix and os.replace it into place; accept an in-place rewrite with `# atomic-ok: <reason>`",
        )

    return _find_check(root, exclude_parts=exclude_parts, rules=rules, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_atomic_write_staging(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    exclude_parts: Iterable[str] = _DEFAULT_EXCLUDE,
    rules: Iterable[str] = _ALL_RULES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a finding not accepted by *baseline_path*. Missing baseline fails; refresh with ``REFRESH_FLAG`` or
    ``PY_CI_SHARED_REFRESH=atomic-write-staging``."""
    run_check(
        _assert_check(
            root,
            baseline_path=baseline_path,
            exclude_parts=exclude_parts,
            rules=rules,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            refresh=refresh,
            request=request,
            use_git=use_git,
        )
    )
