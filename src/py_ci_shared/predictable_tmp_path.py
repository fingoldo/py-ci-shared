"""A path built under gettempdir() with no per-user component (audit X-12): a predictable lock or cache name another local user can pre-create.

``tempfile.gettempdir()`` is one directory shared by every user on the machine. A lock or cache file named under it, such as
``os.path.join(tempfile.gettempdir(), sha256(path).lock)``, has a predictable name that another local user can create or symlink
first, so the owner's lock or cache can be hijacked. The fix is a per-user subdirectory, or ``mkdtemp``/``mkstemp``.

Reported: a join, ``Path(...)``, ``/`` or formatted string (``f"{gettempdir()}/x"``, ``"%s/x" % gettempdir()``) with a ``gettempdir()`` operand, unless the
code of the enclosing function (module, for top-level code) calls ``mkdtemp``/``mkstemp`` (the word in a comment or a docstring does not count), or a
per-user value (``getuid``, ``getlogin``, ``getpass``, ``USERNAME``) flows into the path expression itself (directly or through a name assigned from one)
and the same function also checks whose the folder is (``st_uid``) or that it is no link (``islink``). A user name alone is as predictable as none: another
local user can create the folder first. A bare ``tempfile.mktemp()`` is always reported (a race by design). A merely unused ``uid = os.getuid()`` does not
exempt. Nearest correct code, not reported: a ``mkdtemp`` directory. A deliberate site is marked ``# tmp-path-ok: <reason>`` on the line.

Usage in a consumer's meta test::

    from py_ci_shared.predictable_tmp_path import assert_predictable_tmp_path

    def test_predictable_tmp_path():
        assert_predictable_tmp_path("src")
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Baseline, Finding
from ._core import child_nodes, nodes_of
from ._core import walk as shared_walk
from ._core.markers import has_marker, own_lines
from ._core.scopes import Scope, iter_scopes
from ._core.shared_helpers import name_bindings
from ._core.source import code_text, spelled_out, text_lines
from ._core.unparse import unparse_stable
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult

__all__ = ["RULE", "assert_predictable_tmp_path", "find_predictable_tmp_path"]

RULE = "predictable-tmp-path"

# A path handed to a test double (a mock or a fake) is never written: the double records the call (41-T8).
_DOUBLE_MARKERS = ("Mock(", "mock.", "MagicMock", "mocker.", "fake_")
SUPPRESSION = "# tmp-path-ok:"
_USER_MARKERS = ("getuid", "getlogin", "getpass", "USERNAME")
_UNIQUE_MARKERS = ("mkdtemp", "mkstemp")
_OWNER_CHECKS = ("st_uid", "islink")
_BUILDER_NAMES = frozenset({"join", "Path", "PurePath"})
_PLACEHOLDER_THEN_SEPARATOR = re.compile(r"%(?:\(\w+\))?s[\\/]")
_SPLIT_TMP = re.compile(r"""/t?m?['"](?:\s|\\\r?\n|\#[^\n]*\n)+[rRbBuUfF]{0,2}['"]""")  # `"/" "tmp/app.lock"`: adjacent literals are one string
_SOURCE_WORDS = ("tempdir", "/tmp", "mktemp")  # gettempdir and tempfile.tempdir; the literal /tmp and /tmp/...; tempfile.mktemp under any alias


