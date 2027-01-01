"""Which ``def`` of the project a dotted name of a test means, and who calls that ``def``, for a gate that scans the tests alone.

Such a gate cannot find ``pkg.mod.fn`` among its own files. :class:`Project` looks for the module where Python would: in the folder of the test and in each
folder above it up to the top of the project, and in the ``src`` of each. A module outside the scanned tree is read when a name leads there, and no other is.
"""

from __future__ import annotations

import ast
import logging
import os
import zlib
from array import array
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, Optional, Union

from ._ci_markers import is_stdlib
from ._core import ImportAliases, ParsedFile, ScanResult, SourceError, SourceProblem
from ._core import iter_files, nodes_of, parent_of, parse_source, relative_posix, resolve_relative
from ._core.assignments import assigned, target_parts
from ._core.folders import Folders
from ._core.node_index import dotted_name
from ._core.packed import pack, unpack
from ._core.shared_helpers import TEST_DIR_NAMES, exported_by, head_name, is_main_guard, is_test_path, is_type_checking_test
from ._core.source import read_bytes_cached, resolve_cached
from ._core.visit_cache import facts_of_files

logger = logging.getLogger(__name__)

FunctionNode = Union[ast.FunctionDef, ast.AsyncFunctionDef]
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)

#: What stands at the top of a project, the surest sign first.
_TOP_MARKERS = ((".git",), ("pyproject.toml", "setup.py", "setup.cfg"))
#: A function behind one of these is not called with the parameters that its ``def`` lists.
_CHANGING_DECORATORS = frozenset({"staticmethod", "classmethod", "property", "cached_property", "overload", "setter", "getter", "deleter"})
#: Base classes that bring no method of their own that a project would replace.
_EMPTY_BASES = frozenset({"object", "ABC", "Generic", "Protocol"})


def project_top(root: Path) -> Path:
    """The folder of the project that *root* belongs to: the nearest one upwards with a ``.git``, else with a packaging file, else the one around a folder of
    tests, else *root*."""
    for markers in _TOP_MARKERS:
        found = next((folder for folder in (root, *root.parents) if any((folder / marker).exists() for marker in markers)), None)
        if found is not None:
            return found
    return root.parent if root.name in TEST_DIR_NAMES else root


def package_of(path: Path, top: Path, more: "Iterable[Path]") -> str:
    """What the relative imports of the file at *path* start from: its folder, from the project top or one of the further import folders."""
    base = next((folder for folder in (top, *more) if folder in path.parents), path.parent)
    return ".".join(path.parent.relative_to(base).parts)


@dataclass(frozen=True)
class Module:
    """A file of the project: one that the gate scans, or one that a name of the tests leads to."""

    name: str  # as a finding shows it
    path: Path
    package: str  # what its relative imports start from
    scanned: Optional[ParsedFile] = None

    @property
    def folder(self) -> Path:
        return self.path.parent

    @property
    def is_package(self) -> bool:
        return self.path.name == "__init__.py"


POSONLY, POK, VARARG, KWONLY, VARKW = "posonly", "pok", "vararg", "kwonly", "varkw"


@dataclass(frozen=True)
class Param:
    """One parameter: its name, kind (``posonly``/``pok``/``vararg``/``kwonly``/``varkw``) and whether it has a default."""

    name: str
    kind: str
    has_default: bool = False


def params_of_node(node: "Union[FunctionNode, ast.Lambda]") -> "tuple[Param, ...]":
    """The parameters of a ``def`` or ``lambda`` as written."""
    return tuple(Param(*one) for one in _written_params(node.args))


