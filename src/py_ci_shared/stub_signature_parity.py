"""A stub that replaces a callable in a test must accept every parameter of the callable it replaces.

``monkeypatch.setattr(data, "submit_approved", _submit)`` keeps passing after the real ``submit_approved`` gains a
keyword: the stub is never called with it until the code under test forwards it, and then the call raises a
``TypeError`` that production code catches and renders as "Unexpected error". The test is green and proves nothing
about the path it was written for. Dashboard cases this was built on (all fixed): six
``async def _submit(conn, submission_id, request, provider=None)`` stubs of ``data.submit_approved`` after it gained
``expected_dry_run``; ``lambda *_a: ["t1"]`` for ``store.missing_detail_transaction_ids``, whose caller passes
``limit=`` by keyword; ``lambda job_uid, fl_cid: "questions"`` for ``_confirm_dialog._questions_line`` after it gained
``saved_answers``.

The rule (:func:`missing_parameters`), per parameter of the REAL callable:

* positional-only: the stub has a positional slot at that index, or ``*args``;
* positional-or-keyword WITHOUT a default: a positional slot at that index (any name: callers pass required
  arguments positionally), ``*args``, or a parameter of the same name;
* positional-or-keyword WITH a default, and keyword-only: the same name, or ``**kwargs`` (callers pass these by
  keyword, which is exactly what ``*args`` cannot take);
* the real ``*args`` / ``**kwargs`` are not required of the stub: they name no parameter, and a real
  ``ensure_configured(**connect_kwargs)`` called bare everywhere would make every ``lambda: None`` a finding.

Two halves share that rule:

* :mod:`py_ci_shared.stub_signature_guard`, an opt-in pytest plugin (``stub_signature_guard = true`` in
  ``[tool.py_ci_shared]``, or ``-p py_ci_shared.stub_signature_guard``): it checks every ``monkeypatch.setattr`` at
  run time against the live object, so it sees through re-exports, decorators and instances;
* this module's static scan (:func:`find_stub_signature_parity`): ``<monkeypatch>.setattr(module_or_class, "name",
  stub)``, ``<monkeypatch>.setattr("pkg.mod.name", stub)``, ``patch("pkg.mod.name", stub_or_new=...)``,
  ``patch.object(module_or_class, "name", ...)`` (also ``side_effect=``) and ``patch.multiple`` where the stub is a
  lambda or a ``def`` in the same file and the target is a ``def`` of the project, inside the scanned folder or
  outside it: re-exports, star imports, modules that another module imported, a ``def`` below ``if`` or ``try`` and
  inherited methods are followed. Of two functions that a name can be, one that takes the stub is enough. Anything it
  cannot resolve (an instance, a builtin, a third-party module) is skipped; the plugin covers those.

A stub with ``**kwargs`` that has no place for a required parameter is fine as long as every call in the project passes
that parameter by keyword. The plugin knows no callers and reports it.

Relation to :mod:`py_ci_shared.spec_bound_doubles`: that gate makes a ``Mock`` reaching duck-typed code carry a
spec, so it cannot invent ATTRIBUTES the real object lacks. This one is the other direction for hand-written
FUNCTION doubles: the stub must not refuse ARGUMENTS the real callable takes. A ``create_autospec`` mock satisfies
both; a ``Mock`` without a spec accepts any arguments and is not this gate's subject.

Usage in a consumer's meta test::

    from py_ci_shared.stub_signature_parity import assert_stub_signature_parity

    def test_stubs_accept_what_the_real_callables_take():
        assert_stub_signature_parity("tests", baseline_path="baselines/stub_signature_parity.json", min_judged=100)

``min_judged`` keeps the wiring alive: with ``"tests"`` as the root the gate used to find none of the real functions, and passed.
"""

from __future__ import annotations

import ast
import inspect
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple, Optional, Union

from ._core import Baseline, EmptyScanError, Finding, ImportAliases, ParsedFile, ScanResult, nodes_of, parent_of
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.outcome import add_note
from ._core.shared_helpers import final_name
from ._core.source import resolve_cached, spelled_out
from ._patch_calls import stand_ins
from ._real_functions import FUNCTIONS, Call, Function, Project, package_of, project_top
from ._patch_calls import patched_name

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_PATCHER_NAMES",
    "RULE",
    "Param",
    "assert_stub_signature_parity",
    "describe",
    "find_stub_signature_parity",
    "missing_parameters",
    "params_of_callable",
    "params_of_node",
]

