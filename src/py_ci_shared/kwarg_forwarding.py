"""Optional arguments that a wrapper drops on the way to the function it wraps.

Three shapes, each found in one audit with a live defect behind it:

- **A variant drops its base's options.** ``fit_stacked`` and ``fit_with_stability_check`` call ``fit`` but neither accepted
  nor forwarded ``time_ordering`` / ``val_df`` / ``val_y``, so the variants silently ran the base without them.
  :func:`find_dropped_variant_params` flags every optional parameter of the base that the variant neither forwards nor passes
  through ``**kwargs``. A variant is a function whose name starts with ``<base>_`` and calls it, or one named in ``delegates``.
- **An argument is in scope but not passed.** The cross-target builder had ``sample_weight`` in scope and called
  ``from_nnls_stack`` without it. :func:`find_available_but_not_passed` flags a call to a known function that omits an
  optional parameter ``p`` while the caller has a parameter named ``p``. Passing the caller's own ``**kwargs`` on does not
  count: a parameter the caller declares by name is not in them.
- **A helper in the middle has no such option.** ``a(max_retries=2)`` calls ``reconnect``, which has no ``max_retries`` and
  calls ``connect`` without it, so ``connect`` ran with its default. :func:`find_available_but_not_passed` follows one helper.
- **A delegate loses private state.** A method built ``obj = SameClass(cfg)`` and called ``obj.fit(...)`` without copying the
  ``self._x`` attributes ``fit`` reads but never sets, so per-group delegates ran without their group ids.
  :func:`find_delegate_state_loss` flags each such attribute not assigned on the delegate before the call.

Functions are resolved within one file, or across files through ``delegates``: ``{"path::variant": "path::base"}``, and
``methods``: ``{"ClassName.method": "path::function"}`` for methods bound onto a class from another module.

Sources are read the way the interpreter reads them (a BOM is fine). A file that cannot be read or parsed raises
``UnparsedFilesError`` unless ``allow_unparsed=True``, and fewer than ``min_files`` parsed files raise ``EmptyScanError``:
a wrapper inside a skipped file would otherwise drop its arguments unnoticed.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple, Optional, Union

from ._core.node_index import nodes_of
from ._core import ParsedFile, ScanResult
from ._core.node_index import tree_memo
from ._core.node_index import walk as _fast_walk
from ._core.perfile import FileCheck, checked_per_file, listed_check, run_check
from ._core.shared_helpers import assigned, name_bindings

__all__ = ["ForwardingFinding", "find_available_but_not_passed", "find_delegate_state_loss", "find_dropped_variant_params"]


class ForwardingFinding:
    """One dropped argument: where, which function it should reach, and which parameter or attribute."""

    __slots__ = ("callee", "key", "kind", "lineno", "name", "path", "scope")

    def __init__(self, kind: str, path: str, scope: str, lineno: int, callee: str, name: str) -> None:
        self.kind = kind
        self.path = path
        self.scope = scope
        self.lineno = lineno
        self.callee = callee
        self.name = name
        self.key = f"{kind}:{path}::{scope}->{callee}:{name}"

    def __repr__(self) -> str:
        return f"{self.path}:{self.lineno} {self.scope} -> {self.callee}: {self.kind} '{self.name}'"


_FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)
_Func = Union[ast.FunctionDef, ast.AsyncFunctionDef]


def _check(
    files: Iterable[Path], repo_root: Path, judge: "Callable[[dict[str, _File]], list[ForwardingFinding]]", *, min_files: int, allow_unparsed: bool
) -> FileCheck:
    """A check that keeps each file's :class:`_File` facts and gives ``{repo-relative posix path: facts}`` to *judge*; raises on an unparsable file
    or fewer than *min_files* parsed."""

    def report(facts: "list[_File]", scan: ScanResult) -> "list[ForwardingFinding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return judge({one.path: one for one in facts})

    def facts_of(parsed: ParsedFile) -> "list[_File]":
        # the three checks of this module read the same facts: in a shared walk they get one copy
        return [tree_memo(parsed.tree, ("py_ci_shared.kwarg_forwarding", parsed.rel), lambda: _file_facts(parsed))]

    return listed_check(files, facts_of, report, min_files=min_files, rel_root=Path(repo_root).resolve())


def _functions(tree: ast.Module) -> dict[str, _Func]:
    """``{name or Class.name: def}`` for module-level functions and class methods."""
    out: dict[str, _Func] = {n.name: n for n in tree.body if isinstance(n, _FUNC_TYPES)}
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        out.update({f"{cls.name}.{i.name}": i for i in cls.body if isinstance(i, _FUNC_TYPES)})
    return out


def _positional(fn: _Func) -> list[str]:
    """Positional parameter names, without ``self`` / ``cls``."""
    return [p.arg for p in fn.args.posonlyargs + fn.args.args if p.arg not in ("self", "cls")]


def _defaulted(fn: _Func) -> list[tuple[str, ast.expr]]:
    """``(name, default)`` for every parameter with a default, positional and keyword-only, without ``self`` / ``cls``."""
    a = fn.args
    pos_all = a.posonlyargs + a.args
    pos = list(zip(pos_all[len(pos_all) - len(a.defaults) :], a.defaults))
    kwo = [(p, d) for p, d in zip(a.kwonlyargs, a.kw_defaults) if d is not None]
    return [(p.arg, d) for p, d in pos + kwo if p.arg not in ("self", "cls")]


def _params(fn: _Func) -> set[str]:
    """Every named parameter of ``fn``."""
    a = fn.args
    return {p.arg for p in a.posonlyargs + a.args + a.kwonlyargs}


class _Call(NamedTuple):
    """One call inside a function: what is called (``func_id`` for ``f()``, ``attr`` and ``base`` for ``base.attr()``) and what it is given."""

    func_id: Optional[str]
    attr: Optional[str]
    base: Optional[str]
    lineno: int
    keywords: "frozenset[str]"
    n_args: int
    star: bool  # it unpacks *args / **kwargs
    own_keys: "Optional[set[str]]"  # see _keys_in_own_kwargs
    self_first: bool  # its first argument is ``self``


def _is_self_call(call: _Call, name: str | None = None) -> bool:
    """``self.name(...)`` / ``cls.name(...)`` (any name when ``name`` is None)."""
    return call.attr is not None and call.base in ("self", "cls") and (name is None or call.attr == name)


def _calls_to(fn: "_Fn", name: str) -> list[_Call]:
    """Calls inside ``fn`` to ``name(...)``, ``self.name(...)`` or ``cls.name(...)``."""
    return [c for c in fn.calls if c.func_id == name or _is_self_call(c, name)]


def _passed(call: _Call, callee: "_Fn") -> tuple[set[str], bool]:
    """``(parameter names the call supplies by keyword or position, whether it forwards *args / **kwargs)``."""
    return set(call.keywords) | set(callee.positional[: call.n_args]), call.star


def _keys_in_own_kwargs(call: ast.Call, fn: _Func) -> set[str] | None:
    """For a call whose only unpacking is ``fn``'s own ``**kwargs``: the keys ``fn`` puts into them itself. Nothing else
    ``fn`` declares by name can be in there. ``None`` when the call unpacks anything else or the dict is changed wholesale."""
    kwarg = fn.args.kwarg
    if kwarg is None or any(isinstance(a, ast.Starred) for a in call.args):
        return None
    unpacked = [k.value for k in call.keywords if k.arg is None]
    if not unpacked or not all(isinstance(v, ast.Name) and v.id == kwarg.arg for v in unpacked):
        return None
    keys: set[str] = set()
    for n in _fast_walk(fn):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == kwarg.arg:
            return None
        if isinstance(n, ast.Attribute) and n.attr in ("update", "setdefault") and isinstance(n.value, ast.Name) and n.value.id == kwarg.arg:
            return None
        if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store) and isinstance(n.value, ast.Name) and n.value.id == kwarg.arg:
            if not isinstance(n.slice, ast.Constant):
                return None
            keys.add(str(n.slice.value))
    return keys


def _defined_where(files: "dict[str, _File]") -> "dict[str, list[tuple[str, _Fn]]]":
    """``{name: [(path::name, def)]}`` of the module-level functions of all the files."""
    out: "dict[str, list[tuple[str, _Fn]]]" = {}
    for path, file in files.items():
        for name, fn in file.top:
            out.setdefault(name, []).append((f"{path}::{name}", fn))
    return out


def _through_module(call: _Call, file: "_File", defined: "dict[str, list[tuple[str, _Fn]]]") -> "tuple[str, _Fn] | None":
    """``alias.name(...)`` on an imported module, when exactly one scanned file defines a function ``name``."""
    if call.attr is None or call.base is None or call.base not in file.imported:
        return None
    found = defined.get(call.attr, [])
    return found[0] if len(found) == 1 else None


def _class_bases(tree: ast.Module) -> dict[str, list[str]]:
    """``{class name: [base class names defined in the same file]}``."""
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    names = {c.name for c in classes}
    return {c.name: [b.id for b in c.bases if isinstance(b, ast.Name) and b.id in names] for c in classes}


def _resolve_call(call: _Call, owner: str, file: "_File") -> "tuple[str, _Fn] | None":
    """The same-file def a call reaches: ``self.m()`` / ``cls.m()`` through the owner class and its same-file bases, a bare
    ``f()`` to a module-level function."""
    funcs = file.funcs
    if call.func_id is not None:
        return (call.func_id, funcs[call.func_id]) if call.func_id in funcs else None
    if not (_is_self_call(call) and owner):
        return None
    todo, seen = [owner], set()
    while todo:
        c = todo.pop(0)
        if c not in seen:
            seen.add(c)
            if f"{c}.{call.attr}" in funcs:
                return f"{c}.{call.attr}", funcs[f"{c}.{call.attr}"]
            todo.extend(file.bases.get(c, []))
    return None


def _resolve(files: "dict[str, _File]", ref: str) -> "_Fn | None":
    """The def named by ``path::name``."""
    path, _, name = ref.partition("::")
    file = files.get(path)
    return None if file is None else file.funcs.get(name)


def _short(ref: str) -> str:
    """The bare function name of ``path::Class.name``."""
    return ref.rpartition("::")[2].rpartition(".")[2]


# ---------------------------------------------------------------------------
# Variants that drop their base's options
# ---------------------------------------------------------------------------


def _variant_pairs(files: "dict[str, _File]", delegates: Mapping[str, str]):
    """``(path, variant name, variant def, base ref, base def)``: same-file ``<base>_...`` callers, then the registered ones."""
    for path, file in files.items():
        for fname, fn in file.funcs.items():
            owner, _, short = fname.rpartition(".")
            for node in fn.calls:
                hit = _resolve_call(node, owner, file)
                if hit is not None and hit[1] is not fn and short.startswith(hit[0].rpartition(".")[2] + "_"):
                    yield path, fname, fn, f"{path}::{hit[0]}", hit[1]
                    break
    for variant, base in delegates.items():
        v_fn, b_fn = _resolve(files, variant), _resolve(files, base)
        if v_fn is not None and b_fn is not None:
            yield variant.partition("::")[0], variant.partition("::")[2], v_fn, base, b_fn


def _dropped_check(
    files: Iterable[Path], repo_root: Path, delegates: Mapping[str, str] | None = None, *, min_files: int = 1, allow_unparsed: bool = False
) -> FileCheck:
    def judge(facts: "dict[str, _File]") -> list[ForwardingFinding]:
        out: list[ForwardingFinding] = []
        for path, fname, fn, base_ref, g in _variant_pairs(facts, delegates or {}):
            calls = _calls_to(fn, _short(base_ref))
            if not calls:
                continue
            passed = [_passed(c, g) for c in calls]
            if any(star for _, star in passed):
                continue
            supplied = set().union(*(names for names, _ in passed))
            out.extend(ForwardingFinding("dropped_variant_param", path, fname, calls[0].lineno, base_ref, p) for p in g.optional if p not in supplied)
        return out

    return _check(files, repo_root, judge, min_files=min_files, allow_unparsed=allow_unparsed)


@checked_per_file(_dropped_check)
def find_dropped_variant_params(
    files: Iterable[Path], repo_root: Path, delegates: Mapping[str, str] | None = None, *, min_files: int = 1, allow_unparsed: bool = False
) -> list[ForwardingFinding]:
    """Optional parameters of a base function its variant neither forwards nor passes through ``**kwargs``."""
    return run_check(_dropped_check(files, repo_root, delegates, min_files=min_files, allow_unparsed=allow_unparsed))


# ---------------------------------------------------------------------------
# Arguments in scope but not passed
# ---------------------------------------------------------------------------


def _call_target(node: _Call, fname: str, owner: str, file: "_File", files, delegates) -> "tuple[str, _Fn] | None":
    """The def a call reaches: a same-file function, or a registered variant's base through ``self.<base>(...)``."""
    path = file.path
    hit = _resolve_call(node, owner, file)
    if hit is not None:
        return f"{path}::{hit[0]}", hit[1]
    base_ref = delegates.get(f"{path}::{fname}")
    if base_ref and _is_self_call(node, _short(base_ref)):
        base = _resolve(files, base_ref)
        return (base_ref, base) if base is not None else None
    return None


