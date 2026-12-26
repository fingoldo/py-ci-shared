"""A digest or cache-key builder whose ``except`` handler returns a literal constant: every failing input shares one key.

A key function has one job, to map distinct inputs to distinct keys. Wrapping its serialisation in
``try/except`` and returning a constant on failure breaks that job exactly when it matters::

    def config_digest(config):
        try:
            return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
        except TypeError:
            return "uncached"

Every config with a non-serialisable value (a callable, a numpy scalar, a set) now has the key ``"uncached"``, so two
DIFFERENT configurations collide: the second run is served the first run's cached model, fitted with other settings,
and nothing raises, nothing logs, and the result looks like a cache hit. The shipped instance was a configuration
digest that fell back to the constant ``"uncached"`` on a serialisation error and collided distinct configs.

Reported: a function whose name matches ``digest``, ``fingerprint``, ``cache_key``, ``cache_id``, ``hash_of``,
``signature``, ``make_/build_/compute_/derive_/generate_<...>key`` or ``key_builder`` (case-insensitive), or that is
decorated with a ``key_builder`` / ``cache_key`` decorator, and that has an ``except`` handler which returns a literal
(``str``/``bytes``/number/``None``/bool, a tuple or list of literals, an f-string without a substitution, an UPPERCASE
module constant bound to one) or assigns one to a name the function returns. Not reported: a handler that re-raises, or
that builds a distinct fallback key from the input (``return "fallback:" + repr(config)``,
``return hashlib.sha256(repr(x).encode()).hexdigest()``).

``None`` is the usual "uncacheable, skip the cache" sentinel, so a handler that returns ``None`` is accepted when the
function says so: a return annotation naming ``None``/``Optional`` or a docstring mentioning ``None``. An undocumented
``return None`` is reported, since a caller that uses the result as a dict key then shares one key across failures.
Suppress a deliberate one with ``# key-fallback-ok: <reason>`` on the ``return`` (or the ``except``/``def``) line. A
non-key function whose name matches (an email ``signature`` that falls back to ``""``) is the other expected noise.

Usage in a consumer's meta test::

    from py_ci_shared.constant_fallback_cache_key import assert_constant_fallback_cache_key

    def test_no_constant_fallback_cache_key():
        assert_constant_fallback_cache_key("src")
"""

from __future__ import annotations

import ast
from ._core.ast_try import TRY_NODES
from ._core.unparse import unparse_stable
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Optional, Union

from ._core import Baseline, Finding, ImportAliases, child_nodes
from ._core.markers import has_marker, own_lines
from ._core.shared_helpers import ASSIGNMENTS, assigned_names
from ._core.source import spelled_out
from ._core.shared_helpers import callee_name
from ._core.shared_helpers import module_constants
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile
from ._core.scan import ScanResult
from typing import Any

__all__ = ["RULE", "assert_constant_fallback_cache_key", "find_constant_fallback_cache_key"]

RULE = "constant-fallback-cache-key"
SUPPRESSION = "# key-fallback-ok:"

_NAME = re.compile(r"digest|fingerprint|cache_key|cache_id|hash_of|signature|(?:make|build|compute|derive|generate)_\w*key|key_builder", re.IGNORECASE)
_DECORATOR = re.compile(r"key_builder|cache_key|keybuilder", re.IGNORECASE)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _is_literal(node: Optional[ast.AST], constants: dict[str, ast.AST], depth: int = 0) -> bool:
    if node is None:
        return True  # a bare `return` returns None
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.Tuple, ast.List)):
        return all(_is_literal(e, constants, depth) for e in node.elts)
    if isinstance(node, ast.JoinedStr):
        return not any(isinstance(v, ast.FormattedValue) for v in node.values)
    if isinstance(node, ast.Name) and node.id.isupper() and node.id in constants and depth < 3:
        return _is_literal(constants[node.id], constants, depth + 1)
    return False


def _own(scope: ast.AST) -> list[ast.AST]:
    out: list[ast.AST] = []
    stack = list(child_nodes(scope))
    while stack:
        node = stack.pop()
        out.append(node)
        if not isinstance(node, (*_FUNCTIONS, ast.Lambda, ast.ClassDef)):
            stack.extend(child_nodes(node))
    return out


_Func = Union[ast.FunctionDef, ast.AsyncFunctionDef]


def _is_key_function(func: _Func) -> bool:
    """Does the name or a decorator of *func* mark it as a digest / cache-key builder?"""
    return bool(_NAME.search(func.name)) or any(_DECORATOR.search(callee_name(d) or "") for d in func.decorator_list)


def _none_is_documented(func: _Func) -> bool:
    """Does the return annotation or the docstring say ``None`` is a legitimate result?"""
    annotation = unparse_stable(func.returns) if func.returns is not None else ""
    return "None" in annotation or "Optional" in annotation or "None" in (ast.get_docstring(func) or "")


