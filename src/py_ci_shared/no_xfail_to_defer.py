"""xfail and skip may mark a limit outside the repository, never park a bug inside it.

An ``xfail`` turns a visible failure into a permanent quiet one, and a non-strict one also stops noticing when the bug
is fixed. The rule the fleet follows is that an ``xfail`` needs a reason naming what makes the failure impossible to
fix here -- a third-party library, the OS, the hardware, a tracked upstream issue -- and ``strict=True`` so a fix
turns it red. Per test file:

* ``xfail-not-strict``: ``pytest.mark.xfail(...)`` (decorator, ``pytestmark``, ``pytest.param(marks=...)``) without
  ``strict=True``, unless the repository sets ``xfail_strict = true`` (read from ``pyproject.toml``, ``pytest.ini``,
  ``setup.cfg`` or ``tox.ini`` under *repo_root*, or passed as ``xfail_strict=``); ``strict=False`` counts too. An
  xfail whose reason names an external component is exempt: a live model or network may pass by chance;
* ``no-reason``: an xfail or an unconditional ``pytest.mark.skip`` / ``pytest.skip()`` / ``pytest.xfail()`` with no
  reason text;
* ``untracked-reason``: an xfail (marker or ``pytest.xfail("...")``) or an unconditional skip whose reason names no external component
  (:data:`EXTERNAL_WORDS`, plus the caller's ``external=``) and no tracked issue (``#123``, ``ABC-123``, an URL).
  Free text is a judgement, so this rule is what the baseline ratchets: the count may only fall. The words are read
  where the file shows them: in the call (f-string parts included) or behind a name that is bound once to a text
  (``WHY = "too slow"`` above ``pytest.skip(WHY)``). A reason that comes from elsewhere (an import, a parameter, a
  call), or is built around such a variable (``f"{gap} ..."``), is not judged.

* ``known-gap-never-closes``: an unguarded call to ``known_gap(reason, gap_closed)`` whose ``gap_closed`` is a falsy literal
  (``False``, ``0``, ``None``): the gap can never close, so the helper can never fail and the call is a plain xfail. Inside an
  ``if``/``except`` the literal is fine: the branch is the measurement, and a closed gap never reaches the call.

``skipif`` (a condition on the environment) and ``importorskip`` are the right tools and are not judged.

``known_gap(reason, gap_closed)`` (``py_ci_shared.pytest_known_gap``, or a consumer's own copy such as ``tests._known_gap``)
xfails while a gap is open and fails once ``gap_closed`` is true. Because the reason is an argument and not a marker, the
xfail rules above could not see these sites, and every parked bug could move behind the helper. A call is therefore
judged as an imperative ``pytest.xfail(reason)``: no reason, or a reason naming no external component or tracked issue,
is a finding. The helper is resolved through the module's imports; *known_gap_modules* names the consumer's local
modules (matched as a dotted suffix, so ``from ._known_gap import known_gap`` and ``from _known_gap import known_gap``
both resolve to ``tests._known_gap``).
"""

from __future__ import annotations

import ast
import functools
from ._core.node_index import nodes_of
from ._core.ast_try import TRY_NODES
import operator
from ._core.unparse import unparse_stable
import configparser
import re
from typing import Callable
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional, Union

from ._core import DEFAULT_EXCLUDE, Finding, ImportAliases, ScanResult, parent_map
from ._core.node_index import walk as _fast_walk
from ._core.shared_helpers import argument, constant_of, name_bindings, value_behind
from ._gate_run import enforce_findings
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile
from ._core.documents import toml_of

__all__ = [
    "EXTERNAL_WORDS",
    "KNOWN_GAP_MODULES",
    "REFRESH_FLAG",
    "RULE_GAP_NEVER_CLOSES",
    "RULE_NOT_STRICT",
    "RULE_NO_REASON",
    "RULE_UNTRACKED",
    "assert_no_xfail_to_defer",
    "find_xfail_to_defer",
    "read_xfail_strict",
]