def _omitted_by_call(fname: str, fn: "_Fn", context) -> list[ForwardingFinding]:
    """The findings of one function: what its calls omit, and what the helpers it calls omit on the way further."""
    file, files, delegates, _ = context
    path = file.path
    have = fn.params - {"self", "cls"}
    out: list[ForwardingFinding] = []
    for node in fn.calls:
        target = _call_target(node, fname, fname.rpartition(".")[0], file, files, delegates)
        if target is None or target[1] is fn:
            continue
        names, star = _passed(node, target[1])
        stored = node.own_keys if star else None
        if not star:
            omitted = [p for p in target[1].none_default if p in have]
        elif stored is not None:
            omitted = [p for p in target[1].optional if p in have and p not in stored]
        else:
            continue
        out.extend(ForwardingFinding("available_not_passed", path, fname, node.lineno, target[0], p) for p in omitted if p not in names)
        out.extend(_omitted_past_helper(fname, fn, target, node.lineno, context))
    return out


def _omitted_past_helper(fname: str, fn: "_Fn", helper: "tuple[str, _Fn]", lineno: int, context) -> list[ForwardingFinding]:
    """``fn`` has an optional ``p``, ``helper`` has neither ``p`` nor ``**kwargs``, and calls a function without its ``p``."""
    file, files, delegates, defined = context
    path = file.path
    helper_ref, middle = helper
    if not helper_ref.startswith(f"{path}::") or middle.has_kwarg:
        return []
    wanted = set(fn.optional) - middle.params
    helper_name = helper_ref.partition("::")[2]
    out: list[ForwardingFinding] = []
    for node in middle.calls:
        target = _call_target(node, helper_name, helper_name.rpartition(".")[0], file, files, delegates)
        target = target or _through_module(node, file, defined)
        if target is None or target[1] is middle or target[1] is fn:
            continue
        names, star = _passed(node, target[1])
        if not star:
            out.extend(
                ForwardingFinding("lost_through_helper", path, fname, lineno, target[0], p) for p in target[1].optional if p in wanted and p not in names
            )
    return out


