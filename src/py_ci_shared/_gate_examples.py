"""Gates of a repository that nobody has seen find anything: the rule ``no-example`` of :mod:`py_ci_shared.gate_rules`.

A gate that is green over the whole repository may be green because it looks at nothing. What shows that it sees is a test that hands it a violation, a snippet or a file in
``tmp_path``, and expects the finding. Such a test may stand in any module of the gates, and may try the function that judges one file instead of the whole gate.

What scans is a function that a ``SharedPass`` got, or one that lists files itself and is called by a test; a test that lists files in its own body is a scan as well,
and shows nothing unless it leaves the judging to a function that is tried. What hands its files to a gate of py-ci-shared needs no example: that gate has its own.
Functions are told by their names, over all files of the gates; a pattern in capitals (``_UNPINNED = re.compile(...)``) is a judge as well as a function is.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Iterable, Iterator
from typing import NamedTuple, Union

from ._core import ImportAliases, nodes_of
from ._core.shared_helpers import final_name
from ._core.vocabulary import FILE_LISTERS

__all__ = ["Told", "functions_in", "without_example"]

_Function = Union[ast.FunctionDef, ast.AsyncFunctionDef]
_LISTS = FILE_LISTERS | {"iterdir"}
_CORPUS = frozenset(
    {"FileCheck", "collected_over", "facts_of_files", "facts_of_texts", "findings_check", "findings_over", "listed_check", "run_check", "run_checks", "scan_python"}
    | {"text_facts", "under_check"}
)
_LOOKS = _CORPUS | frozenset({"nodes_of", "open", "parse", "parse_file", "parse_source", "read_bytes", "read_source", "read_text", "text_of", "walk"})
_MADE_UP = frozenset({"dedent", "parametrize", "pytester", "testdir", "tmp_path", "tmp_path_factory", "tmpdir"})


class Told(NamedTuple):
    """What the rule asks one function of a gate module."""

    path: str
    line: int
    name: str
    names: "tuple[str, ...]"  # that it uses
    scans: bool  # lists files itself
    registered: bool  # with a shared pass
    tries: bool  # a test that makes up an example and expects something of it
    shared: bool  # uses a gate of py-ci-shared
    looks: bool  # into the files, by itself; what only lists them for others is no gate


def _says_nothing_was_found(test: ast.expr) -> bool:
    """``not found``, ``found == []``, ``count == 0``."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return True
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.LtE, ast.Is))):
        return False
    other = test.comparators[0]
    if isinstance(other, (ast.List, ast.Tuple, ast.Set)):
        return not other.elts
    if isinstance(other, ast.Dict):
        return not other.keys
    if isinstance(other, ast.Call):
        return not other.args and final_name(other.func) in {"dict", "frozenset", "list", "set", "tuple"}
    return isinstance(other, ast.Constant) and other.value in (0, "", None, False)


def _is_pattern(name: str) -> bool:
    return name.isupper() and len(name) > 2


def _makes_up(function: _Function, names: "set[str]") -> bool:
    doc = ast.get_docstring(function, clean=False)
    if any(isinstance(given, ast.Constant) and isinstance(given.value, str) for call in nodes_of(function, ast.Call) if _tries_one(call) for given in call.args):
        return True
    return bool(names & _MADE_UP) or any(isinstance(node.value, str) and "\n" in node.value and node.value != doc for node in nodes_of(function, ast.Constant))


def _tries_one(call: ast.Call) -> bool:
    """``_UNPINNED.search("pip install x")``."""
    return isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name) and _is_pattern(call.func.value.id)


def _functions(tree: ast.Module) -> "Iterator[_Function]":
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node
        elif isinstance(node, ast.ClassDef):
            yield from (part for part in node.body if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)))


def _registered(tree: ast.Module) -> "set[str]":
    """The names in the first argument of ``checks.add(...)`` where *checks* may be a shared pass."""
    calls = (call for call in nodes_of(tree, ast.Call) if isinstance(call.func, ast.Attribute) and call.func.attr == "add" and call.args)
    return {name.id for call in calls for name in nodes_of(call.args[0], ast.Name)} if _has_a_pass(tree) else set()


