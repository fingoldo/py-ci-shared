"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import logging
import re
from pathlib import Path
from typing import Optional

from .._core.node_index import nodes_of
from .._core.aliases import ImportAliases
from .._core.shared_helpers import bindings, final_name, value_behind
from .._core.source import parse_source, parse_text
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, walk_nodes

__all__ = ["scan_console_unicode"]

logger = logging.getLogger(__name__)

# One warning per unreadable file for the life of the process: the walk below revisits the same
# parent __init__.py for every module in a package, so an unguarded warning would repeat per file.
_UNREADABLE_INIT_WARNED: set = set()

# --- non-ASCII console/log output -----------------------------------------

_LOG_METHOD_NAMES = {"info", "warning", "error", "critical", "debug", "exception", "log"}
# The keywords whose text reaches the console: what print writes between and after its arguments, and the message of click.echo and of a logging method.
_TEXT_KEYWORDS = {"print": ("sep", "end"), "echo": ("message",), **dict.fromkeys(_LOG_METHOD_NAMES, ("msg",))}


_PRINTS = frozenset({"print", "builtins.print", "rich.print"})
_CONSOLE_FILES = {"sys.stdout": "stdout", "sys.__stdout__": "stdout", "sys.stderr": "stderr", "sys.__stderr__": "stderr"}
_STREAM_WRITES = {"sys.stdout.write": "stdout", "sys.stderr.write": "stderr"}


def _console_stream(call: ast.Call, aliases: ImportAliases) -> Optional[str]:
    """``"stdout"`` or ``"stderr"`` for a call that writes to the console, else ``None``.

    Covers ``print`` (with no ``file=``, or ``file=None``, or one of the two streams; a file or a buffer is not the console), logging
    methods (the default handler writes
    to stderr), ``sys.stdout.write``/``sys.stderr.write``, ``click.echo`` (stderr with ``err=True``)
    and ``Console().print`` (rich, stdout), under whatever name the function was imported.
    """
    name = aliases.qualified_name(call.func) or ""
    if name in _PRINTS:
        file_kw = next((kw.value for kw in call.keywords if kw.arg == "file"), None)
        if file_kw is None or (isinstance(file_kw, ast.Constant) and file_kw.value is None):
            return "stdout"
        return _CONSOLE_FILES.get(aliases.qualified_name(file_kw) or "")
    if name in _STREAM_WRITES:
        return _STREAM_WRITES[name]
    if name == "click.echo":
        err = next((kw.value for kw in call.keywords if kw.arg == "err"), None)
        return "stderr" if isinstance(err, ast.Constant) and err.value is True else "stdout"
    method = aliases.called(call)
    if method in _LOG_METHOD_NAMES and (isinstance(call.func, ast.Attribute) or name.startswith("logging.")):
        return "stderr"
    if method == "print" and isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Call):
        return "stdout" if aliases.is_called(call.func.value, "Console") else None
    return None


def _shown_parts(node: ast.expr) -> list[ast.expr]:
    """The expressions whose text *node* shows: the pieces of an f-string, both sides of ``+`` and ``%``, the template of ``.format(...)``, the elements
    of an unpacked list, both arms of ``a if test else b``."""
    if isinstance(node, ast.JoinedStr):
        return list(node.values)
    if isinstance(node, ast.FormattedValue):
        return [] if node.conversion == ord("a") else [node.value]  # f"{arrow!a}" is written in ASCII
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return [node.left, node.right]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return [node.func.value]
    if isinstance(node, ast.Starred) and isinstance(node.value, (ast.List, ast.Tuple)):
        return node.value.elts
    return [node.body, node.orelse] if isinstance(node, ast.IfExp) else []


def _literal_text(node: ast.expr, tree: ast.Module) -> list[str]:
    """Every string literal that reaches the console from one argument expression, in order, also through a name that stands for one. A call's
    result contributes nothing: its text is not known."""
    texts: list[str] = []
    todo = [node]
    seen: set[int] = set()  # ``line = line + "x"`` must end
    while todo:
        part = value_behind(todo.pop(), tree)
        if id(part) in seen:
            continue
        seen.add(id(part))
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            texts.append(part.value)
        todo.extend(reversed(_shown_parts(part)))
    return texts


