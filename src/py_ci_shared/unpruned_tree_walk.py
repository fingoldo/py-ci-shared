"""A function that walks a repository root must prune agent worktrees.

Agent worktrees live under ``<repo>/.claude/worktrees`` and are full copies of the repository. A walk that enters them
multiplies its work: one consumer audit test took 19 to 30 minutes with about twenty of them present (pyutilz
test_no_unpruned_tree_walk).

The gate is narrow on purpose. It checks only a function whose docstring names one of its parameters as the repository
root (``repo root``, ``repository root`` or ``project root`` next to the parameter's name or in the lines that describe it).
Inside such a function, a walk of that parameter, of ``Path(p)`` or ``p.resolve()``, or of a name assigned once from one of
these must be pruned: ``rglob``, ``walk``, ``os.walk`` and a ``glob`` whose pattern starts with ``**``. ``p.glob("*.toml")``
and ``(p / "src").rglob("*.py")`` never reach the worktrees. The walk counts as pruned when the code of the function names
``worktrees`` or ``.claude`` (a filter) or calls ``iter_files_pruned``; a comment or a docstring that names them prunes
nothing. A test file is not scanned by default.

Accepted deliberately with ``# tree-walk-ok: <reason>`` on the walk's line or the line above; a marker with no reason is
a finding.

Usage::

    from py_ci_shared.unpruned_tree_walk import assert_unpruned_tree_walk

    def test_root_walks_prune_worktrees():
        assert_unpruned_tree_walk("mypackage", min_files=20)
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ImportAliases, walk
from ._core.gate_contract import check_scan
from ._core.markers import marker_hint, marker_reason, own_lines
from ._core.shared_helpers import name_bindings
from ._core.source import code_text
from ._gate_report import scan_tree, skip_set

__all__ = ["MARKER", "RULE", "assert_unpruned_tree_walk", "find_unpruned_tree_walk"]

RULE = "unpruned-tree-walk"
MARKER = "tree-walk-ok"
_PRUNE_EVIDENCE = ("worktrees", ".claude", "iter_files_pruned")
_ROOT_PHRASE = r"\b(?:repo|repository|project) root\b"
#: Calls that give the same directory in another form.
_CONVERSIONS = frozenset({"Path", "PurePath", "str", "fspath", "abspath", "realpath", "normpath", "expanduser", "resolve", "absolute"})


def _description(doc: str, name: str) -> str:
    """What a docstring says about one parameter, on one line: the line that opens with its name (``name: ...``, ``name : Path``, ``name (Path): ...``,
    ``:param name: ...``) and the deeper indented lines below it."""
    lines = doc.splitlines()
    out: list[str] = []
    for index, line in enumerate(lines):
        if re.match(rf"\s*(?::param\s+(?:\w+\s+)?)?{re.escape(name)}\s*(?:\([^)]*\)\s*)?(?::|$)", line):
            indent = len(line) - len(line.lstrip())
            below = [i for i, follow in enumerate(lines[index + 1 :], index + 1) if follow.strip() and len(follow) - len(follow.lstrip()) <= indent]
            out.extend(lines[index : below[0] if below else len(lines)])
    return " ".join(part.strip() for part in out)


def _documented_roots(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Parameter names the docstring names as a repository root (``<name>`` near ``repo root``, ``repository root``, ``project root``)."""
    doc = ast.get_docstring(fn) or ""
    if not re.search(_ROOT_PHRASE, doc, re.IGNORECASE):
        return set()
    near = r"\b{0}\b[^.\n]*" + _ROOT_PHRASE + "|" + _ROOT_PHRASE + r"[^.\n]*\b{0}\b"
    params = [a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs]
    described = {p for p in params if re.search(_ROOT_PHRASE, _description(doc, p), re.IGNORECASE)}
    return described | {p for p in params if re.search(near.replace("{0}", re.escape(p)), doc, re.IGNORECASE)}