REFRESH_FLAG = "--refresh-xfail-baseline"
GATE = "xfail"
RULE_NOT_STRICT = "xfail-not-strict"
RULE_NO_REASON = "no-reason"
RULE_UNTRACKED = "untracked-reason"
RULE_GAP_NEVER_CLOSES = "known-gap-never-closes"
#: Where ``known_gap`` lives besides ``py_ci_shared.pytest_known_gap``: the local helper module of the consumers that had one first.
KNOWN_GAP_MODULES = ("tests._known_gap",)
_KNOWN_GAP_SHIPPED = "py_ci_shared.pytest_known_gap"
#: Words that name something outside the repository: libraries, platforms, hardware, upstream.
EXTERNAL_WORDS = frozenset(
    {"upstream", "third-party", "third party", "vendor", "bug in", "not supported by", "unsupported by", "platform", "os", "hardware"}
    | {"windows", "win32", "macos", "darwin", "linux", "posix", "wsl", "gpu", "cuda", "cupy", "rocm", "mps", "cpu", "python 3", "cpython", "pypy"}
    | {"numba", "numpy", "pandas", "polars", "pyarrow", "arrow", "scipy", "sklearn", "scikit-learn", "torch", "pytorch", "tensorflow", "jax"}
    | {"lightgbm", "xgboost", "catboost", "plotly", "kaleido", "matplotlib", "psycopg", "sqlalchemy", "asyncpg", "postgres", "sqlite", "redis"}
    | {"pydantic", "fastapi", "httpx", "requests", "aiohttp", "playwright", "selenium", "chromedriver", "stanza", "spacy", "transformers"}
    | {"openai", "anthropic", "openrouter", "flutter", "dart", "node", "docker", "git", "pytest", "hypothesis", "mypy", "ruff", "black"}
    | {"llm", "deepseek", "gpt", "claude", "gemini", "host", "machine", "runner", "network", "timing"}
)
_TRACKED = re.compile(r"#\d+|\b[A-Z][A-Z0-9]+-\d+\b|https?://|\bissue\b|\bgh-\d+", re.IGNORECASE)
_MARK_NAMES = {"xfail": "xfail", "skip": "skip"}
_NAMESPACES = frozenset({"pytest", "known_gap"})
#: The last names that :func:`_node_findings` can judge.
_JUDGED_NAMES = frozenset({"xfail", "skip", "skipif", "known_gap"})
_REASON_VARIABLE = re.compile(r"reason|xfail|gap|why|msg|message|note", re.IGNORECASE)