RULE = "stub-signature-parity"
#: Receiver names whose ``.setattr(...)`` is a monkeypatch (``with pytest.MonkeyPatch.context() as mp``).
DEFAULT_PATCHER_NAMES = frozenset({"monkeypatch", "mp", "m"})
POSONLY, POK, VARARG, KWONLY, VARKW = "posonly", "pok", "vararg", "kwonly", "varkw"


@dataclass(frozen=True)
class Param:
    """One parameter: its name, kind (``posonly``/``pok``/``vararg``/``kwonly``/``varkw``) and whether it has a default."""

    name: str
    kind: str
    has_default: bool = False


_INSPECT_KINDS = {
    inspect.Parameter.POSITIONAL_ONLY: POSONLY,
    inspect.Parameter.POSITIONAL_OR_KEYWORD: POK,
    inspect.Parameter.VAR_POSITIONAL: VARARG,
    inspect.Parameter.KEYWORD_ONLY: KWONLY,
    inspect.Parameter.VAR_KEYWORD: VARKW,
}


def params_of_callable(fn: Any) -> Optional[tuple[Param, ...]]:
    """The parameters of a live callable, or None when it has no inspectable signature (some builtins)."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError) as exc:
        logger.debug("signature could not be read: %s", type(exc).__name__)
        return None
    return tuple(Param(p.name, _INSPECT_KINDS[p.kind], p.default is not p.empty) for p in sig.parameters.values())


def params_of_node(node: Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda]) -> tuple[Param, ...]:
    """The parameters of a ``def`` or ``lambda`` as written."""
    a = node.args
    positional = list(a.posonlyargs) + list(a.args)
    first_default = len(positional) - len(a.defaults)
    out = [Param(arg.arg, POSONLY if i < len(a.posonlyargs) else POK, i >= first_default) for i, arg in enumerate(positional)]
    if a.vararg is not None:
        out.append(Param(a.vararg.arg, VARARG))
    out += [Param(arg.arg, KWONLY, default is not None) for arg, default in zip(a.kwonlyargs, a.kw_defaults)]
    if a.kwarg is not None:
        out.append(Param(a.kwarg.arg, VARKW))
    return tuple(out)


def missing_parameters(real: Sequence[Param], stub: Sequence[Param]) -> list[str]:
    """Names of the real callable's parameters the stub cannot accept (the module docstring has the rule)."""
    stub_kinds = {p.kind for p in stub}
    stub_positional = [p for p in stub if p.kind in (POSONLY, POK)]
    stub_names = {p.name for p in stub if p.kind in (POK, KWONLY)}
    missing: list[str] = []
    index = 0
    for p in real:
        if p.kind in (POSONLY, POK):
            by_position = VARARG in stub_kinds or index < len(stub_positional)
            by_name = VARKW in stub_kinds or p.name in stub_names
            index += 1
            ok = by_position if p.kind == POSONLY else (by_name if p.has_default else by_position or p.name in stub_names)
        elif p.kind == KWONLY:
            ok = VARKW in stub_kinds or p.name in stub_names
        else:
            continue  # a variadic of the real one names no parameter (module docstring)
        if not ok:
            missing.append(p.name)
    return missing


def describe(params: Sequence[Param]) -> str:
    """``(a, b=..., *, c)`` for a message."""
    parts: list[str] = []
    star_done = False
    for i, p in enumerate(params):
        if p.kind == KWONLY and not star_done:
            parts.append("*")
        if p.kind in (VARARG, KWONLY, VARKW):
            star_done = True
        prefix = {VARARG: "*", VARKW: "**"}.get(p.kind, "")
        parts.append(prefix + p.name + ("=..." if p.has_default else ""))
        if p.kind == POSONLY and (i + 1 == len(params) or params[i + 1].kind != POSONLY):
            parts.append("/")
    return "(" + ", ".join(parts) + ")"


# ---- static scan ---------------------------------------------------------------------------------------------------


class _Stub(NamedTuple):
    """What is kept of one stub: enough to hold it against the real function and to name it."""

    label: str
    params: tuple[Param, ...]
    takes_any_name: bool


class _Site(NamedTuple):
    """One stand-in of a test file, before the real function is looked up."""

    line: int
    where: str
    dotted: Optional[str]  # the name that is replaced, None when the source does not tell
    stub: _Stub


