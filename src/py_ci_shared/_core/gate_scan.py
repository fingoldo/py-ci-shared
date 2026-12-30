"""What several gates do alike: run one reader over every file of a tree, and walk the body of one scope."""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Optional, TypeVar, Union

from .findings import Finding
from .node_index import child_nodes
from .perfile import collected_over
from .scan import ParsedFile

_F = TypeVar("_F")
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def scope_nodes(statements: Sequence[ast.AST]) -> Iterator[ast.AST]:
    """Every node below *statements* that belongs to the same scope: a nested function or class is left out."""
    todo: list[ast.AST] = list(statements)
    while todo:
        node = todo.pop()
        if isinstance(node, _SCOPES):
            continue
        yield node
        todo.extend(child_nodes(node))


def findings_over(
    root: Union[str, Path], per_file: "Callable[[ParsedFile], list[Finding]]", *, min_files: int, allow_unparsed: bool, use_git: Optional[bool]
) -> list[Finding]:
    """What *per_file* says about each parsed file under *root*, sorted by path and line; a file that cannot be read fails unless allowed."""
    found, scan = collected_over(root, per_file, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    return sorted(found, key=lambda f: (f.path, f.line))


def findings_under(
    target: Any,
    of_file: "Callable[[ParsedFile], Iterable[_F]]",
    *,
    order: "Callable[[Any], Any]",
    min_files: int,
    allow_unparsed: bool,
    use_git: Optional[bool],
    exclude: "Iterable[str]" = (),
    unique: bool = False,
) -> "list[_F]":
    """What *of_file* reports for every Python file under *target*, sorted by *order*.

    *exclude* holds path fragments (matched against the POSIX relative path) of files to skip. A file that cannot be read or parsed raises, unless
    *allow_unparsed*, and so does a scan of fewer than *min_files* files: a gate that cannot read the code must not pass it."""
    skipped = tuple(exclude)

    def of_wanted(parsed: ParsedFile) -> "Iterable[_F]":
        return () if any(fragment in parsed.rel for fragment in skipped) else of_file(parsed)

    out, scan = collected_over(target, of_wanted, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    return sorted(set(out) if unique else out, key=order)