def _available_check(
    files: Iterable[Path], repo_root: Path, delegates: Mapping[str, str] | None = None, *, min_files: int = 1, allow_unparsed: bool = False
) -> FileCheck:
    def judge(facts: "dict[str, _File]") -> list[ForwardingFinding]:
        out: list[ForwardingFinding] = []
        defined = _defined_where(facts)
        for file in facts.values():
            for fname, fn in file.funcs.items():
                out.extend(_omitted_by_call(fname, fn, (file, facts, delegates or {}, defined)))
        return out

    return _check(files, repo_root, judge, min_files=min_files, allow_unparsed=allow_unparsed)


@checked_per_file(_available_check)
def find_available_but_not_passed(
    files: Iterable[Path], repo_root: Path, delegates: Mapping[str, str] | None = None, *, min_files: int = 1, allow_unparsed: bool = False
) -> list[ForwardingFinding]:
    """Calls to a same-file function (or a registered variant's base) that omit an optional ``None``-default parameter ``p``
    while the caller has a parameter named ``p``, directly or through one helper that has no such parameter.

    A call that only passes the caller's own ``**kwargs`` on omits every parameter the caller declares, so there any optional
    ``p`` counts, whatever its default."""
    return run_check(_available_check(files, repo_root, delegates, min_files=min_files, allow_unparsed=allow_unparsed))