def read_xfail_strict(repo_root: Union[str, Path]) -> bool:
    """``xfail_strict`` from the repository's pytest configuration (pyproject, pytest.ini, setup.cfg, tox.ini)."""
    root = Path(repo_root)
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = toml_of(pyproject.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = {}
        value = data.get("tool", {}).get("pytest", {}).get("ini_options", {}).get("xfail_strict")
        if value is not None:
            return value is True or str(value).lower() == "true"
    for name, section in (("pytest.ini", "pytest"), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
        path = root / name
        if path.is_file():
            parser = configparser.ConfigParser()
            try:
                parser.read(path, encoding="utf-8")
            except configparser.Error:
                continue
            if parser.has_option(section, "xfail_strict"):
                return parser.get(section, "xfail_strict").strip().lower() in ("true", "1", "yes")
    return False


def _mark_kind(node: ast.expr, aliases: ImportAliases, tree: ast.AST) -> Optional[str]:
    """``"xfail"``/``"skip"`` for ``pytest.mark.xfail`` / ``pytest.mark.skip`` (called or bare), else None."""
    target = node.func if isinstance(node, ast.Call) else node
    name = aliases.qualified_name(target) or ""
    if name.startswith("pytest.mark."):
        leaf = name.rsplit(".", 1)[-1]
        if leaf == "skipif":
            # A condition that is constant true is an unconditional skip by another spelling; an environment test is not judged.
            return "skip" if isinstance(node, ast.Call) and _constant_truth(node, tree) else None
        return _MARK_NAMES.get(leaf)
    return None


_CONSTANT_OPS: dict[type, Callable[..., object]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
}


def _constant_value(node: ast.expr) -> tuple[bool, object]:
    """``(True, value)`` for a literal or a single comparison of two literals (``1 == 1``), else ``(False, None)``."""
    if isinstance(node, ast.Constant):
        return True, node.value
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _CONSTANT_OPS:
        left_ok, left = _constant_value(node.left)
        right_ok, right = _constant_value(node.comparators[0])
        if left_ok and right_ok:
            return True, _CONSTANT_OPS[type(node.ops[0])](left, right)
    return False, None


def _constant_truth(call: ast.Call, tree: ast.AST) -> bool:
    """True when the skipif condition is a constant that evaluates truthy."""
    condition = argument(call, 0, "condition")
    ok, value = _constant_value(value_behind(condition, tree)) if condition is not None else (False, None)
    return ok and bool(value)


def _reason_node(call: Optional[ast.Call], positional_reason: bool) -> Optional[ast.expr]:
    """The reason expression: ``reason=``/``msg=``, or the first positional argument of the imperative forms."""
    if call is None:
        return None
    for kw in call.keywords:
        if kw.arg in ("reason", "msg"):
            return kw.value
    if positional_reason and call.args:
        return call.args[0]
    return None


def _words(node: ast.expr, tree: ast.AST) -> tuple[list[str], list[str]]:
    """``(texts, names)`` of a reason: its string constants, and the names in it whose text this file does not show."""
    texts: list[str] = []
    names: list[str] = []
    pending, read = [node], {id(node)}
    while pending:
        for part in _fast_walk(pending.pop()):
            if isinstance(part, ast.Constant):
                texts += [part.value] if isinstance(part.value, str) else []
            elif isinstance(part, ast.Attribute):
                names.append(part.attr)
            elif isinstance(part, ast.Name):
                behind = value_behind(part, tree)
                if not isinstance(behind, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                    names.append(part.id)
                elif id(behind) not in read:
                    read.add(id(behind))
                    pending.append(behind)
    return texts, names


def _reason(call: Optional[ast.Call], tree: ast.AST, *, positional_reason: bool) -> tuple[Optional[str], bool]:
    """``(text, computed)``: every string constant of the reason, ``""`` for an empty one and None when there is no reason at all; and whether it holds
    words that are not in this file (``reason=gap``, ``f"{gap} [still open]"``), so that it cannot be judged."""
    node = _reason_node(call, positional_reason)
    if node is None:
        return None, False
    texts, names = _words(node, tree)
    text = " ".join(texts)
    return text, bool(names) and (not text or any(_REASON_VARIABLE.search(name) for name in names))


def _strict(call: Optional[ast.Call], tree: ast.AST) -> Optional[bool]:
    given = next((kw.value for kw in call.keywords if kw.arg == "strict"), None) if call is not None else None
    literal = constant_of(given, tree)
    return bool(literal.value) if literal is not None else (True if given is not None else None)


@functools.lru_cache(maxsize=1024)
def _is_tracked(reason: str, external: frozenset[str]) -> bool:
    text = reason.lower()
    return bool(_TRACKED.search(reason)) or any(re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text) for w in external)


def _judge_xfail(call: Optional[ast.Call], tree: ast.AST, *, imperative: bool, repo_strict: bool, external: frozenset[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    reason, computed = _reason(call, tree, positional_reason=imperative)
    external_limit = bool(reason) and not computed and _is_tracked(reason or "", external)
    if not imperative and not external_limit:  # an external, nondeterministic limit (a live LLM) may pass by chance
        strict = _strict(call, tree)
        if strict is False or (strict is None and not repo_strict):
            out.append((RULE_NOT_STRICT, "xfail without strict=True: a fix would stay green and unnoticed"))
    if computed:
        return out
    if not reason or not reason.strip():
        out.append((RULE_NO_REASON, "xfail with no reason"))
    elif not _is_tracked(reason, external):
        out.append((RULE_UNTRACKED, f"xfail reason names no external component or tracked issue: {reason[:100]!r}"))
    return out


def _is_known_gap(qualified: str, modules: frozenset[str]) -> bool:
    """Is *qualified* (``tests._known_gap.known_gap``, ``._known_gap.known_gap``, ``known_gap``) the ``known_gap`` helper?

    The shipped module matches exactly. A local module matches when its configured dotted name equals the call's module, or
    ends with it after any leading dots of a relative import are dropped (``._known_gap`` against ``tests._known_gap``)."""
    module, _, name = qualified.rpartition(".")
    if name != "known_gap":
        return False
    module = module.lstrip(".")
    if module == _KNOWN_GAP_SHIPPED:
        return True
    if not module:  # a bare ``known_gap(...)``: only when it was imported, which the alias map has already resolved
        return False
    return any(m == module or m.endswith("." + module) for m in modules)


def _known_gap_findings(call: ast.Call, tree: ast.AST, parents: "dict[int, Optional[ast.AST]]", repo_strict: bool, external: frozenset[str]) -> list[tuple[str, str]]:
    """The reason is judged as an xfail's. A falsy literal verdict is reported only when nothing guards the call: inside an
    ``if``/``except`` the branch IS the measurement (``if not wired: known_gap(..., gap_closed=False)``), and a closed gap
    simply never reaches the call, so the verdict cannot be wrong."""
    out = _judge_xfail(call, tree, imperative=True, repo_strict=repo_strict, external=external)
    verdict = constant_of(argument(call, 1, "gap_closed"), tree)
    if verdict is not None and not verdict.value and not _is_conditional(call, parents):
        out.append((RULE_GAP_NEVER_CLOSES, f"known_gap(gap_closed={verdict.value!r}) can never close, so it can never fail: it is a plain xfail"))
    return out


def _is_conditional(node: ast.AST, parents: "dict[int, Optional[ast.AST]]") -> bool:
    """An imperative ``pytest.skip()`` inside an ``if``/``except`` is a condition on the environment."""
    cur = parents.get(id(node))
    while cur is not None and not isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
        if isinstance(cur, (ast.If, ast.ExceptHandler, ast.IfExp, *TRY_NODES)):
            return True
        cur = parents.get(id(cur))
    return False


#: A test-selection condition: an option, an environment variable or xdist (``if not config.getoption("--run-fuzz")``).
_RUNTIME_CONDITION = re.compile(r"\b(getoption|getenv|environ|xdist|numprocesses|dist|fast|is_fast_mode|running_under_xdist)\b")


def _conditional_marker_calls(tree: ast.Module) -> set[int]:
    """ids of the mark calls bound to a name (``skip_fuzz = pytest.mark.skip(reason=...)``) in a scope with an ``if`` on a
    runtime condition: the marker is attached only while that condition holds, so its reason is not parked for good."""
    out: set[int] = set()
    scopes: list[ast.AST] = [tree, *(n for n in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef))]
    for scope in scopes:
        nodes = list(_fast_walk(scope))
        if not any(isinstance(n, ast.If) and _RUNTIME_CONDITION.search(unparse_stable(n.test)) for n in nodes):
            continue
        out.update(id(value) for _, value in name_bindings(scope) if isinstance(value, ast.Call))
    return out


def _find_check(
    tests_root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    repo_root: Optional[Union[str, Path]] = None,
    xfail_strict: Optional[bool] = None,
    external: Iterable[str] = (),
    exclude_parts: Iterable[str] = (),
    known_gap_modules: Iterable[str] = KNOWN_GAP_MODULES,
    use_git: Optional[bool] = None,
) -> FileCheck:
    gap_modules = frozenset(known_gap_modules)
    if xfail_strict is None:
        base = Path(repo_root) if repo_root is not None else (Path(tests_root).parent if isinstance(tests_root, (str, Path)) else Path("."))
        xfail_strict = read_xfail_strict(base)
    ext = EXTERNAL_WORDS | frozenset(w.lower() for w in external)
    findings: list[Finding] = []

    def visit(f: ParsedFile) -> None:
        if _JUDGED_NAMES.isdisjoint(f.words) or _NAMESPACES.isdisjoint(f.words):
            return  # every judged construct (xfail, a skip, a known_gap call) spells one of the first, under any import alias, and is reached through one of the others
        aliases = ImportAliases.from_tree(f.tree)
        parents = parent_map(f.tree)
        conditional: Optional[set[int]] = None  # looked for when there is a finding that it can excuse
        for node in [node for node in nodes_of(f.tree, ast.Call, ast.Attribute) if aliases.called(node) in _JUDGED_NAMES]:
            if isinstance(node, ast.Call) and isinstance(parents.get(id(node)), ast.Attribute):
                continue  # ``pytest.mark.xfail(...).with_args`` and similar: the outer call is judged
            results = _node_findings(node, f.tree, aliases, parents, xfail_strict, ext, gap_modules)
            if any(rule == RULE_UNTRACKED for rule, _ in results):
                conditional = _conditional_marker_calls(f.tree) if conditional is None else conditional
                if id(node) in conditional:
                    results = [r for r in results if r[0] != RULE_UNTRACKED]  # attached only under a runtime condition
            findings.extend(Finding(f.rel, getattr(node, "lineno", 1), rule, message) for rule, message in results)

    def finish(scan: ScanResult) -> "tuple[list[Finding], ScanResult]":
        findings.sort(key=lambda x: (x.path, x.line, x.rule))
        return findings, scan

    return FileCheck(tests_root, visit, finish, keep_files=True, exclude=DEFAULT_EXCLUDE | frozenset(exclude_parts), use_git=use_git)


def find_xfail_to_defer(
    tests_root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    repo_root: Optional[Union[str, Path]] = None,
    xfail_strict: Optional[bool] = None,
    external: Iterable[str] = (),
    exclude_parts: Iterable[str] = (),
    known_gap_modules: Iterable[str] = KNOWN_GAP_MODULES,
    use_git: Optional[bool] = None,
) -> tuple[list[Finding], ScanResult]:
    """``(findings, scan)`` over the test files under *tests_root*.

    *xfail_strict* defaults to the repository's ini (``repo_root`` defaults to the parent of a directory *tests_root*).
    *known_gap_modules* are the dotted names of the consumer's own modules defining ``known_gap`` (see the module docstring).
    """
    return run_check(
        _find_check(
            tests_root,
            repo_root=repo_root,
            xfail_strict=xfail_strict,
            external=external,
            exclude_parts=exclude_parts,
            known_gap_modules=known_gap_modules,
            use_git=use_git,
        )
    )


def _judge_skip(call: Optional[ast.Call], tree: ast.AST, label: str, external: frozenset[str]) -> list[tuple[str, str]]:
    """An unconditional skip parks a test for good: it needs a reason, and the reason must name an external limit or a tracked issue."""
    reason, computed = _reason(call, tree, positional_reason=True)
    if computed:
        return []
    if not reason or not reason.strip():
        return [(RULE_NO_REASON, f"{label} with no reason")]
    if _is_tracked(reason, external):
        return []
    return [(RULE_UNTRACKED, f"{label} reason names no external component or tracked issue: {reason[:100]!r}")]


def _node_findings(
    node: ast.AST,
    tree: ast.AST,
    aliases: ImportAliases,
    parents: "dict[int, Optional[ast.AST]]",
    repo_strict: bool,
    ext: frozenset[str],
    gap_modules: frozenset[str] = frozenset(KNOWN_GAP_MODULES),
) -> list[tuple[str, str]]:
    if isinstance(node, ast.Call):
        name = aliases.qualified_name(node.func) or ""
        if _is_known_gap(name, gap_modules):
            return _known_gap_findings(node, tree, parents, repo_strict, ext)
        if name == "pytest.xfail":
            return _judge_xfail(node, tree, imperative=True, repo_strict=repo_strict, external=ext)
        if name == "pytest.skip" and not _is_conditional(node, parents):
            return _judge_skip(node, tree, "pytest.skip()", ext)
    if not isinstance(node, (ast.Call, ast.Attribute)):
        return []
    parent = parents.get(id(node))
    if isinstance(node, ast.Attribute) and isinstance(parent, ast.Call) and parent.func is node:
        return []  # the Call node carries the arguments
    kind = _mark_kind(node, aliases, tree)  # type: ignore[arg-type]
    call = node if isinstance(node, ast.Call) else None
    if kind == "xfail":
        return _judge_xfail(call, tree, imperative=False, repo_strict=repo_strict, external=ext)
    if kind == "skip":
        return _judge_skip(call, tree, "pytest.mark.skip", ext)
    return []


def _assert_check(
    tests_root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    xfail_strict: Optional[bool] = None,
    external: Iterable[str] = (),
    exclude_parts: Iterable[str] = (),
    known_gap_modules: Iterable[str] = KNOWN_GAP_MODULES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> FileCheck:
    def report(result: Any) -> "None":
        findings, scan = result
        if allow_unparsed:
            scan.unparsed = []
        enforce_findings(
            findings,
            scan,
            gate=GATE,
            flag=REFRESH_FLAG,
            min_files=min_files,
            baseline_path=baseline_path,
            refresh=refresh,
            request=request,
            guidance="fix the bug instead; an xfail needs strict=True and a reason naming the external limit or a tracked issue",
        )

    return _find_check(
        tests_root,
        repo_root=repo_root,
        xfail_strict=xfail_strict,
        external=external,
        exclude_parts=exclude_parts,
        known_gap_modules=known_gap_modules,
        use_git=use_git,
    ).then(report)


@checked_per_file(_assert_check)
def assert_no_xfail_to_defer(
    tests_root: Union[str, Path, Iterable[Union[str, Path]]],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    xfail_strict: Optional[bool] = None,
    external: Iterable[str] = (),
    exclude_parts: Iterable[str] = (),
    known_gap_modules: Iterable[str] = KNOWN_GAP_MODULES,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a finding not accepted by *baseline_path* (the free-text rule is meant to be ratcheted). Missing
    baseline fails; refresh with ``REFRESH_FLAG`` or ``PY_CI_SHARED_REFRESH=xfail``."""
    run_check(
        _assert_check(
            tests_root,
            baseline_path=baseline_path,
            repo_root=repo_root,
            xfail_strict=xfail_strict,
            external=external,
            exclude_parts=exclude_parts,
            known_gap_modules=known_gap_modules,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            refresh=refresh,
            request=request,
            use_git=use_git,
        )
    )
