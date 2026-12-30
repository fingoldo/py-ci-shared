"""A command that takes an ``argv`` parameter and is started without one reads ``sys.argv``, so its options work in a shell too.

``def main(argv=None): check = argv == ["--check"]``, started as ``main()``, never learns what the user typed: the option does nothing, and a misspelled one is
no error. The tests hand the list over themselves (``main(["--check"])``), so they pass. ``install_safe_hook --check`` patched the hook that it should only
have looked at, and ``setup_env`` acted whatever it was told (audit 2026-12-22).

An entry point is a function that a module starts without an argument under ``if __name__ == "__main__":`` (in a ``__main__.py`` anywhere at its top level),
plain or as ``sys.exit(main())`` or ``asyncio.run(main())``, whether it is defined there or imported from another module of the tree; and a target of
``[project.scripts]`` or ``[project.gui-scripts]`` in the ``pyproject.toml`` of *root* or of the directory above it (*pyproject* names another one).

Reported: an entry point that uses its parameter for the command line (``argv``, ``args``, ``arguments``, ``cli_args``, ``command_line``, with a default)
though nothing puts ``sys.argv`` into it. Something does when the function

* reads ``sys.argv``, itself or in a function of its module that it calls;
* hands on the ``None`` it was started with: to ``parse_args`` and its kin, which read ``sys.argv`` then, to a function of its module that does one of these
  things, or to a function from elsewhere, which is not looked into. ``list(argv) if argv is not None else None`` is still that ``None``;
  ``parse_args(argv or [])`` and a default of ``()`` hand on an empty list.

A decorated function (``@click.command()``) is not judged: the decorator may read the command line. A parameter without a default is an error of its own at
the first start.

Accepted deliberately with ``# argv-ok: <reason>`` on the ``def`` line or the line above it.

Usage in a consumer's meta test::

    from py_ci_shared.entry_points_read_argv import assert_entry_points_read_argv

    def test_commands_read_their_command_line():
        assert_entry_points_read_argv(REPO_ROOT, min_files=20)
"""

from __future__ import annotations

import ast
import builtins
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

from ._core import DEFAULT_EXCLUDE, Baseline, CorpusError, Finding, ImportAliases, ParsedFile, nodes_of, read_source, relative_posix
from ._core.aliases import file_in_tree, package_of
from ._core.markers import marker_hint, marker_reason
from ._core.perfile import collected_over
from ._core.scan import record_files_read
from ._core.shared_helpers import ASSIGNMENTS, argument, assigned, final_name, head_name, is_main_guard, true_when_none
from ._core.source import spelled_out
from ._core.documents import toml_of

__all__ = ["MARKER", "RULE", "assert_entry_points_read_argv", "find_entry_points_read_argv"]

RULE = "entry-ignores-argv"
MARKER = "argv-ok"

_ARGV_PARAMETER_NAMES = frozenset({"argv", "args", "arguments", "cli_args", "command_line", "cmdline"})
_PARSERS = frozenset({"parse_args", "parse_known_args", "parse_intermixed_args", "parse_known_intermixed_args"})
#: Calls that take a list and read no command line: builtins, methods of strings and containers, logging.
_NO_READERS = frozenset(name for owner in (builtins, str, list, dict) for name in dir(owner)) | {"critical", "debug", "error", "exception", "info", "log", "warning"}

_Function = Union[ast.FunctionDef, ast.AsyncFunctionDef]


def _is_none(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _stays_none(value: ast.expr, names: "set[str]") -> bool:
    """Whether *value* can be ``None`` when *names* are: such a name, ``list(argv) if argv is not None else None``, ``argv and list(argv)``."""
    if isinstance(value, ast.IfExp):
        body = true_when_none(value.test, names)
        arms = [value.body, value.orelse] if body is None else [value.body if body else value.orelse]
        return any(_is_none(arm) or _stays_none(arm, names) for arm in arms)
    if isinstance(value, ast.BoolOp):
        parts = value.values[:1] if isinstance(value.op, ast.And) else value.values
        return all(_is_none(part) or _stays_none(part, names) for part in parts)
    return isinstance(value, ast.Name) and value.id in names


def _started(parsed: ParsedFile) -> "Iterator[ast.Call]":
    """The calls without an argument that run when the file is started as a script."""
    whole = parsed.path.name == "__main__.py"
    for stmt in parsed.tree.body:
        if is_main_guard(stmt) or (whole and not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))):
            yield from (c for c in nodes_of(stmt, ast.Call) if all(map(_is_none, [*c.args, *(k.value for k in c.keywords)])))


def _functions(tree: ast.Module) -> "dict[str, _Function]":
    return {stmt.name: stmt for stmt in tree.body if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))}


@dataclass(frozen=True)
class _File:
    """What one file says about entry points."""

    path: Path
    rel: str
    imports: "dict[str, str]"  # local name -> what it stands for
    starts_own: "list[str]"  # its own functions that run when it is started as a script
    starts_other: "list[tuple[str, str]]"  # (module, function) of the others