# ---------------------------------------------------------------------------
# Delegates that lose injected state
# ---------------------------------------------------------------------------


def _self_attrs(fn: _Func, *, stored: bool) -> set[str]:
    """Private ``self._x`` attributes ``fn`` stores (``stored=True``) or reads, including ``getattr(self, "_x", ...)``."""
    out: set[str] = set()
    for node in _fast_walk(fn):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and node.attr.startswith("_")
            and not node.attr.startswith("__")
            and isinstance(node.ctx, ast.Store) == stored
        ):
            out.add(node.attr)
        elif not stored and isinstance(node, ast.Call) and getattr(node.func, "id", None) == "getattr" and len(node.args) >= 2:
            obj, attr = node.args[0], node.args[1]
            if isinstance(obj, ast.Name) and obj.id == "self" and isinstance(attr, ast.Constant) and str(attr.value).startswith("_"):
                out.add(str(attr.value))
    return out


def _by_class(methods: "Iterable[tuple[str, _Fn]]") -> "dict[str, dict[str, _Fn]]":
    """``{"Outer": {"Outer.m": f, "Outer.Inner.m": g}, "Outer.Inner": {"Outer.Inner.m": g}}``: the methods below each class."""
    found: "dict[str, dict[str, _Fn]]" = {}
    for name, fn in methods:
        above = name.rpartition(".")[0]
        while above:
            found.setdefault(above, {})[name] = fn
            above = above.rpartition(".")[0]
    return found