def _written_params(a: ast.arguments) -> "tuple[tuple[str, str, bool], ...]":
    positional = [*a.posonlyargs, *a.args]
    first_default = len(positional) - len(a.defaults)
    out = [(arg.arg, POSONLY if i < len(a.posonlyargs) else POK, i >= first_default) for i, arg in enumerate(positional)]
    if a.vararg is not None:
        out.append((a.vararg.arg, VARARG, False))
    out += [(arg.arg, KWONLY, default is not None) for arg, default in zip(a.kwonlyargs, a.kw_defaults)]
    if a.kwarg is not None:
        out.append((a.kwarg.arg, VARKW, False))
    return tuple(out)


# What is kept of a file. It holds no node of the tree, so it can be taken while somebody else has the file parsed.


class _Def(NamedTuple):
    """A ``def`` as it is written."""

    name: str
    lineno: int
    first_line: int  # that of its first decorator, which is the one that Python calls the first
    params: "tuple[tuple[str, str, bool], ...]"
    changed: bool  # a decorator gives it other parameters


class _Written(NamedTuple):
    """An expression: the chain of names that it is, "" for any other one."""

    dotted: str


class _ClassBody(NamedTuple):
    bases: "tuple[str, ...]"  # as :class:`_Written` has them, without those that bring no method
    names: "_Names"


#: What a statement gives a name: a ``def`` or class, an expression, the dotted target of an import, or None for what cannot be followed.
_Meaning = Union[_Def, _ClassBody, _Written, str, None]


class _Names(NamedTuple):
    """The names of a module or a class body."""

    bound: "dict[str, list[_Meaning]]"  # every meaning that a name can have once the body has run
    stars: "list[str]"  # the modules of ``from x import *``


class _Outline(NamedTuple):
    """The names of a module, and what ``from module import *`` brings."""

    names: _Names
    listed: "Optional[frozenset[str]]"  # the names in its ``__all__``, None without one
    listed_all: bool  # its ``__all__`` is put together while the module loads: it may hold any name

    def exports(self, name: str) -> bool:
        return self.listed_all or (name in self.listed if self.listed is not None else not name.startswith("_"))


@dataclass(frozen=True)
class _Class:
    name: str
    module: Module
    body: _ClassBody


class Function(NamedTuple):
    """A ``def`` of the project."""

    name: str
    path: Path
    written: _Def

    @property
    def place(self) -> "tuple[Path, int]":
        """The same for every way to reach the function, and for every tree of its file."""
        return self.path, self.written.lineno

    @property
    def params(self) -> "tuple[Param, ...]":
        return tuple(Param(*one) for one in self.written.params)


class Call(NamedTuple):
    """What one call passes."""

    positional: Optional[int]  # None when nobody can tell
    keywords: frozenset[str]


_Thing = Union[Module, _Class, Function]
#: The names that are being looked up, with their module or class: one that leads back to itself has no answer.
_Seen = frozenset[tuple[str, str]]


def _running(body: Iterable[ast.stmt], certain: bool = True) -> "Iterator[tuple[ast.stmt, bool]]":
    """The statements that run with *body*, and whether each runs for sure: those of an ``if``, a ``try`` or a loop may not."""
    for node in body:
        if is_main_guard(node):
            continue
        if isinstance(node, ast.If) and is_type_checking_test(node.test):
            yield from _running(node.orelse, certain)
            continue
        yield node, certain
        if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
            continue
        yield from _running(getattr(node, "body", []), certain and isinstance(node, (ast.With, ast.AsyncWith)))
        for part in [*getattr(node, "handlers", []), *getattr(node, "cases", [])]:
            yield from _running(part.body, False)
        yield from _running(getattr(node, "orelse", []), False)
        yield from _running(getattr(node, "finalbody", []), certain)


def _is_decorated(name: str, value: "Union[ast.AST, str, None]") -> bool:
    """*value* is ``decorate(name)``: the same function behind a decorator that is written by hand."""
    if not isinstance(value, ast.Call) or value.keywords or len(value.args) != 1:
        return False
    return isinstance(value.args[0], ast.Name) and value.args[0].id == name and _last_name(value.func) not in _CHANGING_DECORATORS