class _Tempfile:
    """How one file spells the ``tempfile`` module: its names for the module, for ``mktemp`` and for ``gettempdir``, and the names assigned exactly once
    to the shared temp directory (``t = tempfile.gettempdir()``)."""

    def __init__(self, tree: ast.Module) -> None:
        self.modules = {"tempfile"}
        self.functions: dict[str, str] = {"gettempdir": "gettempdir"}  # local name -> function
        for node in nodes_of(tree, ast.Import, ast.ImportFrom):
            if isinstance(node, ast.Import):
                self.modules.update(a.asname for a in node.names if a.name == "tempfile" and a.asname)
            elif node.module == "tempfile" and not node.level:
                for a in node.names:
                    self.functions["mktemp" if a.name == "*" else a.asname or a.name] = "mktemp" if a.name == "*" else a.name
        self.names: set[str] = set()
        bound = Counter(name for name, _ in name_bindings(tree))
        self.names = {name for name, value in name_bindings(tree) if bound[name] == 1 and self.is_shared_dir(value)}

    def is_shared_dir(self, node: ast.AST) -> bool:
        """The shared temp directory itself: ``gettempdir()``, ``tempfile.tempdir``, a name bound to one, or a literal ``/tmp`` path."""
        if isinstance(node, ast.Call):
            return getattr(node.func, "attr", None) == "gettempdir" or self.functions.get(getattr(node.func, "id", "")) == "gettempdir"
        if isinstance(node, ast.Name):
            return node.id in self.names
        if isinstance(node, ast.Attribute):
            return node.attr == "tempdir" and getattr(node.value, "id", "") in self.modules
        # tmp-path-ok: the detector's own literal
        return isinstance(node, ast.Constant) and isinstance(node.value, str) and (node.value == "/tmp" or node.value.startswith("/tmp/"))

    def is_mktemp(self, node: ast.AST) -> bool:
        """``tempfile.mktemp()`` under any import. ``tmp_path_factory.mktemp("x")`` is pytest's numbered-directory factory (unique, race-free), so a bare
        ``.mktemp`` attribute is not enough."""
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        if isinstance(func, ast.Name):
            return self.functions.get(func.id) == "mktemp"
        if not (isinstance(func, ast.Attribute) and func.attr == "mktemp"):
            return False
        return func.value.id in self.modules if isinstance(func.value, ast.Name) else getattr(func.value, "attr", "") == "tempfile"  # `pkg.tempfile.mktemp`


def _is_formatted_path(node: ast.BinOp) -> bool:
    """``"%s/app.lock" % gettempdir()``: a percent format in which a separator follows a placeholder. ``"using %s" % gettempdir()`` is a message."""
    text = node.left.value if isinstance(node.op, ast.Mod) and isinstance(node.left, ast.Constant) else None
    return isinstance(text, str) and bool(_PLACEHOLDER_THEN_SEPARATOR.search(text))


def _builds_path(node: ast.AST) -> Optional[list[ast.AST]]:
    """The operands of a join/Path/``/``/``+``/f-string expression, or None when the node builds no path."""
    if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in _BUILDER_NAMES:
        return list(node.args)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format" and isinstance(node.func.value, ast.Constant):
        return [*node.args, *(k.value for k in node.keywords)]  # "{}/a.lock".format(gettempdir())
    if isinstance(node, ast.BinOp) and (isinstance(node.op, (ast.Div, ast.Add)) or _is_formatted_path(node)):
        return [node.left, node.right]
    if isinstance(node, ast.JoinedStr):
        return [v.value for v in node.values if isinstance(v, ast.FormattedValue)]
    return None


