"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

from .._core.node_index import nodes_of
from .._core.shared_helpers import argument, constant_of, text_of, value_behind
from ._base import _rel, Finding, is_test_file, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse

__all__ = ["scan_lazy_log_assertion"]

# --- asserting a FORMATTED string against a lazily-formatted log record ------------------------
#
# Production logs `log.warning("%s: reached only %d/%d", label, reached, total)`. A test replaces
# `log` with a MagicMock and asserts `"reached only 0/3" in str(log.warning.call_args)`. That can
# never match: `%`-formatting is deferred until a handler emits the record, so the numbers live in
# `call_args.args[2:]` and never appear in the format string.
#
# The test then passes for the only reason a never-matching `in` can pass -- it doesn't, unless the
# assertion is `not in`, or the list comprehension it feeds comes back empty and the test asserts
# on emptiness. Either way it stops observing what it names.
#
# The discriminator is cheap and almost noise-free: a digit. Lazy `%`-formatting means digits
# essentially never appear in a format STRING -- they appear in the arguments. So an asserted
# literal that contains a digit, matched against a mock logger's call record, is either this bug or
# a format string that genuinely carries a digit ("HTTP 429 from %s"), and the second case is
# excluded by checking the package's actual format strings.

_LOG_LEVELS = {"debug", "info", "warning", "error", "exception", "critical", "log"}

# `call_args`, `call_args_list`, `mock_calls` -- the record of what a mock was called with.
_CALL_RECORD_ATTRS = {"call_args", "call_args_list", "mock_calls", "call_count"}

_HAS_DIGIT = re.compile(r"\d")

#: Stands for a value that the code writes into the message itself, before the logger sees it.
_RENDERED = "\x00"
_PERCENT_FIELD = re.compile(r"%(?:\(\w+\))?[-#0 +]*[\d*]*(?:\.[\d*]+)?[hlL]?[a-zA-Z]")
_BRACE_FIELD = re.compile(r"\{[^{}]*\}")


def _message_template(message: ast.expr, tree: ast.Module) -> str:
    """The text of a log message, ``\\x00`` for each value that an f-string, ``+``, ``%`` or ``.format(...)`` writes into it before the call."""
    message = value_behind(message, tree)
    if isinstance(message, ast.BinOp) and isinstance(message.op, ast.Mod):
        return _PERCENT_FIELD.sub(_RENDERED, text_of(message.left, tree, unknown=_RENDERED) or "")
    if isinstance(message, ast.Call) and isinstance(message.func, ast.Attribute) and message.func.attr == "format":
        return _BRACE_FIELD.sub(_RENDERED, text_of(message.func.value, tree, unknown=_RENDERED) or "")
    return text_of(message, tree, unknown=_RENDERED) or ""


def _format_strings(tree: ast.Module) -> tuple[set[str], list[str]]:
    """The logger message formats of one file, split by WHEN they are formatted.

    Returns (lazy `%`-style formats, eager templates with ``\\x00`` for each value the code writes into the text itself).

    The distinction is the whole rule. `log.warning("%s: only %d", a, b)` defers formatting,
    so the values never reach the record. `log.warning(f"{a}: only {b}")` formats EAGERLY,
    so they do -- and an assertion on the rendered text is correct there. Lumping the two
    together reported two honest f-string assertions as bugs on the first real run.
    """
    formats: set[str] = set()
    eager: list[str] = []
    for node in nodes_of(tree, ast.Call):
        if not isinstance(node.func, ast.Attribute) or node.func.attr not in _LOG_LEVELS:
            continue
        # `logger.log(LEVEL, fmt, ...)` puts the level first: the format string is args[1].
        # Harvesting args[0] there collected the level object as a "format", so the real format
        # was never known and every assertion against it was reported.
        message = argument(node, 1 if node.func.attr == "log" else 0, "msg")
        template = _message_template(message, tree) if message is not None else ""
        if _RENDERED in template:
            eager.append(template)
        elif template:
            formats.add(template)
    return formats, eager


def _could_be_an_eager_rendering(literal: str, eager: list[str]) -> bool:
    """Could *literal* appear in some f-string's rendered output?

    An f-string renders its literal parts with values spliced between them, so an asserted
    string that spans an interpolation -- "Found 2 on-disk checkpoint" against
    f"Found {n} on-disk checkpoint(s)" -- matches no single part while being perfectly
    correct. Fragments of the literal, in order, are what has to line up.
    """
    fragments = [f for f in re.split(r"\d+", literal) if len(f.strip()) > 2]
    if not fragments:
        return False
    for template in eager:
        cursor = 0
        for fragment in fragments:
            found = template.find(fragment, cursor)
            if found < 0:
                break
            cursor = found + len(fragment)
        else:
            return True
    return False