def _last_name(node: ast.AST) -> str:
    func = node.func if isinstance(node, ast.Call) else node
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _given_by(stmt: ast.stmt, package: str) -> "list[tuple[str, Union[ast.AST, str, None]]]":
    """The names that *stmt* binds, each with what it is given."""
    if isinstance(stmt, (*FUNCTIONS, ast.ClassDef)):
        return [(stmt.name, stmt)]
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        return list(ImportAliases.from_tree(stmt, package=package or None).mapping.items())
    return [(part.id, value if part is target else None) for target, value in assigned(stmt) for part in target_parts(target) if isinstance(part, ast.Name)]


def _star_of(stmt: ast.stmt, package: str) -> Optional[str]:
    """The module of ``from x import *``; empty when it lies above the top of the project."""
    if isinstance(stmt, ast.ImportFrom) and stmt.names[0].name == "*":
        return resolve_relative(stmt.module, stmt.level, package or None) or ""
    return None


def _names_of(body: "list[ast.stmt]", package: str) -> _Names:
    names = _Names({}, [])
    for stmt, certain in _running(body):
        star = _star_of(stmt, package)
        if star is not None:
            names.stars.append(star)
        for name, value in _given_by(stmt, package):
            before = names.bound.get(name, [])
            if not (before and _is_decorated(name, value)):
                meaning = _meaning_of(value, package)
                names.bound[name] = [meaning] if certain else [*before, meaning]
    return names


def _meaning_of(value: "Union[ast.AST, str, None]", package: str) -> _Meaning:
    if isinstance(value, FUNCTIONS):
        changed = any(_last_name(decorator) in _CHANGING_DECORATORS for decorator in value.decorator_list)
        first = min([value.lineno, *(decorator.lineno for decorator in value.decorator_list)])
        return _Def(value.name, value.lineno, first, _written_params(value.args), changed)
    if isinstance(value, ast.ClassDef):
        bases = [base.value if isinstance(base, ast.Subscript) else base for base in value.bases]
        return _ClassBody(tuple(dotted_name(base) for base in bases if _last_name(base) not in _EMPTY_BASES), _names_of(value.body, package))
    return _Written(dotted_name(value)) if isinstance(value, ast.AST) else value


def _outline_of(tree: ast.Module, package: str) -> _Outline:
    lists = [value for value in map(exported_by, tree.body) if value is not None]
    plain = [value.elts for value in lists if isinstance(value, (ast.List, ast.Tuple, ast.Set))]
    listed = frozenset(item.value for elements in plain for item in elements if isinstance(item, ast.Constant) and isinstance(item.value, str))
    return _Outline(_names_of(tree.body, package), listed if lists else None, len(plain) < len(lists))


def _word_marks(words: "Iterable[str]") -> "set[int]":
    """Two bytes for each word: enough to say that a file does not hold a word, for a five hundredth of the files wrongly that it may."""
    return {zlib.crc32(word.encode("utf-8", "surrogatepass")) & 0xFFFF for word in words}


class Outlines:
    """What :class:`Project` has to know of the files that somebody else parses: given here one by one, a file is not parsed again when a name leads to it."""

    def __init__(self, top: Path, more: "Iterable[Path]" = ()) -> None:
        self._top = top
        self._more = tuple(more)
        self._packed: "dict[Path, bytes]" = {}
        self._words: "dict[Path, bytes]" = {}

    def take(self, path: Path, tree: ast.Module, words: "Iterable[str]") -> None:
        self._packed[path] = pack(_outline_of(tree, package_of(path, self._top, self._more)))
        self._words[path] = array("H", _word_marks(words)).tobytes()

    def may_hold(self, path: Path, words: "Iterable[str]") -> bool:
        """False when the file that was given here for *path* has none of *words* in its text."""
        held = self._words.get(path)
        return held is None or not _word_marks(words).isdisjoint(array("H", held))

    def get(self, path: Path) -> Optional[_Outline]:
        packed = self._packed.get(path)
        return None if packed is None else unpack(packed)