class _Index:
    """Cross-file lookups the delegate check needs: module functions by name, import aliases, methods bound after the class
    body (``Cls.m = alias``), functions written as methods (``def f(self: "Cls")``), and private attributes injected from
    outside an object (``obj._x = ...`` or ``setattr(obj, "_x", ...)`` on anything but ``self``)."""

    def __init__(self, files: "dict[str, _File]", methods: Mapping[str, str]) -> None:
        self.files = files
        self.methods = methods
        self.top: "dict[str, list[_Fn]]" = {}
        for file in files.values():
            for name, fn in file.top:
                self.top.setdefault(name, []).append(fn)
        self.aliases = {asname: name for file in files.values() for asname, name in file.aliases}
        self.bound = dict(self._bound_methods())
        self.injected: set[str] = set().union(*(file.injected for file in files.values()))
        # what runs as a method of a class without standing in its body, by the name of the class: every class asks
        self._given = _by_class((name, ran) for name, ref in methods.items() if (ran := _resolve(files, ref)) is not None)
        self._bound_to = _by_class(self.bound.items())
        self._annotated: "dict[Any, list[tuple[str, _Fn]]]" = {}
        for name, fns in self.top.items():
            for fn in fns:
                self._annotated.setdefault(fn.self_annotation, []).append((name, fn))

    def unique(self, name: str) -> "_Fn | None":
        """The one module-level function called ``name`` (through its import alias), or None when absent or ambiguous."""
        cands = self.top.get(self.aliases.get(name, name), [])
        return cands[0] if len(cands) == 1 else None

    def _bound_methods(self):
        """``(Cls.m, def)`` for every module-level ``Cls.m = f``."""
        for file in self.files.values():
            for target, value in file.bound:
                fn = self.unique(value)
                if fn is not None:
                    yield target, fn

    def method(self, cls: str, name: str, file: "_File") -> "_Fn | None":
        """``cls.name`` through ``methods``, the class body, or a post-hoc binding."""
        ref = self.methods.get(f"{cls}.{name}")
        if ref:
            return _resolve(self.files, ref)
        return file.funcs.get(f"{cls}.{name}") or self.bound.get(f"{cls}.{name}")

    def class_methods(self, cls: str, body: "dict[str, _Fn]") -> "dict[str, _Fn]":
        """Every def that runs as a method of ``cls``: body, ``methods``, post-hoc bindings and ``self: "Cls"`` functions."""
        out = {**body, **self._given.get(cls, {}), **self._bound_to.get(cls, {})}
        for name, fn in self._annotated.get(cls, ()):
            out.setdefault(f"{cls}.{name}", fn)
        return out

    def reachable(self, entry: "_Fn", cls: str, file: "_File", depth: int = 6) -> "list[_Fn]":
        """``entry`` plus what it reaches with the same object (``self.m()``, ``f(self, ...)``), up to ``depth`` calls deep."""
        seen: "list[_Fn]" = []
        frontier = [entry]
        for _ in range(depth):
            fresh = [fn for fn in frontier if not any(fn is s for s in seen)]
            seen.extend(fresh)
            frontier = [nxt for fn in fresh for nxt in self._callees(fn, cls, file)]
        return seen

    def _callees(self, fn: "_Fn", cls: str, file: "_File"):
        """Defs ``fn`` calls with its own object."""
        for node in fn.calls:
            if node.attr is not None and node.base == "self":
                target = self.method(cls, node.attr, file)
            elif node.func_id is not None and node.self_first:
                target = self.unique(node.func_id)
            else:
                target = None
            if target is not None:
                yield target