class _Misfit(NamedTuple):
    """A stub that has no place for a parameter of what it replaces."""

    path: str
    line: int
    where: str
    stub: _Stub
    refused: list[tuple[Function, list[str]]]  # each function that the name can be, with the parameters that the stub cannot accept


class _Judged(NamedTuple):
    """What the stubs of some files are worth."""

    misfits: list[_Misfit]
    judged: int  # how many could be held against the real function
    unexplained: int  # how many replace something of the project that is no plain ``def``


def _is_watched(call: ast.Call, patchers: frozenset[str]) -> bool:
    """Whether *call*, if it is a ``setattr``, is that of a monkeypatch: the builtin one, and that of any other object, is no patch that a test takes back."""
    func = call.func
    return final_name(func) != "setattr" or (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in patchers)


def _where(call: ast.Call, tree: ast.Module) -> str:
    """The function that holds *call*, or that it decorates."""
    node = parent_of(tree, call)
    while node is not None and not isinstance(node, (*FUNCTIONS, ast.Module)):
        node = parent_of(tree, node)
    return node.name if isinstance(node, FUNCTIONS) else "<module>"


def _findings_in(tree: ast.Module, rel: str, package: str, patchers: frozenset[str]) -> list[_Site]:  # noqa: ARG001 -- the file that is walked
    """The stand-ins of one test file, as far as the file alone tells them."""
    aliases = ImportAliases.from_tree(tree, package=package or None, scoped=True)
    sites: list[_Site] = []
    for call in nodes_of(tree, ast.Call):
        for replaced, stub in stand_ins(call, tree) if _is_watched(call, patchers) else ():
            label = "lambda" if isinstance(stub, ast.Lambda) else stub.name
            kept = _Stub(label, params_of_node(stub), stub.args.kwarg is not None)
            sites.append(_Site(call.lineno, _where(call, tree), patched_name(replaced, aliases), kept))
    return sites


def _judge(sites: Iterable[_Site], rel: str, folder: Path, project: Project) -> _Judged:
    misfits: list[_Misfit] = []
    judged = unexplained = 0
    for site in sites:
        dotted = site.dotted
        real = project.functions(dotted, folder) if dotted is not None else []
        if dotted is not None and not real:
            unexplained += project.holds(dotted, folder)
        judged += bool(real)
        refused = [(function, missing_parameters(params_of_node(function.node), site.stub.params)) for function in real]
        if refused and all(missing for _, missing in refused):
            misfits.append(_Misfit(rel, site.line, site.where, site.stub, refused))
    return _Judged(misfits, judged, unexplained)


def _still_missing(function: Function, missing: list[str], calls: Sequence[Call]) -> list[str]:
    """*missing* without the parameters that every caller passes by keyword, which the ``**kwargs`` of a stub takes. No known caller is no such caller."""
    by_name = {p.name for p in params_of_node(function.node) if p.kind == POK and calls and all(p.name in call.keywords for call in calls)}
    return [name for name in missing if name not in by_name]


def _as_finding(misfit: _Misfit, calls: Mapping[tuple[Path, int], list[Call]]) -> Optional[Finding]:
    """The finding for *misfit*, None when one of the functions that the name can be takes the stub after all, as its callers call it."""
    refused = misfit.refused
    if misfit.stub.takes_any_name:
        refused = [(real, _still_missing(real, missing, calls.get(real.place, []))) for real, missing in refused]
    if not all(missing for _, missing in refused):
        return None
    real, missing = refused[0]
    return Finding(
        misfit.path,
        misfit.line,
        RULE,
        f"{misfit.where}: stub {misfit.stub.label}{describe(misfit.stub.params)} replaces {real.name}{describe(params_of_node(real.node))} "
        f"but cannot accept {', '.join(missing)}",
    )


