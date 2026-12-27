"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""
from __future__ import annotations

import ast
import logging
import re
from collections.abc import Iterable
from pathlib import Path

from .._core.node_index import nodes_of
from .._core.shared_helpers import constant_of, final_name, head_name
from .._core.source import spelled_out
from ._base import walk_tree, Finding, _DEFAULT_EXCLUDE_DIRS, _iter_py_files, _line_text, _read_src_lines, _safe_parse, _subscript_index, walk_nodes

__all__ = ["scan_dead_cli_flags"]

logger = logging.getLogger(__name__)

# --- dead argparse flags ---------------------------------------------------


def _texts(nodes: Iterable[ast.AST | None], tree: ast.AST) -> list[str]:
    """The strings among *nodes*, each written there or held by a name that *tree* binds once."""
    constants = [constant_of(node, tree) for node in nodes]
    return [constant.value for constant in constants if constant is not None and isinstance(constant.value, str)]


def _keyword_text(call: ast.Call, name: str, tree: ast.AST) -> str | None:
    """The string that *call* passes as ``name=``, if it is known."""
    return next(iter(_texts([kw.value for kw in call.keywords if kw.arg == name], tree)), None)


def _flag_dest_name(call: ast.Call, tree: ast.AST) -> str | None:
    """Derive the ``argparse.Namespace`` attribute name a
    ``parser.add_argument(...)`` call binds to.

    Priority: an explicit ``dest="..."`` keyword wins. Otherwise the
    first long-form flag string (``"--foo-bar"``) is used, falling back
    to the first positional flag string of any form. Returns ``None``
    when no derivable name exists (e.g. the flag list is empty or every
    arg is a non-constant expression).
    """
    dest = _keyword_text(call, "dest", tree)
    if dest is not None:
        return dest
    flag_strings = _texts(call.args, tree)
    if not flag_strings:
        return None
    long_forms = [f for f in flag_strings if f.startswith("--")]
    chosen = long_forms[0] if long_forms else flag_strings[0]
    return chosen.lstrip("-").replace("-", "_")