def _str_arg_values(call: ast.Call, aliases: ImportAliases, tree: ast.Module) -> list[str]:
    """Every string literal that reaches the console from a call's arguments, in order: each positional
    argument, and the keywords that carry text (``sep=`` and ``end=`` of print, ``msg=`` of a logging method,
    ``message=`` of ``click.echo``).

    All of them, not just the first: `print("done", "->")` and `logger.info("x %s", "->")` reach
    the console exactly as `print("->")` does, and raise the same UnicodeEncodeError on cp1251.
    """
    out: list[str] = []
    for arg in call.args:
        out.extend(_literal_text(arg, tree))
    for kw in call.keywords:
        if kw.arg in _TEXT_KEYWORDS.get(aliases.called(call) or "", ()):
            out.extend(_literal_text(kw.value, tree))
    return out


def _has_non_ascii(s: str) -> bool:
    """True if ``s`` contains any character outside the printable-ASCII range."""
    return any(ord(c) > 127 for c in s)


def _cannot_raise(call: ast.Call) -> bool:
    """Whether the keywords of *call* set an encoding, or a way of handling errors other than raising."""
    given = {kw.arg: kw.value for kw in call.keywords}
    if final_name(call.func) == "TextIOWrapper":  # its encoding and its handling of errors can also be passed by position
        given.update(zip(("encoding", "errors"), call.args[1:]))
    errors = given.get("errors")
    return "encoding" in given or (errors is not None and not (isinstance(errors, ast.Constant) and errors.value in (None, "strict")))


def _loop_streams(tree: ast.AST, aliases: ImportAliases) -> "dict[str, list[str]]":
    """``{name -> streams}`` for ``for name in (sys.stdout, sys.stderr):``."""
    found: dict[str, list[str]] = {}
    for node in nodes_of(tree, ast.For):
        if isinstance(node.target, ast.Name) and isinstance(node.iter, (ast.Tuple, ast.List)):
            found[node.target.id] = [aliases.qualified_name(item) or "" for item in node.iter.elts]
    return found


def _live_reconfigured_streams(tree: ast.AST) -> frozenset[str]:
    """The streams (``"stdout"``/``"stderr"``) that the module really reconfigures to an encoding.

    A structural test: a ``sys.<stream>.reconfigure(...)`` call with an ``encoding=`` or ``errors=`` keyword (also on the variable of a loop over the
    streams), or an assignment to ``sys.<stream>`` of a call with such a keyword, found in the AST, so a comment, a string literal or a
    ``reconfigure(line_buffering=...)`` never counts. A call inside
    a ``def`` whose name nothing in the module references (never called, never passed on) does not run,
    so it does not count either. Calls at module level, under ``if __name__ == "__main__":``, or inside a
    called ``main()`` do count: they run before the print/log calls that follow them.
    """
    calls = [node for node in nodes_of(tree, ast.Call) if isinstance(node.func, ast.Attribute) and node.func.attr == "reconfigure" and _cannot_raise(node)]
    bound = [(target, value) for target, value in bindings(tree) if isinstance(value, ast.Call) and _cannot_raise(value)]
    if not calls and not bound:
        return frozenset()
    referenced = {n.id for n in nodes_of(tree, ast.Name)} | {n.attr for n in nodes_of(tree, ast.Attribute)}
    dead: set[int] = set()
    for function in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        if function.name not in referenced:
            dead.update(id(inner) for inner in walk_nodes(function))
    aliases = ImportAliases.from_tree(tree)
    loops = _loop_streams(tree, aliases)
    forced: set[str] = set()
    for node in calls:
        if id(node) not in dead and isinstance(node.func, ast.Attribute):
            receiver = node.func.value
            looped = loops.get(receiver.id) if isinstance(receiver, ast.Name) else None
            forced.update(looped or [aliases.qualified_name(receiver) or ""])
    for target, value in bound:
        if id(value) not in dead:
            forced.add(aliases.qualified_name(target) or "")
    return frozenset(stream for stream in ("stdout", "stderr") if f"sys.{stream}" in forced)


def _has_stdio_utf8_reconfigure(source: str) -> bool:
    """True if ``source`` really reconfigures stdout or stderr to an encoding (see
    :func:`_live_reconfigured_streams`). A file that already forces UTF-8 stdio at its own entry point
    cannot hit the ``UnicodeEncodeError`` the scanner warns about, so flagging its literals is a false
    positive. Unparsable source reconfigures nothing."""
    try:
        tree = parse_text(source)
    except SyntaxError:
        return False
    return bool(_live_reconfigured_streams(tree))


