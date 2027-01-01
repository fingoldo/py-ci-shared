"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from .._core.node_index import nodes_of
from .._core.source import resolve_cached
from .._core.aliases import ImportAliases
from .._core.shared_helpers import argument, constant_of

from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, is_line_exempt

__all__ = ["DEFAULT_CREDENTIAL_KEYWORDS_RE", "scan_duplicate_credential_regex"]

# Default canonical-module candidates: a project designates its own single
# source of truth for credential-shaped regexes (e.g. "secrets_scrub.py") via
# the ``canonical_module_rel_paths`` kwarg. No default file name is assumed
# repo-wide -- every project names this module differently (or doesn't have
# one yet, in which case every hit is worth reviewing).
DEFAULT_CREDENTIAL_KEYWORDS_RE = re.compile(
    r"password|passwd|api[_-]?key|secret|credential|authorization|bearer|\btoken\b",
    re.IGNORECASE,
)


def scan_duplicate_credential_regex(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
    canonical_module_rel_paths: frozenset[str] = frozenset(),
    credential_keywords_re: re.Pattern[str] = DEFAULT_CREDENTIAL_KEYWORDS_RE,
) -> list[Finding]:
    """Find ``re.compile(...)`` calls whose pattern string contains a
    credential-shaped keyword (password/token/secret/api_key/credential/
    authorization/bearer), OUTSIDE the project's designated canonical
    scrubber module(s).

    The same "redact a secret-shaped substring before logging/persisting
    it" problem tends to get solved independently, and non-identically, in
    multiple places once a codebase has more than one logging/persistence
    call site touching potentially-sensitive data -- coverage then silently
    drifts between the copies (one gets a new pattern added, the others
    don't). A single canonical module, with every OTHER file importing from
    it instead of defining its own ``re.compile(...)``, is the fix; this
    scanner is the tripwire against the drift starting over.

    ``canonical_module_rel_paths`` (relative to ``root``, e.g.
    ``frozenset({"secrets_scrub.py"})``) is the project's own designated
    module(s) -- calls inside those are never flagged (that's WHERE new
    patterns belong). A project with no canonical module yet gets every
    credential-shaped regex flagged, surfacing the duplication this check
    exists to prevent so one can be designated.

    A regex matching a credential-shaped keyword for a DIFFERENT purpose
    than redaction (e.g. a prompt-injection/data-exfiltration ATTEMPT
    DETECTOR scanning untrusted text for social-engineering phrases like
    "please share your api key") is a legitimate false positive -- grandfather
    it via the baseline, same as any other reviewed finding in this package's
    convention, rather than loosening the keyword list.

    Severity: P2 (redaction-coverage drift risk, not an immediate leak --
    each individual copy may still work today).
    """
    canonical_paths = frozenset((root / rel).resolve() for rel in canonical_module_rel_paths)
    findings: list[Finding] = []

    def visit(py: Path) -> None:
        if canonical_paths and resolve_cached(py) in canonical_paths:
            return
        tree = _safe_parse(py)
        if tree is None:
            return
        src_lines = _read_src_lines(py)
        rel = _rel(py, root)
        aliases = ImportAliases.from_tree(tree)
        for node in nodes_of(tree, ast.Call):
            if (isinstance(node.func, ast.Attribute) and node.func.attr != "compile") or aliases.qualified_name(node.func) != "re.compile":
                continue
            given = argument(node, 0, "pattern")
            text = constant_of(given, tree) if given is not None else None
            if text is None or not isinstance(text.value, str):
                continue
            pattern = text.value
            if not credential_keywords_re.search(pattern):
                continue
            # A pattern that sorts words rather than scrubbing a secret is a reviewed false positive; its line says why.
            if is_line_exempt(src_lines, node.lineno, "duplicate_credential_regex"):
                continue
            findings.append(Finding(
                check="duplicate_credential_regex",
                severity="P2",
                file=rel,
                line=node.lineno,
                snippet=_line_text(src_lines, node.lineno),
                detail=(
                    f"re.compile({pattern!r}) matches a credential-shaped keyword outside the "
                    "designated canonical scrubber module -- move it there (union it into an "
                    "existing pattern, or add a new one) and import from there instead, or "
                    "grandfather this exact finding if it's a reviewed false positive (a "
                    "different-purpose regex that happens to match a credential-shaped keyword), "
                    "or put `# audit-exempt: duplicate_credential_regex -- <reason>` on its line."
                ),
            ))

    each_py_file(root, exclude_dirs, visit)
    return findings
