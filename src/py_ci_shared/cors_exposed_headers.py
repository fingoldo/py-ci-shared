"""A header that a service sets for its browser client is named in ``expose_headers`` of ``CORSMiddleware``.

A browser shows a page on another origin seven headers of an answer. Every other one, ``Retry-After`` or an id of the request, is
sent, stands in the network tab, and reads as missing in the code of the page. A test without an ``Origin`` never sees that.

Only a package that uses ``CORSMiddleware`` is looked at. The names come from ``response.headers["X"] = ...``, from ``headers={...}`` of a
call whose name ends in ``Response`` or ``Exception`` (and of ``super().__init__`` in a class derived from one), and from the pairs of bytes of a raw
ASGI message. A name may be a constant of a module. Headers of requests the service sends itself are not collected, and neither are the ones a browser
reads for itself (``Vary``, ``Content-Security-Policy``, ...).

A header that the page does not need is *declined* with a reason.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple, Optional, Union

from ._core import Finding, ParsedFile, ScanResult
from ._core.assignments import ASSIGNMENTS, assigned, assigned_names
from ._core.node_index import dotted_name, nodes_of
from ._core.outcome import add_note
from ._core.perfile import FileCheck, run_check
from ._gate_run import enforce_findings

__all__ = ["REFRESH_FLAG", "assert_cors_headers_are_exposed", "find_unexposed_headers"]

GATE = "cors_exposed_headers"
REFRESH_FLAG = "--refresh-cors-exposed-headers-baseline"
RULE = "header-not-exposed"
_MIDDLEWARE = "CORSMiddleware"
_ALWAYS_SHOWN = {"cache-control", "content-language", "content-length", "content-type", "expires", "last-modified", "pragma"}
_FOR_THE_BROWSER = {
    "strict-transport-security",
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
    "content-security-policy",
    "permissions-policy",
    "vary",
    "set-cookie",
}
_PREFIXES = ("access-control-", "cross-origin-")


class _Spelled(NamedTuple):
    """A name of a header as the code has it: its text, or the constant that holds it, which may stand in another file."""

    line: int
    text: Optional[str]
    constant: str = ""

    def read(self, constants: Mapping[str, str]) -> Optional[str]:
        return constants.get(self.constant) if self.text is None else self.text


class _FileFacts(NamedTuple):
    rel: str
    uses_cors: bool
    constants: list[tuple[str, str]]
    exposed: list[_Spelled]
    set: list[_Spelled]


def _constants(files: Iterable[_FileFacts]) -> dict[str, str]:
    """``NAME -> text`` of the module constants of all files; a name with two values is left out."""
    values: dict[str, set[str]] = {}
    for file in files:
        for name, text in file.constants:
            values.setdefault(name, set()).add(text)
    return {name: next(iter(texts)) for name, texts in values.items() if len(texts) == 1}


def _constants_in(tree: ast.Module) -> list[tuple[str, str]]:
    pairs = (pair for node in tree.body for pair in assigned_names(node))
    return [(name, value.value) for name, value in pairs if isinstance(value, ast.Constant) and isinstance(value.value, str)]


def _spelled(nodes: Iterable[Optional[ast.AST]]) -> Iterator[_Spelled]:
    for node in nodes:
        line = getattr(node, "lineno", 1)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (bytes, str)):
                yield _Spelled(line, node.value.decode("latin-1") if isinstance(node.value, bytes) else node.value)
        elif isinstance(node, (ast.Name, ast.Attribute)):
            yield _Spelled(line, None, dotted_name(node).rsplit(".", 1)[-1])


def _keys(node: ast.AST) -> list[ast.AST]:
    return [key for key in node.keys if key is not None] if isinstance(node, ast.Dict) else []


def _answers(name: str) -> bool:
    return name.endswith(("Response", "Exception"))


def _set_by_calls(tree: ast.Module) -> Iterator[ast.AST]:
    own_init = set()
    for cls in nodes_of(tree, ast.ClassDef):
        if any(_answers(dotted_name(base)) for base in cls.bases):
            own_init |= {id(call) for call in nodes_of(cls, ast.Call) if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "__init__"}
    for call in nodes_of(tree, ast.Call):
        if _answers(dotted_name(call.func)) or id(call) in own_init:
            for keyword in call.keywords:
                if keyword.arg == "headers":
                    yield from _keys(keyword.value)


def _set_by_assignment(tree: ast.Module) -> Iterator[ast.AST]:
    for node in nodes_of(tree, *ASSIGNMENTS):
        for target, _ in assigned(node):
            if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Attribute) and target.value.attr == "headers":
                if "request" not in dotted_name(target.value).lower():
                    yield target.slice


def _set_raw(tree: ast.Module) -> Iterator[ast.AST]:
    for node in nodes_of(tree, ast.Tuple):
        if len(node.elts) == 2 and isinstance(node.elts[0], ast.Constant) and isinstance(node.elts[0].value, bytes):
            second = node.elts[1]
            is_bytes = isinstance(second, ast.Constant) and isinstance(second.value, bytes)
            if is_bytes or (isinstance(second, ast.Call) and getattr(second.func, "attr", "") == "encode"):
                yield node.elts[0]


def _exposed(tree: ast.Module) -> Iterator[ast.AST]:
    lists: list[ast.AST] = [k.value for call in nodes_of(tree, ast.Call) for k in call.keywords if k.arg == "expose_headers"]
    for node in nodes_of(tree, ast.Dict):
        lists += [value for key, value in zip(node.keys, node.values) if [name.text for name in _spelled([key])] == ["expose_headers"]]
    for listed in lists:
        yield from getattr(listed, "elts", [])


def _uses_cors(tree: ast.Module) -> bool:
    return any(_MIDDLEWARE in (dotted_name(part).rsplit(".", 1)[-1] for part in (call.func, *call.args)) for call in nodes_of(tree, ast.Call))


def _facts_in(file: ParsedFile) -> _FileFacts:
    tree = file.tree
    set_here = _spelled((*_set_by_assignment(tree), *_set_by_calls(tree), *_set_raw(tree)))
    return _FileFacts(file.rel, _uses_cors(tree), _constants_in(tree), list(_spelled(_exposed(tree))), list(set_here))


def _facts(root: Union[str, Path], use_git: Optional[bool]) -> tuple[list[_FileFacts], ScanResult]:
    found: list[_FileFacts] = []
    # the scan goes to the caller, who counts its files
    return run_check(FileCheck(root, lambda file: found.append(_facts_in(file)), lambda scan: (found, scan), min_files=0, use_git=use_git, keep_files=True))


def _find(files: list[_FileFacts], declined: Mapping[str, str]) -> Iterator[Finding]:
    if not any(file.uses_cors for file in files):
        return
    constants = _constants(files)
    shown = _ALWAYS_SHOWN | _FOR_THE_BROWSER | {name.lower() for name, reason in declined.items() if reason.strip()}
    for file in files:
        shown |= {text.lower() for text in (name.read(constants) for name in file.exposed) if text}
    if "*" in shown:
        return
    for file in files:
        seen: set[str] = set()
        for spelled in file.set:
            name = (spelled.read(constants) or "").lower()
            if name and name not in shown and name not in seen and not name.startswith(_PREFIXES):
                seen.add(name)
                yield Finding(file.rel, spelled.line, RULE, f"{name} is set and not in expose_headers: a page on another origin cannot read it")


def find_unexposed_headers(root: Union[str, Path], *, declined: Optional[Mapping[str, str]] = None, use_git: Optional[bool] = None) -> list[Finding]:
    """Every header that the package under *root* sets and that its CORS setting hides from a page. *declined*: ``{header: reason}``."""
    return list(_find(_facts(root, use_git)[0], declined or {}))


def assert_cors_headers_are_exposed(
    root: Union[str, Path],
    *,
    declined: Optional[Mapping[str, str]] = None,
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
) -> None:
    """Fail on a header that is set, not exposed and not *declined*."""
    files, scan = _facts(root, use_git)
    if allow_unparsed:
        scan.unparsed.clear()
    enforce_findings(
        list(_find(files, declined or {})),
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="add the header to expose_headers, or decline it with a reason",
    )
    if not any(file.uses_cors for file in files):
        add_note("no CORSMiddleware here: no header was compared")