def _scan_check(
    root: Union[str, Path],
    report: "Callable[[list[Finding], int, int], Any]",
    *,
    patcher_names: Iterable[str],
    package_roots: Iterable[Union[str, Path]],
    min_files: int,
    allow_unparsed: bool,
    use_git: Optional[bool],
) -> FileCheck:
    """The check over the tests under *root*: ``report`` gets the findings, sorted by path and line, and the two counts of :class:`_Judged`.

    The files under *root* are parsed by the pass. The modules that their names lead to, and the production code that calls those, are not known before the
    walk: :class:`~py_ci_shared._real_functions.Project` reads them when a name leads there."""
    resolved = resolve_cached(root)
    top = project_top(resolved)
    more = [resolve_cached(folder) for folder in package_roots]
    patchers = frozenset(patcher_names)
    sites: "dict[str, list[_Site]]" = {}

    def path_of(rel: str) -> Path:
        return resolved.joinpath(*rel.split("/"))

    def visit(parsed: ParsedFile) -> None:
        text = spelled_out(parsed.source)
        if "setattr" in text or "patch" in text:  # a patch site is `<patcher>.setattr(...)` or a `patch...` call: a file spelling neither has none
            sites[parsed.rel] = _findings_in(parsed.tree, parsed.rel, package_of(path_of(parsed.rel), top, more), patchers)

    def finish(scan: ScanResult) -> Any:
        scan.assert_ok(allow_unparsed=allow_unparsed)
        project = Project(scan, root, package_roots=more, allow_unparsed=allow_unparsed, use_git=use_git)
        files = [_judge(sites[file.rel], file.rel, path_of(file.rel).parent, project) for file in scan.files if file.rel in sites]
        misfits = [misfit for judged in files for misfit in judged.misfits]
        calls = project.calls_of(real for misfit in misfits if misfit.stub.takes_any_name for real, _ in misfit.refused)
        found = [finding for finding in (_as_finding(misfit, calls) for misfit in misfits) if finding is not None]
        return report(sorted(found, key=lambda f: (f.path, f.line)), sum(one.judged for one in files), sum(one.unexplained for one in files))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git, keep_files=True)


def _find_check(
    root: Union[str, Path],
    *,
    patcher_names: Iterable[str] = DEFAULT_PATCHER_NAMES,
    package_roots: Iterable[Union[str, Path]] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    return _scan_check(
        root,
        lambda found, judged, unexplained: found,
        patcher_names=patcher_names,
        package_roots=package_roots,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )


@checked_per_file(_find_check)
def find_stub_signature_parity(
    root: Union[str, Path],
    *,
    patcher_names: Iterable[str] = DEFAULT_PATCHER_NAMES,
    package_roots: Iterable[Union[str, Path]] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every stub under *root* that cannot accept a parameter of the ``def`` it replaces, sorted by path and line.

    *root* may be the ``tests`` folder alone: the real function is looked up in the project around it, from the folder of each test upwards to the ``.git`` or
    ``pyproject.toml``, and in *package_roots*, which are more folders that imports start from. Raises ``EmptyScanError`` when fewer than *min_files* files
    parsed and ``UnparsedFilesError`` for a file that cannot be read or parsed (unless *allow_unparsed*), one that a patch leads to included: a gate that
    cannot read the code must not pass it."""
    return run_check(
        _find_check(root, patcher_names=patcher_names, package_roots=package_roots, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    )


def _assert_check(
    root: Union[str, Path],
    *,
    patcher_names: Iterable[str] = DEFAULT_PATCHER_NAMES,
    package_roots: Iterable[Union[str, Path]] = (),
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    min_judged: int = 0,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def judge(found: list[Finding], judged: int, unexplained: int) -> None:
        if judged < min_judged:
            raise EmptyScanError(
                f"only {judged} stub(s) under {root} could be held against the real function, expected at least {min_judged}: check package_roots, the folders "
                "that the imports of the tests start from"
            )
        guidance = "give the stub the missing parameters (or **kwargs), so a new argument of the real callable reaches the test as a failure"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="stub_signature_parity", refresh_command="PY_CI_SHARED_REFRESH=stub_signature_parity")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        elif found:
            raise AssertionError(f"{len(found)} stub-signature-parity finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))
        others = f", {unexplained} more replace something of the project that is no plain def" if unexplained else ""
        add_note(f"{judged} stub(s) held against the real function{others}")

    return _scan_check(
        root,
        judge,
        patcher_names=patcher_names,
        package_roots=package_roots,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    )


@checked_per_file(_assert_check, weight=10)
def assert_stub_signature_parity(
    root: Union[str, Path],
    *,
    patcher_names: Iterable[str] = DEFAULT_PATCHER_NAMES,
    package_roots: Iterable[Union[str, Path]] = (),
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    min_judged: int = 0,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any stub that cannot accept a parameter of what it replaces, or with *baseline_path* on any finding the
    baseline does not accept.

    *min_judged* is how many stubs have to be held against a real function at least: with fewer the gate does not reach the code that the tests
    replace. How many there were is said beside the PASS."""
    run_check(
        _assert_check(
            root,
            patcher_names=patcher_names,
            package_roots=package_roots,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            min_judged=min_judged,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
        )
    )