def _loop_constants(fn: _Func) -> dict[str, set[str]]:
    """Names a for-loop binds to a tuple / list of string constants: ``for a in ("_x", "_y"): ...``."""
    out: dict[str, set[str]] = {}
    for n in nodes_of(fn, ast.For):
        if isinstance(n, ast.For) and isinstance(n.target, ast.Name) and isinstance(n.iter, (ast.Tuple, ast.List)):
            out.setdefault(n.target.id, set()).update(str(e.value) for e in n.iter.elts if isinstance(e, ast.Constant) and isinstance(e.value, str))
    return out


def _call_facts(node: ast.Call, fn: _Func) -> _Call:
    f = node.func
    attr = f.attr if isinstance(f, ast.Attribute) else None
    base = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else None
    star = any(k.arg is None for k in node.keywords) or any(isinstance(a, ast.Starred) for a in node.args)
    return _Call(
        f.id if isinstance(f, ast.Name) else None,
        attr,
        base,
        node.lineno,
        frozenset(k.arg for k in node.keywords if k.arg is not None),
        len(node.args),
        star,
        _keys_in_own_kwargs(node, fn) if star else None,
        bool(node.args) and getattr(node.args[0], "id", None) == "self",
    )


def _set_on(fn: _Func, names: "set[str]") -> "dict[str, set[str]]":
    """Attributes ``fn`` sets on each of *names*: ``var._x = ...``, ``setattr(var, "_x", ...)`` and a copy loop over constant names."""
    if not names:
        return {}
    loops = _loop_constants(fn)
    out: "dict[str, set[str]]" = {name: set() for name in names}
    for node in nodes_of(fn, ast.Attribute, ast.Call):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and getattr(node.value, "id", None) in out:
            out[node.value.id].add(node.attr)  # type: ignore[attr-defined]
        elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "setattr" and len(node.args) >= 2 and getattr(node.args[0], "id", None) in out:
            key = node.args[1]
            out[node.args[0].id] |= {str(key.value)} if isinstance(key, ast.Constant) else loops.get(getattr(key, "id", ""), set())  # type: ignore[attr-defined]
    return out


