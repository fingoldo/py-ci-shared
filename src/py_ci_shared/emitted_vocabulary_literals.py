"""Shared check: every value a backend can put in a closed-vocabulary field is in the vocabulary it publishes, and
every published member is something the code can actually emit.

Generalizes Autopsia's ``test_emitted_vocabulary_literals`` (2026-10): ``docs/wire_vocabularies.json`` is what a
client localizes from, and it is built from named constants, so it agrees with itself by construction. What it
cannot see is an emit site that skipped the constant: ``ModeratorDisclosureOut(kind="rebased")`` put a token on
the wire that no client had a translation for, and it reached a Russian screen raw. A recorded vocabulary is only
a contract while the literals at the places that build the wire objects are its members.

The shape: for each :class:`EmitSite` (a callee name plus the keyword and/or positional slots that carry the
field), every argument is resolved statically to the set of strings it can be: a literal, both arms of a
conditional expression, a module-level or class-level string constant (also through ``from x import NAME`` or
``Cls.NAME``), a local bound in the enclosing function (including a tuple unpacked from a same-module function's
returned tuples). A value outside *published* is a finding at its call site. An argument that cannot be resolved
(a parameter forwarded, an attribute of a runtime object) is a finding too, unless its source text is listed in
*pass_through*: a value the gate cannot see is not a value it can vouch for. With *check_unemitted*, a published
member that no site emits (nor any dataclass-style class default of a site's field) is a finding against the
vocabulary itself: a client then carries a translation for a state that cannot occur, and the next reader
believes it can.

Not reported: a call to any other callee, an argument slot not named by a site, a value in *ignore_values* (a
sentinel such as ``""`` that a site passes for "no value").

Usage in a consumer's meta test::

    from py_ci_shared.emitted_vocabulary_literals import EmitSite, assert_emitted_vocabulary_literals

    def test_every_moderator_kind_emitted_is_published():
        assert_emitted_vocabulary_literals(
            "autopsia",
            sites=[EmitSite("ModeratorDisclosureOut", keyword="kind"), EmitSite("UnresolvedModerator", keyword="reason")],
            published=wire_vocabularies()["moderator_kind"],
            vocabulary="docs/wire_vocabularies.json#moderator_kind",
            pass_through={"u.reason"},
        )
"""

from __future__ import annotations

import ast
from ._core.unparse import unparse_stable
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, Optional, Union

from ._core import Baseline, Finding, ImportAliases, ParsedFile, child_nodes, nodes_of
from ._core import walk as shared_walk
from ._core.perfile import collected_over
from ._core.shared_helpers import ASSIGNMENTS, assigned, assigned_names

__all__ = ["RULE", "EmitSite", "assert_emitted_vocabulary_literals", "find_emitted_vocabulary_literals"]

RULE = "emitted-vocabulary-literals"

# How many name hops a resolution follows before giving up (a constant defined from a constant from a local...).
_MAX_DEPTH = 8


@dataclass(frozen=True)
class EmitSite:
    """A place that puts a vocabulary value on the wire: calls to *call* (a bare name or the last attribute of a
    dotted callee), the value passed as *keyword* and/or at the 0-based *positions*."""

    call: str
    keyword: str = ""
    positions: tuple[int, ...] = ()

    def label(self) -> str:
        slots = [self.keyword] if self.keyword else []
        slots += [f"arg{i}" for i in self.positions]
        return f"{self.call}({'/'.join(slots)})"