def _is_add_argument_call(node: ast.AST) -> bool:
    """True if ``node`` is a ``<something>.add_argument(...)`` call (argparse or similar)."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"


def _acting_classes(tree: ast.AST) -> set[str]:
    """The classes of the file whose ``__call__`` does the work of a flag and writes nothing to the namespace."""
    found: set[str] = set()
    for cls in (node for node in walk_nodes(tree) if isinstance(node, ast.ClassDef)):
        for method in cls.body:
            if not isinstance(method, ast.FunctionDef) or method.name != "__call__" or len(method.args.args) < 3:
                continue
            namespace = method.args.args[2].arg
            nodes = [node for statement in method.body for node in walk_nodes(statement)]
            stores = any(isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store) and head_name(n) == namespace for n in nodes)
            sets = any(isinstance(n, ast.Call) and final_name(n.func) == "setattr" and n.args and head_name(n.args[0]) == namespace for n in nodes)
            if not (stores or sets):
                found.add(cls.name)
    return found


def _is_self_handling_action(call: ast.Call, tree: ast.AST) -> bool:
    """True if ``call`` declares ``action="version"`` or ``action="help"``.

    Both are argparse BUILT-IN actions that print their output and call
    ``parser.exit()`` internally, entirely inside argparse's own
    ``__call__`` -- application code never reads ``args.<dest>`` for
    either, by design (there IS no "after parsing" for a version/help
    flag; the process has already exited). Flagging these as "dead" would
    be a permanent, universal false positive for the extremely common
    ``add_argument("--version", action="version", version=...)`` idiom."""
    if _keyword_text(call, "action", tree) in ("version", "help"):
        return True
    action = next((keyword.value for keyword in call.keywords if keyword.arg == "action"), None)
    return isinstance(action, ast.Name) and action.id in _acting_classes(tree)


_DOT_NAME = re.compile(r"\.([A-Za-z_]\w*)\b")
_NAMED_ACCESS = re.compile(r"""(?:getattr\s*\([^,]+,|vars\s*\([^)]*\)\s*\[)\s*["']([A-Za-z_]\w*)["']""")
_BY_NAME = frozenset({"getattr", "hasattr", "attrgetter"})


def _names_read(tree: ast.Module) -> set[str]:
    """Every attribute name the code reads: ``args.name``, ``getattr(args, "name")``, ``vars(args)["name"]`` also through a local
    (``options = vars(args); options["name"]``), and a ``.name`` inside a string that is used (``"{0.name}".format(args)``).
    A comment or a docstring reads nothing."""
    names = {node.attr for node in nodes_of(tree, ast.Attribute)}
    prose = {id(statement.value) for statement in nodes_of(tree, ast.Expr)}
    for text in _texts([node for node in nodes_of(tree, ast.Constant) if id(node) not in prose], tree):
        names.update(_DOT_NAME.findall(text))
    calls = nodes_of(tree, ast.Call)
    for call in calls:
        if final_name(call.func) in _BY_NAME:
            names.update(part for text in _texts(call.args, tree) for part in text.split("."))
    if "vars" in {final_name(call.func) for call in calls}:
        keys = [_subscript_index(node) for node in nodes_of(tree, ast.Subscript)]
        keys += [call.args[0] for call in calls if final_name(call.func) in ("get", "pop") and call.args]
        names.update(_texts(keys, tree))
    return names


def _names_in_unparsable(py: Path, unreadable: list[str]) -> set[str]:
    """Every attribute name that a file which Python cannot parse seems to read, by its text; a file that cannot be read goes to *unreadable*."""
    try:
        src = spelled_out(py.read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        unreadable.append(f"{py}: {exc}")
        return set()
    return {*_DOT_NAME.findall(src), *_NAMED_ACCESS.findall(src)}


def _flag_name(node: ast.Call, tree: ast.AST) -> str | None:
    """The bound attribute name of an argparse flag that the program has to read, or None when the call is not one."""
    # audit-2026-07-22 false-positive fix: Selenium's ChromeOptions/FirefoxOptions
    # expose an UNRELATED add_argument(flag_string) method (appends a raw CLI flag to a
    # list passed to the external Chrome/Firefox binary) -- no dest=/action=/etc. concept
    # at all. Real argparse declarations in this codebase always carry at least one
    # keyword; a call with ZERO keywords is syntactically indistinguishable from
    # Selenium's, so it's no longer flagged even if genuinely dead (a narrow, low-risk
    # gap traded for eliminating a confirmed, concrete false-positive class).
    if not node.keywords or _is_self_handling_action(node, tree):
        return None
    name = _flag_dest_name(node, tree)
    return None if name == "help" else name or None


def scan_dead_cli_flags(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find ``argparse`` flags declared via ``add_argument`` whose bound
    attribute (``args.<name>``) is never referenced anywhere in the
    scanned tree.

    A flag that's parsed but never read is either dead code (safe to
    remove) or -- the more dangerous case -- a flag the AUTHOR believes
    controls behavior but which silently does nothing (e.g. ``--resume``
    parsed with a default, but the query it's meant to gate never checks
    ``args.resume``). Either way the CLI's documented behavior and its
    actual behavior have diverged.

    The reference-check scans the WHOLE tree (not just the defining
    file), so a flag consumed in a different module than where it's
    declared is not flagged. This trades a little precision for
    resilience against multi-file CLI designs; a name collision with an
    unrelated ``.name`` attribute access elsewhere only produces a
    (safe) false negative, never a false positive from THAT mechanism.

    Known blind spot: a flag read through some other dynamic access than
    :func:`_names_read` lists (``run(**vars(args))``) is reported as dead.

    Severity: P2 (a CLI flag silently not doing what its help text
    promises is a real behavior-vs-documentation gap, but not a crash).
    """
    used_attrs: set[str] = set()  # every attribute name read anywhere in the tree
    flags: "list[tuple[str, str, int, str]]" = []
    unreadable: list[str] = []
    for py in _iter_py_files(root, exclude_dirs):
        tree = _safe_parse(py)
        if tree is None:
            used_attrs |= _names_in_unparsable(py, unreadable)
            continue
        used_attrs |= _names_read(tree)
        for node in walk_tree(tree):
            name = _flag_name(node, tree) if isinstance(node, ast.Call) and _is_add_argument_call(node) else None
            if name is not None and isinstance(node, ast.Call):
                flags.append((name, py.relative_to(root).as_posix(), node.lineno, _line_text(_read_src_lines(py), node.lineno)))
    if unreadable:
        logger.warning("%d file(s) could not be read and were not scanned: %s", len(unreadable), "; ".join(unreadable))
    return [_dead_flag_finding(*flag) for flag in flags if flag[0] not in used_attrs]


def _dead_flag_finding(name: str, rel: str, line: int, snippet: str) -> Finding:
    """The P2 finding for a flag whose attribute *name* nothing reads."""
    return Finding(
        check="dead_cli_flag",
        severity="P2",
        file=rel,
        line=line,
        snippet=snippet,
        detail=(
            f"CLI flag binds to `.{name}` but that attribute is never "
            f"referenced anywhere in the scanned tree -- either dead "
            f"code (remove it) or a flag that silently does nothing "
            f"(wire it into the behavior it's meant to gate)."
        ),
    )