@dataclass(eq=False)  # told apart by identity: two defs with equal facts are still two defs
class _Fn:
    """What the three checks need of one module-level function or method."""

    path: str
    positional: list[str]
    optional: list[str]  # parameters with a default
    none_default: list[str]  # those whose default is None
    params: set[str]
    has_kwarg: bool
    self_annotation: Any  # the annotation of a first parameter named ``self``
    calls: list[_Call]
    self_stored: set[str]
    self_read: set[str]
    call_bound: list[tuple[str, str]]  # (local name, the bare name of what it was bound to a call of)
    imported_as: list[tuple[str, str]]  # (name, asname) of every ``from x import name as asname`` inside
    set_on: "dict[str, set[str]]"


def _fn_facts(fn: _Func, path: str) -> _Fn:
    calls = [_call_facts(n, fn) for n in nodes_of(fn, ast.Call) if isinstance(n, ast.Call)]
    defaulted = _defaulted(fn)
    args = fn.args.args
    annotation = args[0].annotation if args and args[0].arg == "self" else None
    bound = [(name, value.func.id) for name, value in name_bindings(fn) if isinstance(value, ast.Call) and isinstance(value.func, ast.Name)]
    return _Fn(
        path,
        _positional(fn),
        [p for p, _ in defaulted],
        [p for p, d in defaulted if isinstance(d, ast.Constant) and d.value is None],
        _params(fn),
        fn.args.kwarg is not None,
        annotation.value if isinstance(annotation, ast.Constant) else getattr(annotation, "id", None),
        calls,
        _self_attrs(fn, stored=True),
        _self_attrs(fn, stored=False),
        bound,
        [(a.name, a.asname) for n in nodes_of(fn, ast.ImportFrom) if isinstance(n, ast.ImportFrom) for a in n.names if a.asname],
        _set_on(fn, {name for name, _ in bound}),
    )


@dataclass
class _File:
    """What the three checks need of one file."""

    path: str
    funcs: "dict[str, _Fn]" = field(default_factory=dict)  # see _functions
    top: "list[tuple[str, _Fn]]" = field(default_factory=list)  # every module-level def, redefinitions included
    classes: "list[tuple[str, dict[str, _Fn]]]" = field(default_factory=list)  # (class name, {Class.method: facts})
    bases: "dict[str, list[str]]" = field(default_factory=dict)
    imported: "set[str]" = field(default_factory=set)  # the names import statements bind
    aliases: "list[tuple[str, str]]" = field(default_factory=list)  # (asname, name) of every ``from`` import
    bound: "list[tuple[str, str]]" = field(default_factory=list)  # ("Cls.m", f) of every module-level ``Cls.m = f``
    injected: "set[str]" = field(default_factory=set)  # private attributes assigned on some object other than ``self``


def _injected(tree: ast.Module) -> set[str]:
    """Private attribute names assigned on some object other than ``self``."""
    out: set[str] = set()
    for n in nodes_of(tree, ast.Attribute, ast.Call):
        if (
            isinstance(n, ast.Attribute)
            and isinstance(n.ctx, ast.Store)
            and n.attr.startswith("_")
            and not n.attr.startswith("__")
            and not (isinstance(n.value, ast.Name) and n.value.id == "self")
        ):
            out.add(n.attr)
        elif (
            isinstance(n, ast.Call)
            and getattr(n.func, "id", None) == "setattr"
            and len(n.args) >= 2
            and isinstance(n.args[1], ast.Constant)
            and str(n.args[1].value).startswith("_")
        ):
            out.add(str(n.args[1].value))
    return out


