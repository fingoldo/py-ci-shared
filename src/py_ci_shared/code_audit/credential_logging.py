"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import re
from collections.abc import Sequence
from pathlib import Path

from .._core.shared_helpers import constant_of
from .._core.unparse import unparse_stable
from ._base import walk_tree, Finding, _DEFAULT_EXCLUDE_DIRS, _iter_py_files, _line_text, _read_src_lines, _safe_parse, walk_nodes, is_line_exempt
from .._core.vocabulary import SERIOUS_LOG_METHODS

__all__ = ["scan_credential_shaped_log_args"]

# --- credential-shaped value reaching a logger call ------------------------
#
# Class of bug found repeatedly in the 2026-07-21 security audit: web.py's report_params()
# logged full proxies/headers at INFO with NO redaction gate, even though the very same file's
# handle_blocking() (a few lines away) explicitly does `.split("@")[1]` before logging a proxy
# URL -- proof the author knew the risk in one place but not the other (Critical). logginglib.py's
# `special_vars` were excluded from one log dict key but copied unredacted into another
# ("relocation, not redaction" -- Medium).

# Segment boundaries, not `\b`: `_` is a word character, so `\bpassword\b` never matched inside
# `db_password` -- and snake_case compounds (`db_password`, `auth_token`, `user_api_key`,
# `proxy_url`) are how credentials are actually named. `bypass` still does not match, because
# the character before `pass` there is alphanumeric.
_CREDENTIAL_NAME_RE = re.compile(
    r"(?i)(?:^|[^A-Za-z0-9])("
    r"proxy|proxies|password|passwords|passwd|pass|pwd|auth|authorization|token|tokens|jwt|"
    r"credential|credentials|secret|secrets|api_key|apikey|api_keys|private_key|cookie|cookies"
    r")(?:[^A-Za-z0-9]|$)"
)
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_REDACT_HINT_RE = re.compile(r"(?i)redact|mask|sanitiz|\.split\(.@.\)|scrub")
# How many lines above a log call are searched for an assignment of a redacted copy (code only).
_REDACT_ASSIGN_WINDOW = 4


# Words that make a ``token``/``tokens`` name a COUNT or a delimiter of text, not an authentication token: ``max_tokens``,
# ``input_tokens``, ``total_prompt_tokens``, ``reasoning_tokens``, ``end_token``. A name with none of them (``auth_token``,
# ``token``, ``api_token``) is still a credential name.
_TOKEN_COUNT_WORDS = frozenset(
    {"max", "min", "input", "output", "prompt", "completion", "total", "reasoning", "cached", "num", "count", "end", "start", "stop", "special", "budget"}
)
_NAME_SEGMENT_SPLIT = re.compile(r"[^a-z0-9]+")


def _is_credential_name(name: str) -> bool:
    """Vocabulary match on a name, after splitting camelCase (``apiKey`` -> ``api_Key``).

    ``token``/``tokens`` alone is not enough when the name also carries a counting word (see ``_TOKEN_COUNT_WORDS``): an LLM's
    ``max_tokens`` is a number, not a secret.
    """
    snake = _CAMEL_BOUNDARY.sub("_", name)
    found = _CREDENTIAL_NAME_RE.search(snake)
    if found is None:
        return False
    if found.group(1).lower() in ("token", "tokens") and _TOKEN_COUNT_WORDS & set(_NAME_SEGMENT_SPLIT.split(snake.lower())):
        return False
    return True


def _credential_names_in(arg: ast.AST, tree: ast.Module) -> set[str]:
    """Credential-shaped names reachable from one logged argument expression.

    Covers a bare Name or attribute, a name inside an f-string or a ``.format``/``%`` operand (any
    Name/Attribute in the expression tree), a string key read by subscript (``d["password"]``) or
    ``d.get("api_key")``, and a string key of a dict literal (``extra={"token": t}``). A plain
    string literal that is only a message is never inspected: ``"password reset sent"`` is prose.
    """
    out: set[str] = set()
    for node in walk_nodes(arg):
        keys: Sequence[ast.AST | None] = ()  # the key expressions this node contributes (string keys only)
        if isinstance(node, ast.Name) and _is_credential_name(node.id):
            out.add(node.id)
        elif isinstance(node, ast.Attribute) and _is_credential_name(node.attr):
            out.add(node.attr)
        elif isinstance(node, ast.Subscript):
            keys = [node.slice]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            keys = node.args[:1]
        elif isinstance(node, ast.Dict):
            keys = list(node.keys)
        for key in keys:
            text = constant_of(key, tree)
            if text is not None and isinstance(text.value, str) and _is_credential_name(text.value):
                out.add(text.value)
    return out


