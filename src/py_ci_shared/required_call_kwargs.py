"""A configured call must pass one of its configured keywords.

``asyncpg.create_pool(dsn, min_size, max_size)`` without ``command_timeout`` lets one hung query hold a pool connection
forever, until the fixed-size pool starves. ``asyncpg.connect(dsn)`` waits up to 60 seconds, the library's default, and
``timeout=None`` waits without bound. Each is a call that compiles and runs, so no other gate notices it.

A rule is ``{"call": "<dotted name>", "any_of": [keywords]}``. The callee is resolved through the module's imports
(``import asyncpg as apg`` and ``from asyncpg import connect as open_conn`` both resolve). A call is accepted when it
passes at least one keyword of *any_of* by name, or unpacks ``**mapping`` (the mapping may carry it, so the gate cannot
call it missing). With ``"none_is_missing": True`` a keyword that is ``None`` (or a name bound once, to ``None``) does not
count; set it where ``None`` means "no limit". The default preset :data:`ASYNCPG` holds the two asyncpg rows; a consumer
passes its own table (``rules=[{"call": "stanza.Pipeline", "any_of": ["package"]}]``) and replaces the preset.

Accepted deliberately with ``# call-kwarg-ok: <reason>`` on the call's line or the line above. A marker with no reason is
itself a finding.

Usage::

    from py_ci_shared.required_call_kwargs import ASYNCPG, assert_required_call_kwargs

    def test_every_pool_has_a_command_timeout():
        assert_required_call_kwargs("mypackage", min_files=20)
"""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Optional, Union

from ._core.node_index import nodes_of
from ._core import Finding, ImportAliases, ParsedFile
from ._core.gate_contract import check_scan
from ._core.markers import marker_hint, marker_reason, own_lines
from ._core.shared_helpers import constant_of
from ._gate_report import collect_findings

__all__ = ["ASYNCPG", "MARKER", "RULE", "assert_required_call_kwargs", "find_required_call_kwargs"]

RULE = "required-call-kwargs"
MARKER = "call-kwarg-ok"
#: asyncpg's pool and connect functions take their timeouts as keyword-only arguments, so the keyword is the only way to set them. ``None`` is no limit.
ASYNCPG: list[dict[str, Any]] = [
    {"call": "asyncpg.create_pool", "any_of": ("command_timeout",), "none_is_missing": True},
    {"call": "asyncpg.connect", "any_of": ("timeout",), "none_is_missing": True},
]


def _table(rules: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, bool]]:
    """``{dotted callee: {keyword: None counts as missing}}``; a rule that names no call or no keyword is a usage error, not a pass."""
    table: dict[str, dict[str, bool]] = {}
    for rule in rules:
        call = str(rule.get("call", "")).strip()
        names = {str(k): bool(rule.get("none_is_missing", False)) for k in rule.get("any_of", ())}
        if not call or not names:
            raise ValueError(f"required_call_kwargs: each rule needs a call and at least one keyword, got {dict(rule)!r}")
        table.setdefault(call, {}).update(names)
    return table


def _missing(call: ast.Call, keywords: dict[str, bool], tree: ast.AST) -> Optional[str]:
    """What is wrong with *call*, or ``None`` when it passes one of *keywords* or unpacks a ``**mapping`` (``kw.arg is None``)."""
    unset: list[str] = []
    for kw in call.keywords:
        if kw.arg is None:
            return None
        if kw.arg not in keywords:
            continue
        value = constant_of(kw.value, tree) if keywords[kw.arg] else None
        if value is None or value.value is not None:
            return None
        unset.append(f"{kw.arg}=None")
    if unset:
        return f"passes {', '.join(unset)}, which sets no limit; pass a value, or forward **kwargs that carry one"
    return f"passes none of {', '.join(sorted(keywords))}; pass one of them, or forward **kwargs that carry it"


def _file_findings(parsed: ParsedFile, table: dict[str, dict[str, bool]]) -> list[Finding]:
    aliases = ImportAliases.from_tree(parsed.tree)
    out: list[Finding] = []
    for node in nodes_of(parsed.tree, ast.Call):
        qualified = aliases.qualified_name(node.func)
        keywords = table.get(qualified or "")
        problem = _missing(node, keywords, parsed.tree) if keywords else None
        if problem is None:
            continue
        reason = marker_reason(parsed.lines, MARKER, *own_lines(node))
        if not reason:
            out.append(Finding(parsed.rel, node.lineno, RULE, f"`{qualified}(...)` {problem}{marker_hint(MARKER, reason)}"))
    return out


def find_required_call_kwargs(
    root: Union[str, Path],
    *,
    rules: Optional[Sequence[Mapping[str, Any]]] = None,
    skip_dir_names: Sequence[str] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every call under *root* to a configured callee that passes none of its keywords, sorted by path and line.

    *rules* defaults to :data:`ASYNCPG`. Raises ``EmptyScanError`` below *min_files* parsed files and
    ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*)."""
    table = _table(ASYNCPG if rules is None else rules)
    found, scan = collect_findings(
        root, skip_dir_names=skip_dir_names, include_tests=include_tests, use_git=use_git, file_findings=lambda parsed: _file_findings(parsed, table)
    )
    check_scan(scan, min_files=min_files, allow_unparsed=allow_unparsed)
    return found


def assert_required_call_kwargs(
    root: Union[str, Path],
    *,
    rules: Optional[Sequence[Mapping[str, Any]]] = None,
    skip_dir_names: Sequence[str] = (),
    include_tests: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any configured call that passes none of its keywords."""
    found = find_required_call_kwargs(
        root,
        rules=rules,
        skip_dir_names=skip_dir_names,
        include_tests=include_tests,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )
    if found:
        guidance = "a call without its configured keyword runs on the library default, which the rule says is wrong for this call"
        raise AssertionError(f"{len(found)} {RULE} finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