class Project:
    """The modules of the project around a scanned tree.

    *package_roots* are more folders that imports start from. A module that cannot be read or parsed is an :class:`UnparsedFilesError` when a name leads to it,
    unless *allow_unparsed*; then nobody knows what it holds. *outlines* are of files that were parsed already."""

    _KEPT = 64  # outlines that are held unpacked

    def __init__(
        self,
        scan: ScanResult,
        root: Union[str, Path],
        *,
        package_roots: Iterable[Union[str, Path]] = (),
        allow_unparsed: bool = False,
        use_git: Optional[bool] = None,
        outlines: Optional[Outlines] = None,
    ) -> None:
        self._given = outlines
        self._outlines: "dict[Path, Optional[_Outline]]" = {}
        self._root = resolve_cached(root)
        self.top = project_top(self._root)
        self._more = [resolve_cached(folder) for folder in package_roots]
        self._allow_unparsed = allow_unparsed
        self._use_git = use_git
        self._folders = Folders()
        self._found: "dict[tuple[Path, str], Optional[Module]]" = {}
        self._functions: "dict[tuple[Path, str], list[Function]]" = {}
        self._modules: dict[Path, Module] = {}
        self._packages: dict[Path, str] = {}  # by folder
        self._around: "dict[Path, tuple[list[Path], list[Path]]]" = {}  # folder -> where its imports look first, and the packages around it
        self._by_ending: dict[str, list[Module]] = {}
        for file in scan:
            path = self._place(file)
            self._modules[path] = Module(_dotted(file.rel), path, self._package(path), file)
        for module in self._modules.values():
            parts = module.name.split(".")
            for i in range(len(parts)):
                self._by_ending.setdefault(".".join(parts[i:]), []).append(module)

    def scanned(self, file: ParsedFile) -> Module:
        """The module of a file of the scan."""
        return self._modules[self._place(file)]

    def _place(self, file: ParsedFile) -> Path:
        """The path of a file of the scan below the resolved root: the path of the file itself where it is spelled so already, which knows its hash."""
        return file.path if str(file.path) == os.path.join(str(self._root), *file.rel.split("/")) else self._root.joinpath(*file.rel.split("/"))

    # ---- modules ----------------------------------------------------------------------------------------------------

    def _package(self, path: Path) -> str:
        folder = path.parent
        if folder not in self._packages:
            self._packages[folder] = package_of(path, self.top, self._more)
        return self._packages[folder]

    def _module_at(self, path: Path) -> Module:
        if path not in self._modules:
            base = next((folder for folder in (*self._more, self.top / "src", self.top) if folder in path.parents), path.parent)
            self._modules[path] = Module(_dotted(relative_posix(path, base)), path, self._package(path))
        return self._modules[path]

    def _import_folders(self, folder: Path, head: str) -> "Iterator[Path]":
        """Where the import of *head* in a file of *folder* looks, the nearest place first."""
        if folder not in self._around:
            above = [folder, *folder.parents]
            within = above[: above.index(self.top) + 1] if self.top in above else []
            packages = [place for place in within if self._folders.is_package(place)]
            self._around[folder] = [each for place in within for each in ((place, place / "src") if place not in packages else (place / "src",))], packages
        near, packages = self._around[folder]
        yield from near
        yield from self._more
        if head == self.top.name:  # the scan starts inside the package itself
            yield self.top.parent
        yield from packages  # what lies in a package has its short name only where somebody puts the folder on ``sys.path``

    def module(self, dotted: str, folder: Path) -> Optional[Module]:
        """The module that ``import <dotted>`` means in a file of *folder*, None when it is none of the project."""
        if not dotted or dotted.startswith("."):
            return None  # a relative import that leaves the project
        key = (folder, dotted)
        if key not in self._found:
            self._found[key] = self._on_disk(dotted, folder) or self._by_name(dotted)
        return self._found[key]

    def _on_disk(self, dotted: str, folder: Path) -> Optional[Module]:
        head = dotted.partition(".")[0]
        if is_stdlib(head):
            return None
        files = (self._folders.module(base, dotted) for base in self._import_folders(folder, head))
        path = next((file for file in files if file is not None), None)
        return self._module_at(path) if path is not None else None

    def _by_name(self, dotted: str) -> Optional[Module]:
        """The one scanned file whose dotted path is *dotted*, or ends with it when that has two or more parts (``src/pkg/m.py`` is ``pkg.m``); a single part
        (``time``) has to be the whole path, so a ``utils/time.py`` is never taken for the standard library."""
        hits = self._by_ending.get(dotted, [])
        exact = [module for module in hits if module.name == dotted]
        if len(exact) == 1:
            return exact[0]
        return hits[0] if len(hits) == 1 and not exact and "." in dotted else None

    def _outline(self, module: Module) -> Optional[_Outline]:
        """What *module* holds, None when it cannot be parsed and that is allowed."""
        if module.path not in self._outlines:
            outline = self._given.get(module.path) if self._given is not None else None
            if outline is None:
                tree = self._tree(module)
                outline = _outline_of(tree, module.package) if tree is not None else None
            while len(self._outlines) >= self._KEPT:
                del self._outlines[next(iter(self._outlines))]
            self._outlines[module.path] = outline
        return self._outlines[module.path]

    def _tree(self, module: Module) -> Optional[ast.Module]:
        if module.scanned is not None:
            return module.scanned.tree
        try:
            return parse_source(module.path)[1]
        except SourceError as exc:
            if self._allow_unparsed:
                return None
            shown = relative_posix(module.path, self.top)
            problem = SourceProblem(module.path, shown, exc.line if exc.line is not None else 1, exc.kind, exc.message)
            ScanResult(root=self.top, unparsed=[problem]).check_unparsed()
            raise  # not reached: the line above raises

    # ---- names ------------------------------------------------------------------------------------------------------

    def holds(self, dotted: str, folder: Path) -> bool:
        """Whether *dotted*, a name in a file of *folder*, starts with a module of the project."""
        parts = dotted.split(".")
        return any(self.module(".".join(parts[:end]), folder) is not None for end in range(len(parts) - 1, 0, -1))

    def functions(self, dotted: str, folder: Path) -> "list[Function]":
        """Every ``def`` that *dotted* can be in a file of *folder*: more than one behind an ``if`` or a ``try``. Empty when it is something else, or when the
        source does not tell all that it can be."""
        key = (folder, dotted)
        if key not in self._functions:
            self._functions[key] = _only_functions(self._named(dotted, folder, frozenset()))
        return self._functions[key]

    def _named(self, dotted: str, folder: Path, seen: _Seen) -> "Optional[list[_Thing]]":
        """What *dotted* can be, None when nobody can tell. The longest part of it that is a module is one; the rest are attributes."""
        parts = dotted.split(".")
        for end in range(max(len(parts) - 1, 1), 0, -1):
            module = self.module(".".join(parts[:end]), folder)
            if module is not None:
                return self._follow([module], parts[end:], seen)
        whole = self.module(dotted, folder)
        return [whole] if whole is not None else None

    def _follow(self, things: "list[_Thing]", names: "list[str]", seen: _Seen) -> "Optional[list[_Thing]]":
        for name in names:
            following: "list[_Thing]" = []
            for thing in things:
                found = self._attribute(thing, name, seen)
                if not found:
                    return None
                following += found
            things = following
        return things

    def _attribute(self, thing: _Thing, name: str, seen: _Seen) -> "Optional[list[_Thing]]":
        """What ``thing.name`` can be: nothing when *thing* has no such name, None when nobody can tell."""
        if isinstance(thing, Function):
            return None
        module = thing.module if isinstance(thing, _Class) else thing
        key = (f"{module.path}::{thing.name}", name)
        if key in seen:  # ``from . import mod`` in the package itself means the file ``mod.py``
            return self._submodule(thing, name) or None if isinstance(thing, Module) else None
        if isinstance(thing, _Class):
            return self._member(thing, name, seen | {key})
        return self._global(thing, name, seen | {key})

    def _global(self, module: Module, name: str, seen: _Seen) -> "Optional[list[_Thing]]":
        outline = self._outline(module)
        if outline is None:
            return None
        names = outline.names
        if name in names.bound:
            return self._meanings(names.bound[name], name, module, seen)
        for star in reversed(names.stars):
            found = self._from_star(star, name, module, seen)
            if found is None or found:
                return found
        return self._submodule(module, name)

    def _submodule(self, module: Module, name: str) -> "list[_Thing]":
        file = self._folders.module(module.folder, name) if module.is_package else None
        return [self._module_at(file)] if file is not None else []

    def _from_star(self, star: str, name: str, module: Module, seen: _Seen) -> "Optional[list[_Thing]]":
        source = self.module(star, module.folder)
        outline = self._outline(source) if source is not None else None
        if source is None or outline is None:
            return None  # a package from outside may bring the name
        return self._attribute(source, name, seen) if outline.exports(name) else []

    def _member(self, owner: _Class, name: str, seen: _Seen) -> "Optional[list[_Thing]]":
        names = owner.body.names
        if name in names.bound:
            return self._meanings(names.bound[name], name, owner, seen)
        inherited: "list[_Thing]" = []
        for base in owner.body.bases:
            parents = self._expression(base, owner.module, seen)
            found = self._of_each(parents, name, seen) if parents else None
            if found is None:
                return None
            inherited += found
        return inherited

    def _of_each(self, parents: "list[_Thing]", name: str, seen: _Seen) -> "Optional[list[_Thing]]":
        """What *name* is in each of the base classes *parents*: some may not have it."""
        out: "list[_Thing]" = []
        for parent in parents:
            found = self._attribute(parent, name, seen) if isinstance(parent, _Class) else None
            if found is None:
                return None
            out += found
        return out

    def _meanings(self, values: "list[_Meaning]", name: str, owner: "Union[Module, _Class]", seen: _Seen) -> "Optional[list[_Thing]]":
        """All that *name* of *owner* can be, None when nobody can tell for one of its meanings."""
        out: "list[_Thing]" = []
        for value in values:
            found = self._meaning(value, f"{owner.name}.{name}".lstrip("."), owner, seen)
            if not found:
                return None
            out += found
        return out

    def _meaning(self, value: _Meaning, full_name: str, owner: "Union[Module, _Class]", seen: _Seen) -> "Optional[list[_Thing]]":
        module = owner.module if isinstance(owner, _Class) else owner
        if isinstance(value, _Def):
            return None if value.changed else [Function(full_name, module.path, value)]
        if isinstance(value, _ClassBody):
            return [_Class(full_name, module, value)]
        if isinstance(value, str):
            return self._named(value, module.folder, seen)
        return self._expression(value.dotted, owner, seen) if value is not None else None

    def _expression(self, dotted: str, owner: "Union[Module, _Class]", seen: _Seen) -> "Optional[list[_Thing]]":
        """What a name or a chain of attributes written in the body of *owner* can be; "" is any other expression."""
        head, *rest = dotted.split(".")
        place = owner.module if isinstance(owner, _Class) and head not in owner.body.names.bound else owner
        start = self._attribute(place, head, seen) if head else None
        return self._follow(start, rest, seen) if start else None

    # ---- calls ------------------------------------------------------------------------------------------------------

    def calls_of(self, functions: Iterable[Function]) -> "dict[tuple[Path, int], list[Call]]":
        """The calls of each of *functions* in the production code of the project, by the place of the function. Empty when a file that names one of them cannot
        be read: nobody knows then how it is called."""
        calls: "dict[tuple[Path, int], list[Call]]" = {}
        names: set[str] = set()
        for function in functions:
            calls[function.place] = []
            names.add(function.written.name)
        files = [path for path in iter_files(self.top, use_git=self._use_git) if self._may_call(path, names)] if names else []
        for path, uses in zip(files, _uses_in(files, frozenset(names), self.top, tuple(self._more))):
            if uses is None:
                return {}
            module = self._module_at(path)
            for use in uses:
                found = self.functions(use.name, module.folder) if use.imported else _only_functions(self._expression(use.name, module, frozenset()))
                for function in found:
                    if function.place in calls:
                        calls[function.place].append(use.call)
        return calls

    def _may_call(self, path: Path, names: "set[str]") -> bool:
        return not is_test_path(relative_posix(path, self.top)) and (self._given is None or self._given.may_hold(path, names))


