"""Meta-tests read the corpus through a shared pass, never by parsing it themselves.

A meta-test that parses the sources on its own parses them again for itself and keeps the trees while it does, however cheap the shared gates beside it are. Write it as a
:class:`~py_ci_shared._core.perfile.FileCheck` instead: ``visit`` gets one parsed file, ``finish`` gives the verdict, and every check of the pass shares one parse.

Flagged in the test modules under *test_dir*: ``ast.parse``, ``compile(..., PyCF_ONLY_AST)``, ``scan_python``, ``parse_source``, ``parse_file`` and the consumer's own *parsers*.
A snippet written in the call (a string literal, ``dedent`` of one) is a synthetic case and passes. Anything else that is right as it is, such as one named file, says so on
the line of the call::

    tree = ast.parse(CONFTEST.read_text())  # one-parse-ok: one file, not the corpus
"""

from __future__ import annotations

import ast
import re
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ImportAliases, nodes_of
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check
from ._core.scan import ParsedFile

RULE = "meta-test-parses-by-itself"
_PARSERS = frozenset({"scan_python", "parse_source", "parse_file"})
_MARKER = re.compile(r"#\s*one-parse-ok:\s*\S")


def _is_snippet(node: ast.expr) -> bool:
    """Whether the source to parse is written out where it is parsed."""
    if isinstance(node, ast.Call) and node.args and getattr(node.func, "attr", getattr(node.func, "id", "")) == "dedent":
        node = node.args[0]
    return isinstance(node, ast.JoinedStr) or (isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)))


def _parser_of(call: ast.Call, aliases: ImportAliases, parsers: "Collection[str]") -> Optional[str]:
    """The name of the parser *call* runs over something other than a snippet, else ``None``."""
    name = aliases.qualified_name(call) or ""
    last = name.rsplit(".", 1)[-1]
    if name == "ast.parse" or (name == "compile" and any("PyCF_ONLY_AST" in ast.dump(part) for part in [*call.args, *call.keywords])):
        return None if call.args and _is_snippet(call.args[0]) else name
    return last if last in parsers else None


def _find_check(
    test_dir: Union[str, Path], *, parsers: Iterable[str] = (), exempt: Iterable[str] = (), min_files: int = 1, use_git: Optional[bool] = None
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
            parser = _parser_of(call, aliases, known)
            if parser is not None and not any(_MARKER.search(line) for line in lines[call.lineno - 1 : (call.end_lineno or call.lineno)]):
                found.append(Finding(parsed.rel, call.lineno, RULE, f"{parser}(...) parses on its own; make this a FileCheck of the shared pass"))
        return found

    return findings_check(test_dir, per_file, min_files=min_files, use_git=use_git)


def find_meta_tests_parsing_by_themselves(
    test_dir: Union[str, Path], *, parsers: Iterable[str] = (), exempt: Iterable[str] = (), min_files: int = 1, use_git: Optional[bool] = None
) -> "list[Finding]":
    """Every parse of the modules under *test_dir* that does not go through a shared pass; *exempt* holds relative paths of the modules that build the pass."""
    return run_check(_find_check(test_dir, parsers=parsers, exempt=exempt, min_files=min_files, use_git=use_git))


def _assert_check(
    test_dir: Union[str, Path], *, parsers: Iterable[str] = (), exempt: Iterable[str] = (), min_files: int = 1, use_git: Optional[bool] = None
) -> FileCheck:
    def report(found: "list[Finding]") -> None:
        if found:
            raise AssertionError(
                f"{len(found)} meta-test parse(s) outside the shared pass; write the check as a FileCheck (visit one file, then sum up), "
                "or `# one-parse-ok: <reason>` when it is not the corpus:\n  " + "\n  ".join(f.render() for f in found)
            )

    return _find_check(test_dir, parsers=parsers, exempt=exempt, min_files=min_files, use_git=use_git).then(report)


@checked_per_file(_assert_check)
def assert_meta_tests_parse_once(
    test_dir: Union[str, Path], *, parsers: Iterable[str] = (), exempt: Iterable[str] = (), min_files: int = 1, use_git: Optional[bool] = None
) -> None:
    """Fail on every meta-test that parses by itself."""
    run_check(_assert_check(test_dir, parsers=parsers, exempt=exempt, min_files=min_files, use_git=use_git))