def _owner_map(tree: ast.Module) -> dict[int, Optional[ast.AST]]:
    """``id(node) -> innermost enclosing function def, or None for module-level code``, read from the shared scope index.

    A class body belongs to the function or module it is written in, and a lambda body to the scope around the lambda: the index
    gives each scope its own nodes, so a class takes its parent's owner and the lambda bodies (which the index does not enter) are
    filled in from the lambda itself."""

    def owner(scope: "Scope") -> Optional[ast.AST]:
        if scope.node is None:
            return None
        if isinstance(scope.node, ast.ClassDef):
            return owner(scope.parent) if scope.parent is not None else None
        return scope.node

    out: dict[int, Optional[ast.AST]] = {}
    for scope in iter_scopes(tree):
        value = owner(scope)
        for node in scope.nodes:
            out[id(node)] = value
        if isinstance(scope.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out[id(scope.node)] = scope.node
    for lam in [node for node in nodes_of(tree, ast.Lambda)]:
        for sub in shared_walk(lam):
            out[id(sub)] = out.get(id(lam))
    return out


def _enclosing_text_of(tree: ast.Module, source: str) -> Callable[[ast.AST], str]:
    """A function ``node -> code of its innermost enclosing function`` (no comments, no docstrings); module-level code gets the module-level statements only
    (a ``getlogin`` in one function does not make an unrelated module-level temp path per-user). One pass records each node's scope;
    a function's source is cut only when a candidate asks for it, so a file with many functions and few candidates costs no slicing."""
    scope_of = _owner_map(tree)
    module_stmts = [s for s in tree.body if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
    texts: dict[int, str] = {}

    def text_of(node: ast.AST) -> str:
        if id(node) not in scope_of:
            return source
        scope = scope_of[id(node)]
        key = id(scope) if scope is not None else 0
        if key not in texts:
            texts[key] = code_text(source, *(module_stmts if scope is None else [scope]))
        return texts[key]

    return text_of


def _has_user_marker(node: ast.AST) -> bool:
    """True when a marker is in the node's source. Every marker is a name, an attribute, a keyword or a string literal, so the
    cheap pass over those words runs first and the unparse only for a node that could hold one."""
    words: list[str] = []
    for sub in nodes_of(node, ast.Name, ast.Attribute, ast.keyword, ast.arg, ast.Constant):
        if isinstance(sub, ast.Name):
            words.append(sub.id)
        elif isinstance(sub, ast.Attribute):
            words.append(sub.attr)
        elif isinstance(sub, (ast.keyword, ast.arg)) and sub.arg:
            words.append(sub.arg)
        elif isinstance(sub, ast.Constant) and isinstance(sub.value, (str, bytes)):
            words.append(sub.value if isinstance(sub.value, str) else sub.value.decode("latin-1"))
    blob = "\n".join(words)
    if not any(marker in blob for marker in _USER_MARKERS):
        return False
    return any(marker in unparse_stable(node) for marker in _USER_MARKERS)


def _user_names(tree: ast.Module) -> set[str]:
    """Names assigned from an expression that holds a per-user value (``uid = os.getuid()``)."""
    return {name for name, value in name_bindings(tree) if _has_user_marker(value)}


def _tmp_bearing(tree: ast.Module, tempfile: _Tempfile) -> set[int]:
    """The ids of the nodes whose subtree holds a temp-directory source. Computed once, children before parents (the breadth-first walk reversed),
    so a long ``+`` chain is one pass and not one subtree walk per operator."""
    has_tmp: set[int] = set()
    for node in reversed(list(shared_walk(tree))):
        if tempfile.is_shared_dir(node) or any(id(child) in has_tmp for child in child_nodes(node)):
            has_tmp.add(id(node))
    return has_tmp


def _findings_in(tree: ast.Module, rel: str, source: str) -> list[Finding]:
    lines = text_lines(source)
    enclosing_text = _enclosing_text_of(tree, source)
    user_names = _user_names(tree)
    tempfile = _Tempfile(tree)
    is_mktemp = tempfile.is_mktemp
    has_tmp = _tmp_bearing(tree, tempfile)
    candidates: list[ast.AST] = []
    for node in shared_walk(tree):
        operands = _builds_path(node)
        if operands is not None and any(id(op) in has_tmp for op in operands):
            candidates.append(node)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("/tmp/"):  # tmp-path-ok: the detector's own literal
            candidates.append(node)
        elif is_mktemp(node):
            candidates.append(node)
    inner = {id(sub) for c in candidates for sub in shared_walk(c) if sub is not c}
    out: list[Finding] = []
    for node in candidates:
        if id(node) in inner:
            continue  # `Path(gettempdir()) / "x"`: one finding for the whole expression, not one per nested builder
        line_no = getattr(node, "lineno", 0)
        line = lines[line_no - 1] if 0 < line_no <= len(lines) else ""
        if has_marker(lines, SUPPRESSION, *own_lines(node)):
            continue
        enclosing = enclosing_text(node)
        if not is_mktemp(node) and (
            any(marker in enclosing for marker in _UNIQUE_MARKERS)
            or any(marker in enclosing for marker in _DOUBLE_MARKERS)
            or (
                # A user name is no secret: another user can make the folder first, so the code has to check whose it is.
                any(marker in enclosing for marker in _OWNER_CHECKS)
                and (_has_user_marker(node) or any(isinstance(sub, ast.Name) and sub.id in user_names for sub in shared_walk(node)))
            )
        ):
            continue
        out.append(
            Finding(
                rel,
                line_no,
                RULE,
                (
                    "mktemp() is racy by design: use mkstemp/mkdtemp: "
                    if is_mktemp(node)
                    else "path built under the shared temp directory with no per-user component: "
                )
                + line.strip(),
            )
        )
    return out


def _find_check(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    out: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        text = spelled_out(parsed.source)
        if not any(word in text for word in _SOURCE_WORDS) and not _SPLIT_TMP.search(text):
            return  # a shared-temp source, a /tmp literal and a mktemp call each spell one of these words
        out.extend(_findings_in(parsed.tree, parsed.rel, parsed.source))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(out, key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git, include_stubs=True)


def find_predictable_tmp_path(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


def _assert_check(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "use a per-user subdirectory (os.getuid(), getpass) or mkdtemp/mkstemp, or mark a deliberate site # tmp-path-ok: <reason>"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="predictable_tmp_path", refresh_command="PY_CI_SHARED_REFRESH=predictable_tmp_path")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} predictable-tmp-path finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_predictable_tmp_path(
    root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(_assert_check(root, baseline_path=baseline_path, refresh=refresh, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