def _touches_a_log_record(node: ast.AST) -> str | None:
    """Name the mock-logger call record this expression reaches, or None.

    Requires BOTH a logger level and a call-record attribute in the same expression, so
    `log.warning.call_args` matches and a bare `mock.call_args` on some unrelated mock does not.
    """
    attrs = {n.attr for n in nodes_of(node, ast.Attribute) if isinstance(n, ast.Attribute)}
    record = attrs & _CALL_RECORD_ATTRS
    if record and (attrs & _LOG_LEVELS):
        return sorted(record)[0]
    return None


_UNITTEST_ASSERTIONS = frozenset({"assertIn", "assertNotIn", "assertTrue", "assertFalse", "assertEqual", "assertNotEqual"})


def _assertion_expression(node: ast.AST) -> ast.expr | None:
    """The expression an assertion tests, for both the `assert` statement and unittest's methods.

    A suite written with `self.assertIn('reached only 0/3', str(log.warning.call_args))` carries
    exactly the defect this rule names, and reading only `ast.Assert` never saw it.
    """
    if isinstance(node, ast.Assert):
        return node.test
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _UNITTEST_ASSERTIONS and node.args:
        return node
    return None


def _asserted_literals(test: ast.AST, tree: ast.Module) -> list[str]:
    """String literals this assertion compares against something."""
    compared: list[ast.expr] = []
    for node in nodes_of(test, ast.Compare, ast.Call):
        if isinstance(node, ast.Compare):
            compared += [node.left, *node.comparators]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _UNITTEST_ASSERTIONS:
            compared += node.args
    constants = [constant_of(side, tree) for side in compared]
    return [constant.value for constant in constants if constant is not None and isinstance(constant.value, str)]


def _reads_as_a_rendered_message(literal: str) -> bool:
    """True for message text with a digit in it: what an assertion on a rendered log line would look for."""
    # The literal must carry MESSAGE text, not just a value. `"j1"` is a job id the
    # test supplied, and production logs it through an f-string, so it genuinely is
    # in `args[0]`. Only a literal that also contains static prose can be the "I
    # expected the format to be rendered" mistake this rule is about.
    return _HAS_DIGIT.search(literal) is not None and any(len(f.strip()) > 2 for f in re.split(r"\d+", literal))


def _is_unrenderable_literal(literal: str, formats: set[str], eager: list[str]) -> bool:
    """True when no log record could ever contain *literal*, a message with a digit."""
    if any(literal in fmt for fmt in formats):
        return False  # a lazy format really does carry this text, digit and all
    return not _could_be_an_eager_rendering(literal, eager)  # an f-string renders its values, so the assertion can match


def _asserted_on_log_records(tree: ast.Module) -> "Iterator[tuple[str, str, int]]":
    """``(literal, call record, line)`` for each rendered message that a test file asserts to be in the call record of a mock logger."""
    for node in nodes_of(tree, ast.Assert, ast.Call):
        # `assert x in y` and the unittest spelling `self.assertIn(x, y)` state the same thing.
        expression = _assertion_expression(node)
        record = None if expression is None else _touches_a_log_record(expression)
        if expression is not None and record is not None:
            line: int = getattr(node, "lineno", expression.lineno)
            yield from ((literal, record, line) for literal in _asserted_literals(expression, tree) if _reads_as_a_rendered_message(literal))


def scan_lazy_log_assertion(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find assertions matching a formatted string against a lazily-formatted log record.

    `log.warning("%s: reached only %d/%d", label, r, t)` puts the numbers in `call_args.args[2:]`,
    never in the format string, so `"reached only 0/3" in str(log.warning.call_args)` cannot match.

    Reported when the asserted literal contains a DIGIT -- lazy `%`-formatting means digits live in
    the arguments, not the format -- and no logger format string in the package contains that
    literal. The second clause excludes the honest case of a format that really does carry a digit,
    such as `"HTTP 429 from %s"`.

    The fix is to read the arguments: `c.args[0]` for the format, `c.args[2]` for the value.
    """
    formats: set[str] = set()
    eager: list[str] = []
    asserted: "list[tuple[str, str, str, int, str]]" = []

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        lazy_here, eager_here = _format_strings(tree)
        formats.update(lazy_here)
        eager.extend(eager_here)
        if is_test_file(py, root):
            rel = _rel(py, root)
            asserted.extend((literal, record, rel, line, _line_text(_read_src_lines(py), line)) for literal, record, line in _asserted_on_log_records(tree))

    each_py_file(root, exclude_dirs, visit)

    return [
        Finding(
            check="lazy_log_assertion",
            severity="P2",
            file=rel,
            line=line,
            snippet=snippet,
            detail=(
                f"asserts the literal {literal!r} against `{record}`, but no logger "
                "format string in this package contains it and it carries a digit -- "
                "`%`-formatting is deferred, so the values live in the call's ARGS and "
                "never in the format. Read `c.args[0]` for the format and `c.args[N]` "
                "for the value instead."
            ),
        )
        for literal, record, rel, line, snippet in asserted
        if _is_unrenderable_literal(literal, formats, eager)
    ]