def _file_of(parsed: ParsedFile, root: Path) -> _File:
    aliases = ImportAliases.from_tree(parsed.tree, package=package_of(parsed.path, root, root.name))
    file = _File(parsed.path, parsed.rel, dict(aliases.mapping), [], [])
    if parsed.path.name != "__main__.py" and "__name__" not in spelled_out(parsed.source):
        return file
    for call in _started(parsed):
        if isinstance(call.func, ast.Name) and not aliases.is_imported(call.func.id):
            file.starts_own.append(call.func.id)
        else:
            module, _, function = (aliases.qualified_name(call.func) or "").rpartition(".")
            file.starts_other.append((module, function))
    return file


class _Entries:
    """The entry points of a tree: the path of a file -> the names of its functions that are started without an argument."""

    def __init__(self, root: Path, files: "list[_File]", pyproject: Optional[Path]) -> None:
        self.root = root
        self.names: "dict[str, set[str]]" = {}
        for spec in _scripts(pyproject) if pyproject is not None else ():
            self._add(*spec)
        for file in files:
            if file.starts_own:
                self.names.setdefault(file.rel, set()).update(file.starts_own)
            for spec in file.starts_other:
                self._add(*spec)
        for file in files:
            if file.rel in self.names:
                self._follow_imports(file)

    def _add(self, module: str, function: str) -> None:
        file = file_in_tree(module, self.root) if module else None
        if file is not None:
            self.names.setdefault(relative_posix(file, self.root), set()).add(function)

    def _follow_imports(self, file: _File) -> None:
        """A console script may name ``pkg:main`` where ``pkg/__init__.py`` only imports ``main``."""
        for name in sorted(self.names[file.rel] & set(file.imports)):
            module, _, function = file.imports[name].rpartition(".")
            self._add(module, function)


def _scripts(pyproject: Path) -> "Iterator[tuple[str, str]]":
    """``(module, function)`` of every console script that *pyproject* declares."""
    try:
        project = toml_of(read_source(pyproject)).get("project", {})
    except ValueError as exc:
        raise CorpusError(f"{pyproject}: {exc}") from exc
    for table in ("scripts", "gui-scripts"):
        for spec in project.get(table, {}).values():
            module, _, function = str(spec).split("[")[0].strip().partition(":")
            yield module.strip(), function.strip()


def _command_line(function: _Function) -> "Optional[tuple[str, bool]]":
    """The parameter that stands for the command line, and whether its default is ``None``; None when there is none, or none with a default."""
    a = function.args
    places = [*a.posonlyargs, *a.args]
    defaults = [*zip(places[len(places) - len(a.defaults) :], a.defaults), *zip(a.kwonlyargs, a.kw_defaults)]
    return next(((arg.arg, _is_none(value)) for arg, value in defaults if value is not None and arg.arg.lstrip("_") in _ARGV_PARAMETER_NAMES), None)


def _only_for_a_value(test: ast.expr, name: str) -> bool:
    """``if argv is not None:``, ``if isinstance(argv, str):``: a branch that does not run while the parameter is ``None``."""
    if isinstance(test, ast.Call) and final_name(test.func) == "isinstance":
        return bool(test.args) and isinstance(test.args[0], ast.Name) and test.args[0].id == name
    if isinstance(test, ast.Compare) and isinstance(test.ops[0], ast.IsNot):
        return isinstance(test.left, ast.Name) and test.left.id == name and _is_none(test.comparators[0])
    return isinstance(test, ast.Name) and test.id == name