class _Use(NamedTuple):
    """A place that names a function: what the name says, and what is passed there."""

    name: str
    imported: bool  # *name* is the qualified one, else the one that is written there
    call: Call


def _uses_in(files: "list[Path]", names: "frozenset[str]", top: Path, more: "tuple[Path, ...]") -> "list[Optional[list[_Use]]]":
    """For each of *files* the places that say one of *names*, None for one that cannot be read. That depends on the file alone, so it is remembered with it."""
    spelled = tuple(sorted(name.encode() for name in names))

    def uses(path: Path) -> "Optional[list[_Use]]":
        try:
            raw = read_bytes_cached(path)
            tree = parse_source(path)[1] if any(name in raw for name in spelled) else None
        except (OSError, SourceError) as exc:
            logger.debug("the calls in %s are unknown: %s", path, type(exc).__name__)
            return None
        return list(_uses_of(tree, package_of(path, top, more), names)) if tree is not None and _names_any(tree, names) else []

    return facts_of_files(files, uses, top)


def _uses_of(tree: ast.Module, package: str, names: "frozenset[str]") -> "Iterator[_Use]":
    aliases = ImportAliases.from_tree(tree, package=package or None)
    for node in nodes_of(tree, ast.Name, ast.Attribute):
        around = parent_of(tree, node)
        if not aliases.is_called(node, names) or not isinstance(node.ctx, ast.Load) or isinstance(around, ast.Attribute):
            continue
        imported = aliases.is_imported(head_name(node) or "")
        yield _Use((aliases.qualified_name(node) or "") if imported else dotted_name(node), imported, _passed_by(around, node))