def _has_a_pass(tree: ast.Module) -> bool:
    imported = {alias.asname or alias.name for node in nodes_of(tree, ast.ImportFrom) for alias in node.names}
    return any(name.lower().endswith(("pass", "gates", "checks")) for name in imported)


def _shared_gates(tree: ast.Module) -> "set[str]":
    """The names that *tree* has from the gates of py-ci-shared, whose core only helps to make one."""
    return {
        alias.asname or alias.name
        for node in nodes_of(tree, ast.ImportFrom)
        if not node.level and (node.module or "").partition(".")[0] == "py_ci_shared" and not (node.module or "").startswith("py_ci_shared._core")
        for alias in node.names
        if alias.name != "_core"
    }


def functions_in(tree: ast.Module, rel: str) -> "Iterator[Told]":
    """What *tree*, the file *rel* of the gates, tells of its functions."""
    aliases, registered, shared = ImportAliases.from_tree(tree), _registered(tree), _shared_gates(tree)
    for function in _functions(tree):
        names = {node.id for node in nodes_of(function, ast.Name)} | {node.attr for node in nodes_of(function, ast.Attribute)}
        names |= {given.arg for given in nodes_of(function, ast.arg)}
        called = list(nodes_of(function, ast.Call))
        scans = any(final_name(call.func) in _LISTS | _CORPUS or aliases.qualified_name(call) == "os.walk" for call in called)
        looks = any(final_name(call.func) in _LOOKS and aliases.qualified_name(call) != "os.walk" for call in called)
        expects = "raises" in names or any(not _says_nothing_was_found(node.test) for node in nodes_of(function, ast.Assert))
        tries = function.name.startswith("test") and expects and _makes_up(function, names)
        yield Told(rel, function.lineno, function.name, tuple(sorted(names)), scans, function.name in registered, tries, not names.isdisjoint(shared), looks)


class _Names:
    """The functions of all gate modules by their names."""

    def __init__(self, told: "Iterable[Told]") -> None:
        self.by_name: "dict[str, list[Told]]" = defaultdict(list)
        for one in told:
            self.by_name[one.name].append(one)
        self.helpers = {name for name in self.by_name if not name.startswith("test")}

    def used_by(self, names: "Iterable[str]") -> "set[str]":
        """The helpers among *names*, and those that they use in their turn."""
        found = self.helpers.intersection(names)
        pending = list(found)
        while pending:
            for one in self.by_name[pending.pop()]:
                new = self.helpers.intersection(one.names) - found
                found |= new
                pending.extend(new)
        return found

    def hands_on(self, name: str) -> bool:
        """Whether the helper *name* leaves the judging to a gate of py-ci-shared."""
        return any(one.shared for one in self.by_name[name])

    def scans(self, name: str) -> bool:
        return any(one.scans for one in self.by_name[name])


def without_example(told: "Iterable[Told]") -> "Iterator[Told]":
    """The scans among *told* of which no test shows that they find something."""
    known = _Names(told)
    tests = [one for name, ones in known.by_name.items() if name not in known.helpers for one in ones]
    tried = known.used_by(name for one in tests if one.tries for name in one.names)
    patterns = {name for one in tests if one.tries for name in one.names if _is_pattern(name)}
    called = known.helpers.intersection(name for one in tests if not one.tries for name in one.names)
    for name, ones in known.by_name.items():
        for one in ones:
            if name in known.helpers:
                if name in tried or not (one.registered or (one.scans and one.looks and name in called)):
                    continue
            elif one.tries or not one.looks or not (one.scans or any(map(known.scans, known.helpers.intersection(one.names)))):
                continue
            used = known.used_by(one.names)
            judges = {name for user in (one, *(other for helper in used for other in known.by_name[helper])) for name in user.names}
            if not (one.shared or judges & patterns or any((helper in tried and not known.scans(helper)) or known.hands_on(helper) for helper in used)):
                yield one