def _read_init_source(init_file: Path) -> str:
    """The file's text, or "" when it cannot be read - warned about once per path per process.

    An unreadable ``__init__.py`` is indistinguishable from one that does not reconfigure stdio,
    which silently disables this check for the whole package below it. The caller revisits the same
    parent for every module in a package, hence the once-per-path guard.
    """
    try:
        return init_file.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        if init_file not in _UNREADABLE_INIT_WARNED:
            _UNREADABLE_INIT_WARNED.add(init_file)
            logger.warning("Cannot read %s (%s); treating the package as not reconfiguring stdio.", init_file, e)
        return ""


def _ancestor_package_has_stdio_utf8_reconfigure(py: Path, root: Path, memo: Optional[dict[Path, bool]] = None) -> bool:
    """True if any ``__init__.py`` from ``py``'s own package up through ``root`` reconfigures
    stdio to UTF-8. A package ``__init__.py`` runs on the FIRST ``import <package>`` regardless
    of entry point (CLI, an API server under uvicorn, a test runner, a script that merely
    imports the package) -- so a reconfigure call there protects every module beneath it, the
    same way it protects a script's own top-level call, just triggered on import instead of on
    ``__main__``. Checked once per package directory (not every ancestor __init__.py needs its
    own separate call; the outermost one that runs first is what matters), stopping at the
    first ``__init__.py`` found reconfiguring, or at ``root`` if none do."""
    root = root.resolve()
    chain: list[Path] = []
    current = py.parent
    result = False
    while True:
        if memo is not None and current in memo:
            result = memo[current]
            break
        chain.append(current)
        init_file = current / "__init__.py"
        if init_file.is_file() and _has_stdio_utf8_reconfigure(_read_init_source(init_file)):
            result = True
            break
        if current.resolve() == root or current.parent == current:
            break
        current = current.parent
    if memo is not None:
        # every directory walked so far reaches the same first reconfiguring __init__ (or the same stop), so one answer covers the chain
        for directory in chain:
            memo[directory] = result
    return result


#: The escapes that can write a character beyond ASCII into a literal; octal ones count too.
_ESCAPE = re.compile(r"\\[xuUN0-7]")


def _all_ascii(py: Path) -> bool:
    """Whether no literal of the file can hold a character beyond ASCII."""
    source = parse_source(py)[0]
    return source.isascii() and _ESCAPE.search(source) is None


def scan_console_unicode(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find ``print(...)`` / ``logger.X(...)`` calls that write a string literal with a non-ASCII character.

    On Windows, default stdout/stderr encoding is ``cp1251``/``cp1252``; printing a fancy Unicode
    arrow, checkmark, or any non-Latin character crashes with ``UnicodeEncodeError`` -- silently
    fine on Linux/macOS dev machines, guaranteed broken on Windows. Skips files that already call
    ``sys.stdout.reconfigure(encoding=...)`` / ``sys.stderr.reconfigure(encoding=...)`` themselves
    (see :func:`_has_stdio_utf8_reconfigure`) -- the established fix for this exact failure mode,
    confirmed as this codebase's own convention across dozens of scripts -- OR whose enclosing
    PACKAGE already does so in an ``__init__.py`` up the directory chain (see
    :func:`_ancestor_package_has_stdio_utf8_reconfigure`): a library module imported as part of a
    package is exactly as protected as a script with its own top-level call, just via the
    package's own import-time guard instead of a per-file one.
    """
    found: "list[tuple[Path, Finding]]" = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None or _all_ascii(py):
            return
        src_lines = _read_src_lines(py)
        own_streams = _live_reconfigured_streams(tree)
        aliases = ImportAliases.from_tree(tree)
        rel = _rel(py, root)
        for node in nodes_of(tree, ast.Call):
            stream = _console_stream(node, aliases)
            if stream is None or stream in own_streams:
                continue  # not a console write, or this module already forces UTF-8 on the stream it writes to
            if not any(_has_non_ascii(literal) for literal in _str_arg_values(node, aliases, tree)):
                continue
            finding = Finding(
                check="console_unicode",
                severity="P2",
                file=rel,
                line=node.lineno,
                snippet=_line_text(src_lines, node.lineno),
                detail=(
                    "print()/logger.*() call emits a non-ASCII string literal; crashes with "
                    "UnicodeEncodeError on Windows cp1251/cp1252 stdout. Replace fancy characters "
                    "(arrows, checkmarks, em-dash) with ASCII equivalents."
                ),
            )
            found.append((py, finding))

    each_py_file(root, exclude_dirs, visit)
    memo: dict[Path, bool] = {}
    return [finding for py, finding in found if not _ancestor_package_has_stdio_utf8_reconfigure(py, root, memo)]