def _named(expr: ast.expr, imports: ImportAliases) -> str:
    """The name whose directory *expr* is: ``p`` for ``p``, ``Path(p)``, ``p.resolve()`` and ``Path(os.fspath(p)).absolute()``, ``""`` for a subpath."""
    while isinstance(expr, ast.Call):
        func = expr.func
        if imports.called(func) not in _CONVERSIONS:
            return ""
        if expr.args:
            expr = expr.args[0]
        elif isinstance(func, ast.Attribute):
            expr = func.value
        else:
            return ""
    return expr.id if isinstance(expr, ast.Name) else ""


def _with_aliases(fn: ast.AST, roots: set[str], imports: ImportAliases) -> dict[str, str]:
    """``{name: documented root}`` for the roots themselves and the names assigned once from one (``base = Path(repo_root).resolve()``)."""
    pairs = list(name_bindings(fn))
    bound = Counter(name for name, _ in pairs)
    aliases = {name: _named(value, imports) for name, value in pairs if bound[name] == 1 and _named(value, imports) in roots}
    return {**aliases, **{root: root for root in roots}}


def _is_recursive_glob(call: ast.Call) -> bool:
    pattern = next(iter(call.args), None) or next((kw.value for kw in call.keywords if kw.arg == "pattern"), None)
    if isinstance(pattern, ast.JoinedStr) and pattern.values:
        pattern = pattern.values[0]
    return isinstance(pattern, ast.Constant) and isinstance(pattern.value, str) and pattern.value.startswith("**")


def _walked(call: ast.Call, aliases: ImportAliases) -> Optional[ast.expr]:
    """The directory a call walks with everything below it, ``None`` for a call that is no such walk."""
    if aliases.qualified_name(call.func) in ("os.walk", "os.fwalk"):
        return next(iter(call.args), None) or next((kw.value for kw in call.keywords if kw.arg == "top"), None)
    if not isinstance(call.func, ast.Attribute):
        return None
    if call.func.attr in ("rglob", "walk") or (call.func.attr == "glob" and _is_recursive_glob(call)):
        return call.func.value
    return None


def _walks(fn: ast.AST, roots: set[str], aliases: ImportAliases) -> Iterator[tuple[str, ast.Call]]:
    """``(root, call)`` for each walk of a documented root inside *fn*."""
    names = _with_aliases(fn, roots, aliases)
    for node in walk(fn):
        walked = _walked(node, aliases) if isinstance(node, ast.Call) else None
        if isinstance(node, ast.Call) and walked is not None and _named(walked, aliases) in names:
            yield names[_named(walked, aliases)], node


def find_unpruned_tree_walk(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every walk of a documented repository-root parameter that does not prune worktrees, sorted by path and line."""
    scan = scan_tree(root, skip=skip_set(skip_dir_names, include_tests=include_tests), use_git=use_git)
    check_scan(scan, min_files=min_files, allow_unparsed=allow_unparsed)
    out: list[Finding] = []
    for parsed in scan:
        aliases = ImportAliases.from_tree(parsed.tree)
        for fn in walk(parsed.tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            roots = _documented_roots(fn)
            walks = list(_walks(fn, roots, aliases)) if roots else []
            if not walks or any(token in code_text(parsed.source, fn) for token in _PRUNE_EVIDENCE):
                continue
            for name, call in walks:
                reason = marker_reason(parsed.lines, MARKER, *own_lines(call))
                if reason:
                    continue
                out.append(
                    Finding(
                        parsed.rel,
                        call.lineno,
                        RULE,
                        f"`{fn.name}` walks the repository root `{name}` without pruning `.claude/worktrees`; filter those parts out or use iter_files_pruned{marker_hint(MARKER, reason)}",
                    )
                )
    return sorted(out, key=lambda f: (f.path, f.line))


def assert_unpruned_tree_walk(
    root: Union[str, Path],
    *,
    skip_dir_names: tuple[str, ...] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any documented-root walk that does not prune agent worktrees."""
    found = find_unpruned_tree_walk(
        root,
        skip_dir_names=skip_dir_names,
        include_tests=include_tests,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )
    if found:
        raise AssertionError(f"{len(found)} {RULE} finding(s):\n  " + "\n  ".join(f.render() for f in found))
