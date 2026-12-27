"""Meta-tests read the corpus through a shared pass, never by parsing it themselves.

A meta-test that parses the sources on its own parses them again for itself and keeps the trees while it does, however cheap the shared gates beside it are. Write it as a
:class:`~py_ci_shared._core.perfile.FileCheck` instead: ``visit`` gets one parsed file, ``finish`` gives the verdict, and every check of the pass shares one parse.

Flagged in the test modules under *tests_dir*: ``ast.parse``, ``compile(..., PyCF_ONLY_AST)``, ``scan_python``, ``parse_source``, ``parse_file`` and the consumer's own *parsers*.
A snippet written in the call (a string literal, ``dedent`` of one) is a synthetic case and passes. Anything else that is right as it is, such as one named file, says so on
the line of the call::

    tree = ast.parse(CONFTEST.read_text())  # one-parse-ok: one file, not the corpus
"""

from __future__ import annotations

import ast
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ImportAliases, nodes_of
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check
from ._core.markers import has_marker
from ._core.scan import ParsedFile
from ._core.shared_helpers import argument, value_behind

__all__ = ["RULE", "assert_meta_tests_parse_once", "find_meta_tests_parsing_by_themselves"]

RULE = "meta-test-parses-by-itself"
_PARSERS = frozenset({"scan_python", "parse_source", "parse_file"})
_MARKER = "one-parse-ok"


def _is_snippet(node: Optional[ast.expr], tree: ast.Module) -> bool:
    """Whether the source to parse is written out where it is parsed, or in a name of the same scope."""
    if node is None:
        return False
    node = value_behind(node, tree)
    if isinstance(node, ast.Call) and node.args and getattr(node.func, "attr", getattr(node.func, "id", "")) == "dedent":
        node = value_behind(node.args[0], tree)
    return isinstance(node, ast.JoinedStr) or (isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)))


def _parser_of(call: ast.Call, tree: ast.Module, aliases: ImportAliases, parsers: "Collection[str]") -> Optional[str]:
    """The name of the parser *call* runs over something other than a snippet, else ``None``."""
    name = aliases.qualified_name(call) or ""
    last = name.rsplit(".", 1)[-1]
    if name == "ast.parse" or (name == "compile" and any("PyCF_ONLY_AST" in ast.dump(part) for part in [*call.args, *call.keywords])):
        return None if _is_snippet(argument(call, 0, "source"), tree) else name
    return last if last in parsers else None


def _find_check(
    tests_dir: Union[str, Path], *, parsers: Iterable[str] = (), exempt: Iterable[str] = (), min_files: int = 1, use_git: Optional[bool] = None
) -> FileCheck:
    known = _PARSERS | frozenset(parsers)
    skipped = frozenset(exempt)

    def per_file(parsed: ParsedFile) -> "Iterable[Finding]":
        if parsed.rel in skipped:
            return []
        aliases = ImportAliases.from_tree(parsed.tree)
        lines = parsed.lines
        found = []
        for call in nodes_of(parsed.tree, ast.Call):
            parser = _parser_of(call, parsed.tree, aliases, known)
            if parser is not None and not has_marker(lines, _MARKER, call.lineno, call.end_lineno):
                found.append(Finding(parsed.rel, call.lineno, RULE, f"{parser}(...) parses on its own; make this a FileCheck of the shared pass"))
        return found

    return findings_check(tests_dir, per_file, min_files=min_files, use_git=use_git)


def find_meta_tests_parsing_by_themselves(
    tests_dir: Union[str, Path], *, parsers: Iterable[str] = (), exempt: Iterable[str] = (), min_files: int = 1, use_git: Optional[bool] = None
) -> "list[Finding]":
    """Every parse of the modules under *tests_dir* that does not go through a shared pass; *exempt* holds relative paths of the modules that build the pass."""
    return run_check(_find_check(tests_dir, parsers=parsers, exempt=exempt, min_files=min_files, use_git=use_git))


def _assert_check(
    tests_dir: Union[str, Path], *, parsers: Iterable[str] = (), exempt: Iterable[str] = (), min_files: int = 1, use_git: Optional[bool] = None
) -> FileCheck:
    def report(found: "list[Finding]") -> None:
        if found:
            raise AssertionError(
                f"{len(found)} meta-test parse(s) outside the shared pass; write the check as a FileCheck (visit one file, then sum up), "
                "or `# one-parse-ok: <reason>` when it is not the corpus:\n  " + "\n  ".join(f.render() for f in found)
            )

    return _find_check(tests_dir, parsers=parsers, exempt=exempt, min_files=min_files, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_meta_tests_parse_once(
    tests_dir: Union[str, Path], *, parsers: Iterable[str] = (), exempt: Iterable[str] = (), min_files: int = 1, use_git: Optional[bool] = None
) -> None:
    """Fail on every meta-test that parses by itself."""
    run_check(_assert_check(tests_dir, parsers=parsers, exempt=exempt, min_files=min_files, use_git=use_git))