def _file_facts(parsed: ParsedFile) -> _File:
    tree = parsed.tree
    made: "dict[int, _Fn]" = {}

    def facts(node: _Func) -> _Fn:
        if id(node) not in made:
            made[id(node)] = _fn_facts(node, parsed.rel)
        return made[id(node)]

    imports = [n for n in nodes_of(tree, ast.Import, ast.ImportFrom)]
    return _File(
        parsed.rel,
        funcs={name: facts(node) for name, node in _functions(tree).items()},
        top=[(n.name, facts(n)) for n in tree.body if isinstance(n, _FUNC_TYPES)],
        classes=[
            (cls.name, {f"{cls.name}.{i.name}": facts(i) for i in cls.body if isinstance(i, _FUNC_TYPES)}) for cls in tree.body if isinstance(cls, ast.ClassDef)
        ],
        bases=_class_bases(tree),
        imported={(a.asname or a.name).partition(".")[0] for n in imports for a in n.names},
        aliases=[(a.asname, a.name) for n in imports if isinstance(n, ast.ImportFrom) for a in n.names if a.asname],
        bound=[
            (f"{target.value.id}.{target.attr}", value.id)
            for node in tree.body
            for target, value in assigned(node)
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and isinstance(value, ast.Name)
        ],
        injected=_injected(tree),
    )


def _delegate_vars(fn: _Fn, cls: str) -> list[str]:
    """Local names bound to a new instance of ``cls`` (directly or through an import alias) inside ``fn``."""
    names = {cls} | {asname for name, asname in fn.imported_as if name == cls}
    return [name for name, called in fn.call_bound if called in names]


def _lost_state(idx: _Index, cls: str, file: _File, fname: str, fn: _Fn, method_names: set[str]):
    """Findings for each delegate of ``cls`` created in ``fn`` whose called method needs injected state it was not given."""
    init = idx.method(cls, "__init__", file)
    init_set = init.self_stored if init else set()
    for var in _delegate_vars(fn, cls):
        given = fn.set_on[var]
        for node in fn.calls:
            if node.attr is None or node.base != var:
                continue
            m = idx.method(cls, node.attr, file)
            if m is None:
                continue
            reach = idx.reachable(m, cls, file)
            external = set().union(*(r.self_read for r in reach)) - set().union(*(r.self_stored for r in reach)) - init_set
            # Only state injected from outside counts: an attribute nothing sets is an optional lookup, not state to lose.
            for attr in sorted((external & idx.injected) - given - method_names):
                yield ForwardingFinding("delegate_state_loss", fn.path, fname, node.lineno, f"{cls}.{node.attr}", attr)


def _delegate_check(
    files: Iterable[Path], repo_root: Path, methods: Mapping[str, str] | None = None, *, min_files: int = 1, allow_unparsed: bool = False
) -> FileCheck:
    def judge(facts: "dict[str, _File]") -> list[ForwardingFinding]:
        idx = _Index(facts, methods or {})
        out: list[ForwardingFinding] = []
        for file in facts.values():
            for cls, body in file.classes:
                funcs = idx.class_methods(cls, body)
                method_names = {k.rpartition(".")[2] for k in funcs}
                for fname, fn in funcs.items():
                    out.extend(_lost_state(idx, cls, file, fname, fn, method_names))
        return out

    return _check(files, repo_root, judge, min_files=min_files, allow_unparsed=allow_unparsed)


@checked_per_file(_delegate_check)
def find_delegate_state_loss(
    files: Iterable[Path], repo_root: Path, methods: Mapping[str, str] | None = None, *, min_files: int = 1, allow_unparsed: bool = False
) -> list[ForwardingFinding]:
    """Inside a method of class ``C``: ``obj = C(...)`` then ``obj.m(...)`` without first setting each private attribute that
    ``C.m`` (or anything it calls with the object) reads, that nothing on its path or in ``__init__`` sets, and that some code
    injects onto the object from outside."""
    return run_check(_delegate_check(files, repo_root, methods, min_files=min_files, allow_unparsed=allow_unparsed))