def _names_any(tree: ast.Module, names: "frozenset[str]") -> bool:
    """Whether code of the file, and not only a comment or a longer word, says one of *names*."""
    used = any(node.attr in names for node in nodes_of(tree, ast.Attribute)) or any(node.id in names for node in nodes_of(tree, ast.Name))
    return used or any(alias.name.rpartition(".")[2] in names for node in nodes_of(tree, ast.Import, ast.ImportFrom) for alias in node.names)


def _only_functions(things: "Optional[list[_Thing]]") -> "list[Function]":
    """*things* when all of them are functions, else nothing."""
    functions = [thing for thing in things or [] if isinstance(thing, Function)]
    return functions if len(functions) == len(things or []) else []


def _passed_by(around: Optional[ast.AST], function: ast.expr) -> Call:
    """What *around* passes to *function*. One that is handed on instead of called gets what its caller likes."""
    if not isinstance(around, ast.Call) or around.func is not function or any(isinstance(arg, ast.Starred) for arg in around.args):
        return Call(None, frozenset())
    return Call(len(around.args), frozenset(keyword.arg for keyword in around.keywords if keyword.arg))


def _dotted(rel: str) -> str:
    """The dotted path of the module in *rel*, a path with ``/``."""
    parts = rel[: -len(".py")].split("/") if rel.endswith(".py") else rel.split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