def _str_constant(node: Optional[ast.AST]) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _module_name(rel: str) -> str:
    parts = list(Path(rel).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


class _Ref(NamedTuple):
    """A constant that an import or a dotted name leads to, looked up when every file is read: ``module.NAME``, or ``module.Cls.NAME`` for an attribute."""

    dotted: str
    attribute: bool
    depth: int  # the hops that led to it


class _Value(NamedTuple):
    """Every string an expression can evaluate to: those its own file tells, and the constants of other files."""

    texts: frozenset[str]
    refs: tuple[_Ref, ...]
    depth: int  # the most hops that were followed in the file


#: ``None`` is a value that is not statically knowable.
_Known = Optional[_Value]


def _together(values: Iterable[_Known]) -> _Known:
    """One of *values*; not knowable when one of them is not, or when there is none."""
    texts: set[str] = set()
    refs: list[_Ref] = []
    depth = -1
    for value in values:
        if value is None:
            return None
        texts |= value.texts
        refs.extend(value.refs)
        depth = max(depth, value.depth)
    return _Value(frozenset(texts), tuple(dict.fromkeys(refs)), depth) if depth >= 0 else None


class _File:
    """One parsed file with the indexes a resolution needs."""

    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree
        self.aliases = ImportAliases.from_tree(tree)
        self.parents: dict[int, ast.AST] = {}
        for node in shared_walk(tree):
            for child in child_nodes(node):
                self.parents[id(child)] = node
        self.constants: dict[str, ast.expr] = {}
        self.classes: dict[str, dict[str, ast.expr]] = {}
        self.functions: dict[str, ast.FunctionDef] = {}
        for stmt in tree.body:
            self.constants.update(assigned_names(stmt))
            if isinstance(stmt, ast.ClassDef):
                self.classes[stmt.name] = {name: value for inner in stmt.body for name, value in assigned_names(inner)}
            if isinstance(stmt, ast.FunctionDef):
                self.functions[stmt.name] = stmt

    def enclosing_function(self, node: ast.AST) -> Optional[Union[ast.FunctionDef, ast.AsyncFunctionDef]]:
        current = self.parents.get(id(node))
        while current is not None:
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return current
            current = self.parents.get(id(current))
        return None

    def values(self, expr: ast.AST, site: ast.AST, depth: int = 0) -> _Known:
        """Every string *expr* can evaluate to at *site*, or ``None`` when that is not statically knowable."""
        found = self._values(expr, site, depth) if depth <= _MAX_DEPTH else None
        return None if found is None else found._replace(depth=max(found.depth, depth))

    def _values(self, expr: ast.AST, site: ast.AST, depth: int) -> _Known:
        literal = _str_constant(expr)
        if literal is not None:
            return _Value(frozenset({literal}), (), depth)
        if isinstance(expr, ast.IfExp):
            return _together([self.values(expr.body, site, depth + 1), self.values(expr.orelse, site, depth + 1)])
        if isinstance(expr, ast.Name):
            return self._name(expr.id, site, depth)
        if isinstance(expr, ast.Attribute):
            return self._attribute(expr, depth)
        return None

    def _name(self, name: str, site: ast.AST, depth: int) -> _Known:
        fn = self.enclosing_function(site)
        if fn is not None:
            args = fn.args
            if name in {a.arg for a in args.posonlyargs + args.args + args.kwonlyargs}:
                return None
            local = self._local(name, fn, depth)
            if local:
                return _together(local)
        if name in self.constants:
            return self.values(self.constants[name], self.tree, depth + 1)
        dotted = self.aliases.qualified_name(ast.Name(id=name, ctx=ast.Load()))
        return _Value(frozenset(), (_Ref(dotted, False, depth + 1),), depth) if dotted and "." in dotted else None

    def _local(self, name: str, fn: Union[ast.FunctionDef, ast.AsyncFunctionDef], depth: int) -> list[_Known]:
        """What a local is bound to in *fn*, assignment by assignment; empty when *fn* never binds it (so look further out)."""
        found: list[_Known] = []
        for node in nodes_of(fn, *ASSIGNMENTS):
            for target, value in assigned(node):
                if name in _names_in(target):
                    found.append(self._from_target(name, target, value, node, depth + 1))
                    if found[-1] is None:
                        return found
        return found

    def _from_target(self, name: str, target: ast.expr, value: ast.expr, site: ast.AST, depth: int) -> _Known:
        """The values *name* takes when *value* is assigned to *target*, the name itself or a tuple that holds it."""
        if isinstance(target, ast.Name):
            return self.values(value, site, depth)
        index = _names_in(target).index(name)
        if isinstance(value, ast.Tuple) and index < len(value.elts):
            return self.values(value.elts[index], site, depth)
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
            return self._returned(value.func.id, index, depth)
        return None

    def _returned(self, function: str, index: int, depth: int) -> _Known:
        """Element *index* of every tuple a same-module *function* returns."""
        fn = self.functions.get(function)
        found: list[_Known] = []
        for ret in (r for r in nodes_of(fn, ast.Return)) if fn is not None else ():
            if not isinstance(ret.value, ast.Tuple) or index >= len(ret.value.elts):
                return None
            found.append(self.values(ret.value.elts[index], ret, depth + 1))
            if found[-1] is None:
                return None
        return _together(found)

    def _attribute(self, expr: ast.Attribute, depth: int) -> _Known:
        """``Cls.NAME`` for a class in this file, or ``module.NAME`` / an imported class's constant."""
        if isinstance(expr.value, ast.Name) and expr.value.id in self.classes:
            members = self.classes[expr.value.id]
            return self.values(members[expr.attr], self.tree, depth + 1) if expr.attr in members else None
        dotted = self.aliases.qualified_name(expr)
        return _Value(frozenset(), (_Ref(dotted, True, depth + 1),), depth) if dotted and "." in dotted else None


class _Passed(NamedTuple):
    """An argument that an emit site is given."""

    line: int
    label: str
    text: str
    value: _Known


class _FileFacts(NamedTuple):
    rel: str
    constants: dict[str, _Known]
    classes: dict[str, dict[str, _Known]]
    passed: list[_Passed]
    defaults: frozenset[str]  # the strings that a class named like a site has for its keyword


def _names_in(target: ast.expr) -> list[str]:
    """The names an assignment target binds, by position; ``""`` stands for a part that is no plain name."""
    return [part.id if isinstance(part, ast.Name) else "" for part in (target.elts if isinstance(target, ast.Tuple) else [target])]


class _Resolver:
    """Follows a value into the other files of the corpus."""

    def __init__(self, files: Iterable[_FileFacts]) -> None:
        self.by_module: dict[str, _FileFacts] = {_module_name(f.rel): f for f in files}

    def module(self, dotted: str) -> Optional[_FileFacts]:
        """The corpus file for *dotted*, wherever the scan root sits relative to the package."""
        # A relative import (`.kinds`) is matched by its tail: the scan root need not be the package root.
        dotted = dotted.lstrip(".")
        if dotted in self.by_module:
            return self.by_module[dotted]
        # The scan root may sit above the package (`src/pkg/mod` for `pkg.mod`) or inside it (`mod` for `pkg.mod`).
        for name, f in self.by_module.items():
            if name.endswith("." + dotted) or (name and dotted.endswith("." + name)):
                return f
        return None

    def texts(self, value: _Known, depth: int = 0) -> Optional[set[str]]:
        """Every string *value* stands for when *depth* hops led to it, or ``None`` when that is not statically knowable."""
        if value is None or depth + value.depth > _MAX_DEPTH:
            return None
        found = set(value.texts)
        for ref in value.refs:
            got = self.texts(self._behind(ref), depth + ref.depth)
            if got is None:
                return None
            found |= got
        return found

    def _behind(self, ref: _Ref) -> _Known:
        owner, _, attr = ref.dotted.rpartition(".")
        target = self.module(owner)
        if target is not None and attr in target.constants:
            return target.constants[attr]
        module, _, cls = owner.rpartition(".")
        target = self.module(module) if module and ref.attribute else None
        return target.classes.get(cls, {}).get(attr) if target is not None else None


def _callee(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def find_emitted_vocabulary_literals(
    root: Union[str, Path],
    *,
    sites: Sequence[EmitSite],
    published: Collection[str],
    vocabulary: str = "the published vocabulary",
    pass_through: Collection[str] = (),
    ignore_values: Collection[str] = (),
    check_unemitted: bool = True,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line; see the module docstring for the rule.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    if not sites:
        raise ValueError("emitted_vocabulary_literals: name at least one EmitSite; an empty site list checks nothing")
    if not published:
        raise ValueError("emitted_vocabulary_literals: the published vocabulary is empty; pass its members")
    wanted = tuple(sites)
    files, scan = collected_over(root, lambda parsed: [_facts_in(parsed, wanted)], min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    resolver = _Resolver(files)
    allowed = set(published)
    emitted: set[str] = set()
    out: list[Finding] = []
    for f in files:
        for passed in f.passed:
            out.extend(_check_passed(passed, f.rel, resolver, emitted, allowed | set(ignore_values), vocabulary, pass_through))
    if check_unemitted:
        emitted.update(*(f.defaults for f in files))
        out.extend(
            Finding(vocabulary, 1, RULE, f"{value!r} is published, and no emit site sends it") for value in sorted(allowed - emitted - set(ignore_values))
        )
    return sorted(out, key=lambda x: (x.path, x.line, x.message))


def _check_passed(
    passed: _Passed, rel: str, resolver: _Resolver, emitted: set[str], accepted: set[str], vocabulary: str, pass_through: Collection[str]
) -> list[Finding]:
    """The findings at one argument of a site; adds every resolved value to *emitted*."""
    got = resolver.texts(passed.value)
    if got is None:
        if passed.text in pass_through:
            return []
        message = (
            f"{passed.label} is passed `{passed.text}`, which cannot be resolved to literals; route it through a named "
            "constant, or list the expression in pass_through if another site emits its values"
        )
        return [Finding(rel, passed.line, RULE, message)]
    emitted |= got
    return [Finding(rel, passed.line, RULE, f"{passed.label} emits {v!r}, which {vocabulary} does not hold") for v in sorted(got - accepted)]


def _facts_in(parsed: ParsedFile, sites: tuple[EmitSite, ...]) -> _FileFacts:
    f = _File(parsed.tree)
    passed: list[_Passed] = []
    for node in nodes_of(f.tree, ast.Call):
        callee = _callee(node)
        for site in (site for site in sites if site.call == callee):
            args = [k.value for k in node.keywords if site.keyword and k.arg == site.keyword]
            args += [a for i, a in enumerate(node.args) if i in site.positions]
            passed.extend(_Passed(node.lineno, site.label(), unparse_stable(arg), f.values(arg, node)) for arg in args)
    return _FileFacts(
        parsed.rel,
        {name: f.values(value, f.tree) for name, value in f.constants.items()},
        {cls: {name: f.values(value, f.tree) for name, value in members.items()} for cls, members in f.classes.items()},
        passed,
        _class_defaults(f, sites),
    )


def _class_defaults(f: _File, sites: Iterable[EmitSite]) -> frozenset[str]:
    """String defaults of a site's keyword field on a class of the file that is named like the site (``reason: str = "x"``): a
    dataclass built without that argument emits the default."""
    defaults = (_str_constant(f.classes.get(site.call, {}).get(site.keyword)) for site in sites if site.keyword)
    return frozenset(text for text in defaults if text is not None)


def assert_emitted_vocabulary_literals(
    root: Union[str, Path],
    *,
    sites: Sequence[EmitSite],
    published: Collection[str],
    vocabulary: str = "the published vocabulary",
    pass_through: Collection[str] = (),
    ignore_values: Collection[str] = (),
    check_unemitted: bool = True,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    grow: Optional[bool] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept. A *refresh* is
    shrink-only unless *grow* (or ``PY_CI_SHARED_REFRESH_ALLOW_GROW=1``): seed a first baseline with it."""
    found = find_emitted_vocabulary_literals(
        root,
        sites=sites,
        published=published,
        vocabulary=vocabulary,
        pass_through=pass_through,
        ignore_values=ignore_values,
        check_unemitted=check_unemitted,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )
    guidance = "emit a named constant that the vocabulary is built from, or publish the new member and its translations"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="emitted_vocabulary_literals", refresh_command="PY_CI_SHARED_REFRESH=emitted_vocabulary_literals")
        baseline.enforce(found, refresh=refresh, guidance=guidance, grow=grow).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} emitted-vocabulary-literals finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
