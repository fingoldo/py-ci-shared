"""What several gates do alike: run one reader over every file of a tree, and walk the body of one scope."""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Optional, Union

from .findings import Finding
from .node_index import child_nodes
from .scan import ParsedFile, scan_python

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
    scan = scan_python(root, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    return sorted((finding for parsed in scan for finding in per_file(parsed)), key=lambda f: (f.path, f.line))