def _str_constant(node: ast.AST | None) -> str | None:
    """The value of a string-literal node, else ``None``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _redacting_assignments(tree: ast.AST) -> "list[tuple[int, str]]":
    """``(line, name)`` for every name bound to a redaction call or split (code, never comments)."""
    return [
        (node.lineno, target.id if isinstance(target, ast.Name) else target.attr)
        for node in walk_tree(tree)
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None and _REDACT_HINT_RE.search(unparse_stable(node.value))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, (ast.Name, ast.Attribute))
    ]


def _dumps_kwargs(arg: ast.AST) -> bool:
    """True if ``arg`` is built by a loop over ``kwargs.items()``: whatever the caller passed is written out."""
    return any(
        isinstance(node, ast.comprehension)
        and isinstance(node.iter, ast.Call)
        and isinstance(node.iter.func, ast.Attribute)
        and node.iter.func.attr == "items"
        and isinstance(node.iter.func.value, ast.Name)
        and node.iter.func.value.id == "kwargs"
        for node in walk_nodes(arg)
    )


def _kwargs_dump_calls(tree: ast.AST) -> "set[int]":
    """``id`` of every call that is handed a variable holding a dump of ``kwargs``, built earlier in the same function."""
    found: set[int] = set()
    for function in walk_tree(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes = list(walk_nodes(function))
        dumped: set[str] = set()
        for node in sorted((n for n in nodes if isinstance(n, ast.Assign)), key=lambda n: n.lineno):
            holds = _dumps_kwargs(node.value) or any(isinstance(n, ast.Name) and n.id in dumped for n in walk_nodes(node.value))
            if holds and not _REDACT_HINT_RE.search(unparse_stable(node.value)):
                dumped.update(target.id for target in node.targets if isinstance(target, ast.Name))
        found.update(id(node) for node in nodes if isinstance(node, ast.Call) and any(isinstance(arg, ast.Name) and arg.id in dumped for arg in node.args))
    return found


def _unredacted_names(call: ast.Call, assignments: "list[tuple[int, str]]", tree: ast.Module) -> set[str]:
    """The credential names that reach the log in clear: each argument is judged by itself, and a name is cleared by a redacted
    copy bound to it in the few lines above the call."""
    names: set[str] = set()
    for arg in [*call.args, *(keyword.value for keyword in call.keywords)]:
        if _REDACT_HINT_RE.search(unparse_stable(arg)):
            continue
        names |= _credential_names_in(arg, tree)
        if _dumps_kwargs(arg):
            names.add("kwargs")
    return names - {name for line, name in assignments if call.lineno - _REDACT_ASSIGN_WINDOW <= line < call.lineno}


_LOG_METHODS = SERIOUS_LOG_METHODS | {"debug", "info", "warn", "log"}


def _is_logger_receiver(receiver: ast.expr) -> bool:
    """Whether ``receiver`` in ``<receiver>.info(...)`` names a logger.

    Same rule as ``log_throttle._is_log_call``: any name ENDING in `log`/`logger`, and attribute
    receivers too. Requiring the literal names `logger`/`log`/`logging` skipped `self.logger`,
    `self._log` and `LOGGER` -- and this scanner is the security-adjacent one of the pair.
    """
    if isinstance(receiver, ast.Name):
        name = receiver.id
    elif isinstance(receiver, ast.Attribute):
        name = receiver.attr
    else:
        return False
    low = name.lower()
    return low.endswith("log") or low.endswith("logger") or low == "logging" or low.startswith("logger_")


def scan_credential_shaped_log_args(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find ``logger.<level>(...)`` calls whose arguments include a variable/attribute whose
    NAME matches a credential-shaped vocabulary (proxy, password, token, auth, secret, api_key,
    cookie, credential), with no redaction hint (``.split("@")``, a name/call containing
    redact/mask/sanitize/scrub) in that argument or in the assignment of that name just above; and calls
    that write out a loop over ``kwargs.items()``.

    The credential vocabulary is matched on SEGMENT boundaries, so snake_case compounds
    (``db_password``, ``auth_token``, ``user_api_key``) match as well as bare names, and the logger
    receiver is recognised by suffix (``self.logger``, ``self._log``, ``LOGGER``), not by an exact
    name.

    Deliberately name-based (not value/type-based -- statically impossible in general) and
    therefore prone to false positives on legitimately-safe values whose name happens to match
    (e.g. ``token_type``) -- use the baseline mechanism liberally.

    Severity: P2 (a real, if noisy, security-adjacent signal -- credential-shaped values in log
    output are exactly the shape of two confirmed findings in the 2026-07-21 audit).
    """
    findings: list[Finding] = []
    for py in _iter_py_files(root, exclude_dirs):
        tree = _safe_parse(py)
        if tree is None:
            continue
        src_lines = _read_src_lines(py)
        rel = py.relative_to(root).as_posix()
        assignments = _redacting_assignments(tree)
        dumps = _kwargs_dump_calls(tree)
        for node in walk_tree(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _LOG_METHODS):
                continue
            if not _is_logger_receiver(node.func.value):
                continue
            credential_names = _unredacted_names(node, assignments, tree) | ({"kwargs"} if id(node) in dumps else set())
            if not credential_names or is_line_exempt(src_lines, node.lineno, "credential_shaped_log_arg"):
                continue
            line_text = _line_text(src_lines, node.lineno)
            names = ", ".join(sorted(credential_names))
            findings.append(
                Finding(
                    check="credential_shaped_log_arg",
                    severity="P2",
                    file=rel,
                    line=node.lineno,
                    snippet=line_text,
                    detail=(
                        f"logger call passes credential-shaped value(s) ({names}) with no redaction "
                        "hint nearby (.split('@'), redact/mask/sanitize) -- confirm this doesn't leak "
                        "a plaintext credential into logs."
                    ),
                )
            )
    return findings