class _Reader:
    """Whether the functions of one module get to see the command line."""

    def __init__(self, tree: ast.Module) -> None:
        self.functions = _functions(tree)
        self.names = ImportAliases.from_tree(tree)

    def _reads_it(self, function: _Function, seen: "frozenset[str]" = frozenset()) -> bool:
        """*function*, or a function of the module that it calls, reads ``sys.argv``."""
        if any(self.names.qualified_name(node) == "sys.argv" for node in nodes_of(function, ast.Name, ast.Attribute)):
            return True
        # `parser.parse_args()` with nothing handed to it reads the command line itself.
        if any(final_name(call.func) in _PARSERS and not call.args and not call.keywords for call in nodes_of(function, ast.Call)):
            return True
        called = {final_name(call.func) or "" for call in nodes_of(function, ast.Call)} & set(self.functions) - seen - {function.name}
        return any(self._reads_it(self.functions[name], seen | called | {function.name}) for name in called)

    def _handed_on(self, function: _Function, parameter: str) -> "Iterator[tuple[ast.Call, ast.expr]]":
        """``(call, argument)`` where *function* passes the ``None`` of its *parameter* on, before the name gets another value."""
        names, same = {parameter}, set()
        for target, value in (pair for node in nodes_of(function, *ASSIGNMENTS) for pair in assigned(node)):
            if isinstance(target, ast.Name) and _stays_none(value, names):
                names.add(target.id)
                same.add(target)
        for branch in nodes_of(function, ast.If):  # a store that happens only for a value that was given
            if _only_for_a_value(branch.test, parameter):
                same.update(node for stmt in branch.body for node in nodes_of(stmt, ast.Name))
        stored = [node.lineno for node in nodes_of(function, ast.Name) if node.id == parameter and isinstance(node.ctx, ast.Store) and node not in same]
        for call in nodes_of(function, ast.Call):
            given = [arg for arg in [*call.args, *(k.value for k in call.keywords)] if _stays_none(arg, names)]
            if given and call.lineno <= min(stored, default=call.lineno):
                yield call, given[0]

    def _asks_another_module(self, function: _Function, parameter: str) -> bool:
        """``args = get_args()`` with a function of another module and nothing handed to it: that function reads the command line."""
        for target, value in (pair for node in nodes_of(function, *ASSIGNMENTS) for pair in assigned(node)):
            if isinstance(target, ast.Name) and target.id == parameter:
                for call in (n for n in nodes_of(value, ast.Call) if not n.args and not n.keywords):
                    head = head_name(call.func)
                    if head is not None and self.names.is_imported(head):
                        return True
        return False

    def sees_it(self, function: _Function, parameter: str, none: bool, seen: "frozenset[str]" = frozenset()) -> bool:
        """Whether *function*, started with *none* in its *parameter*, gets what the user typed."""
        if none and self._asks_another_module(function, parameter):
            return True
        return self._reads_it(function) or (none and any(self._takes_it(*handed, seen | {function.name}) for handed in self._handed_on(function, parameter)))

    def _takes_it(self, call: ast.Call, given: ast.expr, seen: "frozenset[str]") -> bool:
        """Whether the function that *call* calls reads the command line for the ``None`` it is *given*."""
        name = final_name(call.func) or ""
        own = self.functions.get(name) if isinstance(call.func, ast.Name) else None
        if own is None:
            return name in _PARSERS or name not in _NO_READERS
        places = [*own.args.posonlyargs, *own.args.args, *own.args.kwonlyargs]
        parameter = next((arg.arg for i, arg in enumerate(places) if argument(call, i, arg.arg) is given), None)
        return parameter is None or (name not in seen and self.sees_it(own, parameter, True, seen))


def _findings_in(parsed: ParsedFile, names: "set[str]") -> "Iterator[Finding]":
    reader = _Reader(parsed.tree)
    for name in sorted(names & set(reader.functions)):
        function = reader.functions[name]
        parameter = _command_line(function)
        if parameter is None or function.decorator_list or reader.sees_it(function, *parameter):
            continue
        if not any(node.id == parameter[0] and isinstance(node.ctx, ast.Load) for node in nodes_of(function, ast.Name)):
            continue
        reason = marker_reason(parsed.lines, MARKER, function.lineno)
        if not reason:
            what = f"{name}() is started without an argument and nothing puts sys.argv into its parameter {parameter[0]}, so an option typed in a shell has no effect"
            yield Finding(parsed.rel, function.lineno, RULE, f"{what}: hand {parameter[0]} to parse_args, or read sys.argv[1:] when it is None{marker_hint(MARKER, reason)}")


def find_entry_points_read_argv(
    root: Union[str, Path],
    *,
    pyproject: Optional[Union[str, Path]] = None,
    exclude: "Iterable[str]" = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> "list[Finding]":
    """Every entry point under *root* that does not see its command line, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    base = Path(root).resolve()
    files, scan = collected_over(
        base, lambda parsed: [_file_of(parsed, base)], min_files=min_files, exclude=set(DEFAULT_EXCLUDE) | set(exclude), use_git=use_git
    )
    scan.assert_ok(allow_unparsed=allow_unparsed)
    near = (folder / "pyproject.toml" for folder in (base, base.parent))
    names = _Entries(base, files, Path(pyproject) if pyproject is not None else next(filter(Path.is_file, near), None)).names
    # The few files that hold an entry point are looked at again, now that the entry points are known.
    out, _ = collected_over([file.path for file in files if file.rel in names], lambda parsed: _findings_in(parsed, names[parsed.rel]), root=base)
    record_files_read(scan.parsed_count + len(scan.unparsed))  # the note of a pass counts the whole corpus
    return sorted(out, key=lambda f: (f.path, f.line))


def assert_entry_points_read_argv(
    root: Union[str, Path],
    *,
    pyproject: Optional[Union[str, Path]] = None,
    exclude: "Iterable[str]" = (),
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    found = find_entry_points_read_argv(root, pyproject=pyproject, exclude=exclude, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    guidance = f"hand the parameter to parse_args, or read sys.argv[1:] when it is None, or mark the function `# {MARKER}: <reason>`"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="entry_points_read_argv", refresh_command="PY_CI_SHARED_REFRESH=entry_points_read_argv")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} {RULE} finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