def _fallback_text(inner: ast.AST, constants: dict[str, ast.AST], returned: set[str]) -> str:
    """The source of the literal a handler statement returns (or assigns to a returned name); empty when it is not one."""
    if isinstance(inner, ast.Return) and _is_literal(inner.value, constants):
        return unparse_stable(inner.value) if inner.value is not None else "None"
    return next((unparse_stable(value) for name, value in assigned_names(inner) if name in returned and _is_literal(value, constants)), "")


def _handler_findings(
    func: _Func, handler: ast.ExceptHandler, ctx: tuple[dict[str, ast.AST], set[str], bool], qualname: str, rel: str, lines: list[str]
) -> list[Finding]:
    """The findings of one ``except`` handler of a key function; *ctx* is ``(constants, returned names, None documented)``."""
    constants, returned, none_documented = ctx
    out: list[Finding] = []
    for inner in _own(handler):
        if not isinstance(inner, (ast.Return, *ASSIGNMENTS)):
            continue
        shown = _fallback_text(inner, constants, returned)
        if not shown or (shown == "None" and none_documented) or shown in ("True", "False"):  # a key is never a bool: a predicate, not a builder
            continue
        if not any(has_marker(lines, SUPPRESSION, *own_lines(node)) for node in (inner, handler, func)):
            out.append(Finding(rel, inner.lineno, RULE, f"{qualname}: except handler returns the constant {shown}, so every failing input shares one key"))
    return out


def _check_key_function(func: _Func, qualname: str, constants: dict[str, ast.AST], rel: str, lines: list[str]) -> list[Finding]:
    """The findings of one key function: every ``except`` handler that returns a literal."""
    own = _own(func)
    returned = {n.value.id for n in own if isinstance(n, ast.Return) and isinstance(n.value, ast.Name)}
    ctx = (constants, returned, _none_is_documented(func))
    out: list[Finding] = []
    for node in own:
        if isinstance(node, TRY_NODES):
            for handler in node.handlers:
                out.extend(_handler_findings(func, handler, ctx, qualname, rel, lines))
    return out


def _visit_functions(node: ast.AST, prefix: str, constants: dict[str, ast.AST], rel: str, lines: list[str]) -> list[Finding]:
    """Walk classes and functions below *node*, checking each key function with its qualified name."""
    out: list[Finding] = []
    # An explicit stack in source order, not recursion: a deep expression below a function must not reach the recursion limit.
    pending: list[tuple[ast.AST, str]] = [(child, prefix) for child in reversed(child_nodes(node))]
    while pending:
        child, child_prefix = pending.pop()
        if isinstance(child, ast.ClassDef):
            inner = f"{child_prefix}{child.name}."
        elif isinstance(child, _FUNCTIONS):
            if _is_key_function(child):
                out.extend(_check_key_function(child, f"{child_prefix}{child.name}", constants, rel, lines))
            inner = f"{child_prefix}{child.name}.<locals>."
        else:
            inner = child_prefix
        pending.extend((grandchild, inner) for grandchild in reversed(child_nodes(child)))
    return out


def _findings_in(tree: ast.Module, rel: str, aliases: ImportAliases, lines: Optional[list[str]] = None) -> list[Finding]:  # noqa: ARG001 - matcher table: every matcher takes (node, aliases)
    """The findings in one parsed file. ``lines`` are its source lines, for the suppression comment."""
    return _visit_functions(tree, "", module_constants(tree), rel, lines or [])


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = (),
) -> FileCheck:
    skipped = tuple(exclude)
    out: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        if any(fragment in parsed.rel for fragment in skipped):
            return
        text = spelled_out(parsed.source)
        if "except" not in text or not (_NAME.search(text) or _DECORATOR.search(text)):
            return  # a finding is an except handler in a function whose NAME (or decorator) matches these unanchored patterns, so the text matches them too
        out.extend(_findings_in(parsed.tree, parsed.rel, ImportAliases.from_tree(parsed.tree), parsed.lines))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(out, key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


@checked_per_file(_find_check)
def find_constant_fallback_cache_key(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = (),
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line.

    *exclude* holds path fragments (matched against the POSIX relative path) of files to skip. Raises ``EmptyScanError``
    when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless
    *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, exclude=exclude))


def _assert_check(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = (),
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "re-raise, or build a distinct fallback key from the input (repr/pickle digest); `# key-fallback-ok: <reason>` if None means 'do not cache'"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="constant_fallback_cache_key", refresh_command="PY_CI_SHARED_REFRESH=constant_fallback_cache_key")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} constant-fallback-cache-key finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, exclude=exclude).then(report)


@checked_per_file(_assert_check)
def assert_constant_fallback_cache_key(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    exclude: Iterable[str] = (),
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(
        _assert_check(root, baseline_path=baseline_path, refresh=refresh, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git, exclude=exclude)
    )
