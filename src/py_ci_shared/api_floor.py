"""Standard-library API newer than the ``requires-python`` floor, outside a version guard (vermin, guard-aware).

pyutilz declares ``requires-python = ">=3.8"`` and its 3.8/3.9 CI legs went red after merges six times in 30 days:
14dcfc5 (``Path.write_text(newline=)``, 3.10), d660504 (``hashlib.md5(usedforsecurity=)`` and ``ast.unparse``, 3.9),
24486a0, 3e8f2bc, ee24e49, 00aef09. Each cost a CI round on the matrix, after the push. Nothing checked API level
statically.

The gate asks `vermin <https://github.com/netromdk/vermin>`_ about each parsed file, in this process, with the options ``--target=<floor>-
--no-config-file --violations --no-parse-comments --backport typing_extensions`` (no ``--eval-annotations``: with it every ``list[...]`` under
``from __future__ import annotations`` is reported, 465 hits on pyutilz), then drops each hit that sits behind a version guard:

* inside an ``if``/``elif``/conditional expression/``while`` whose test reads ``sys.version_info`` or calls
  ``hasattr``/``getattr`` (either branch: ``if sys.version_info < (3, 9): fallback else: new_api`` is guarded too),
  or ``TYPE_CHECKING``;
* behind an exit for an old Python in the same block (``if sys.version_info < (3, 10): return``, ``raise``, ``pytest.skip(...)``), or in the body under
  ``@pytest.mark.skipif(sys.version_info < (3, 10), ...)``; with ``not hasattr(sys, "x")`` as the test, only ``sys.x`` itself;
* the right-hand side of an ``and`` whose earlier operand is such a test (``hasattr(ast, "unparse") and ast.unparse(x)``);
* inside a ``try`` body whose handlers catch ``ImportError``, ``ModuleNotFoundError``, ``AttributeError``,
  ``TypeError`` or ``Exception``.

vermin is an optional dependency (``pip install py-ci-shared[api]``). When it is not importable the gate does NOT pass:
it reports one ``api-floor-unavailable`` finding saying so, and a file that vermin fails on is a ``CorpusError`` that names it. A ``vermin.ini`` or
``setup.cfg`` of the repository is not read: it is made for another use of vermin. vermin recognises a method only on a literal or an inline
``Path(...)``; for the few methods whose name says enough (``path.write_text(newline=)``, ``name.removeprefix(...)``, see
``_METHODS``) the gate looks at every receiver itself. vermin does not know every API either (it misses ``ast.Match``), so
the gate shortens the CI round trip for what it knows; the version matrix stays the backstop.

Usage in a consumer's meta test::

    from py_ci_shared.api_floor import assert_api_floor

    def test_stdlib_api_fits_requires_python():
        assert_api_floor(REPO_ROOT / "src", pyproject=REPO_ROOT / "pyproject.toml")
"""

from __future__ import annotations

import ast
import functools
import hashlib
import importlib.metadata
import logging
import re
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Baseline, CorpusError, Finding, ImportAliases, ParsedFile, ScanResult, nodes_of, read_source
from ._core.ast_try import TRY_NODES
from ._core.cache_files import cache_home, drop_old_entries, read_cache_json, user_cache_dir, write_cache_json
from ._core import walk as shared_walk
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.shared_helpers import leaves, head_name
from ._core.source import no_compiler_warnings, read_bytes_cached, resolve_cached
from ._core.visit_cache import own_memo
from ._core.documents import toml_of

logger = logging.getLogger(__name__)

__all__ = ["RULE", "RULE_UNAVAILABLE", "assert_api_floor", "find_api_floor", "guarded_lines", "parse_vermin_output", "target_from_pyproject"]

RULE = "api-floor"
RULE_UNAVAILABLE = "api-floor-unavailable"

PathLike = Union[str, Path]
_GUARD_EXCEPTIONS = frozenset({"ImportError", "ModuleNotFoundError", "AttributeError", "TypeError", "Exception", "BaseException"})
_GUARD_CALLS = frozenset({"hasattr", "getattr"})
#: method -> (the argument that is new and its position, or None for the method itself; the Python that has it; vermin's name for it), for a receiver
#: vermin cannot type (a variable, a parameter, an attribute).
_METHODS: "dict[str, tuple[Optional[tuple[str, int]], str, str]]" = {
    "write_text": (("newline", 3), "3.10", "'pathlib.Path.write_text(newline)'"),
    "read_text": (("newline", 2), "3.13", "'pathlib.Path.read_text(newline)'"),
    "removeprefix": (None, "3.9", "'str.removeprefix' member"),
    "removesuffix": (None, "3.9", "'str.removesuffix' member"),
    "is_relative_to": (None, "3.9", "'pathlib.PurePath.is_relative_to' member"),
    "with_stem": (None, "3.9", "'pathlib.PurePath.with_stem' member"),
    "hardlink_to": (None, "3.10", "'pathlib.Path.hardlink_to' member"),
}
# Features vermin names by method alone, which an older type has under the same name: ``x.is_integer()`` is read as
# ``int.is_integer`` (3.12) though ``float.is_integer`` is in every Python 3 (glossum ``parse_answer.py:107``).
_AMBIGUOUS_FEATURES = frozenset({"'int.is_integer' member"})
#: a line of vermin's ``--format parsable``; neither the path (``C:\\a.py``) nor the feature (``class C[T]: ...``) is free of colons
_TAIL = re.compile(r"(\d+):\d*:[^:]*:([^:]*):(.*)")
_LINE = re.compile(rf"(.+?):{_TAIL.pattern}")
_ENTRY_FORMAT = "2"  # of the cache: the entries before it were written also for files that vermin had not answered for
_DEEP_LIMIT = 20_000  # calls; a sum of 400 terms is a tree 400 levels deep, and vermin needs about three calls for a level
_DEEP_STACK = 64 * 2**20


def target_from_pyproject(pyproject: PathLike) -> str:
    """``3.8`` from ``requires-python = ">=3.8"``; ``CorpusError`` when there is no lower bound to check against."""
    data = toml_of(read_source(Path(pyproject)))
    spec = str((data.get("project", {}) or {}).get("requires-python", "") or "")
    m = re.search(r">=\s*(\d+)\.(\d+)", spec) or re.search(r"~=\s*(\d+)\.(\d+)", spec)
    if not m:
        raise CorpusError(f"{pyproject}: requires-python {spec!r} has no >= lower bound; pass target= explicitly")
    return f"{m.group(1)}.{m.group(2)}"


def _is_version_test(test: ast.AST, aliases: ImportAliases) -> bool:
    for node in shared_walk(test):
        if isinstance(node, (ast.Name, ast.Attribute)) and aliases.is_called(node, {"version_info", "TYPE_CHECKING"}):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _GUARD_CALLS:
            return True
    return False


def _span(node: ast.AST) -> range:
    start = getattr(node, "lineno", 0)
    return range(start, (getattr(node, "end_lineno", None) or start) + 1)


def _handler_names(handler: ast.ExceptHandler) -> set[str]:
    if handler.type is None:
        return {"BaseException"}
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return {t.attr if isinstance(t, ast.Attribute) else t.id if isinstance(t, ast.Name) else "" for t in types}


def _known_when_false(test: ast.AST, aliases: ImportAliases) -> "set[str]":
    """What the code behind an exit on *test* can rely on: everything (``"*"``) once ``sys.version_info < (3, 10)`` was false, the attribute itself once
    ``not hasattr(sys, "name")`` was. Nothing for the opposite tests: behind ``if sys.version_info >= (3, 10): return new()`` stands the code for the
    OLD Python."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
        return set().union(*(_known_when_false(value, aliases) for value in test.values))
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not) and isinstance(test.operand, ast.Call) and aliases.is_called(test.operand, "hasattr"):
        return {arg.value for arg in test.operand.args[1:2] if isinstance(arg, ast.Constant) and isinstance(arg.value, str)}
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        older = test.left if isinstance(test.ops[0], (ast.Lt, ast.LtE)) else test.comparators[0] if isinstance(test.ops[0], (ast.Gt, ast.GtE)) else None
        if older is not None and any(isinstance(n, (ast.Name, ast.Attribute)) and aliases.is_called(n, "version_info") for n in shared_walk(older)):
            newer = test.comparators[0] if older is test.left else test.left
            return {"*" + _exit_bound(older, newer, isinstance(test.ops[0], (ast.LtE, ast.GtE)))}
    return set()


def _exit_bound(version: ast.AST, other: ast.AST, or_equal: bool) -> str:
    """The oldest Python that gets behind ``if version_info < other: exit``, as ``"3.8"``; ``""`` when the source does not tell."""
    try:
        bound = ast.literal_eval(other)
    except (ValueError, TypeError, SyntaxError):  # best-effort: a name or a call on the other side tells no version
        return ""
    if isinstance(bound, int) and (isinstance(version, ast.Subscript) or getattr(version, "attr", "") == "major"):
        return str(bound + or_equal)
    return ".".join(map(str, bound)) if isinstance(bound, tuple) and all(isinstance(part, int) for part in bound) else ""


def _behind_exits(tree: ast.Module, aliases: ImportAliases) -> "Iterator[tuple[ast.AST, list[ast.stmt]]]":
    """``(test, statements that run only when it is false)``: what follows ``if <test>: return`` in its block, and the body under
    ``@pytest.mark.skipif(<test>, ...)``."""
    for holder in shared_walk(tree):
        for decorator in getattr(holder, "decorator_list", ()):
            if isinstance(decorator, ast.Call) and decorator.args and aliases.is_called(decorator, {"skipif", "skipIf"}):
                yield decorator.args[0], getattr(holder, "body")
        for field in ("body", "orelse", "finalbody"):
            value = getattr(holder, field, None)
            block = value if isinstance(value, list) else []
            for i, stmt in enumerate(block):
                if isinstance(stmt, ast.If) and leaves(stmt.body, aliases):
                    yield stmt.test, block[i + 1 :]


def _version(text: str) -> "tuple[int, ...]":
    return tuple(int(part) for part in text.split(",")[-1].strip().split("."))


def _after_exit_spans(tree: ast.Module, aliases: ImportAliases, minimum: Optional[str] = None) -> Iterator[range]:
    """The spans that an exit guards, for a feature of Python *minimum*: an exit for Pythons older than 3.8 says nothing about one of 3.9."""
    for test, statements in _behind_exits(tree, aliases):
        known = _known_when_false(test, aliases)
        bounds = [text[1:] for text in known if text.startswith("*")]
        if bounds:
            if minimum is None or any(not bound or _version(minimum) <= _version(bound) for bound in bounds):
                yield from map(_span, statements)
        elif known:
            yield from (_span(node) for stmt in statements for node in nodes_of(stmt, ast.Attribute) if getattr(node, "attr") in known)


def _guarded_spans(tree: ast.Module, minimum: Optional[str] = None) -> Iterator[range]:
    aliases = ImportAliases.from_tree(tree)
    for branch in nodes_of(tree, ast.If, ast.IfExp, ast.While):
        if _is_version_test(branch.test, aliases):
            yield _span(branch)
    yield from _after_exit_spans(tree, aliases, minimum)
    for node in nodes_of(tree, ast.BoolOp):
        if isinstance(node.op, ast.And):
            for i, value in enumerate(node.values[:-1]):
                if _is_version_test(value, aliases):
                    for later in node.values[i + 1 :]:
                        yield _span(later)
    yield from _try_spans(tree)


def _try_spans(tree: ast.Module) -> Iterator[range]:
    for node in nodes_of(tree, *TRY_NODES):
        if any(_handler_names(h) & _GUARD_EXCEPTIONS for h in getattr(node, "handlers")):
            for stmt in getattr(node, "body"):
                yield _span(stmt)


def guarded_lines(tree: ast.Module, minimum: Optional[str] = None) -> set[int]:
    """Every line of *tree* that sits behind a version guard (see the module doc)."""
    return {line for span in _guarded_spans(tree, minimum) for line in span}


def parse_vermin_output(text: str) -> list[tuple[str, int, str, str]]:
    """``(path, line, minimum, feature)`` from vermin's ``--format parsable`` lines; summary lines are skipped."""
    out = []
    for raw in text.splitlines():
        match = _LINE.fullmatch(raw)
        if match is None:
            continue
        path, line, minimum, feature = match.groups()
        if not minimum or minimum.startswith("!"):
            continue  # a remark, or "!3": vermin read a Python 2 builtin (``tensor.long()`` as ``long``); there is no 3.x floor to break
        if feature.strip() in _AMBIGUOUS_FEATURES:
            continue
        out.append((path, int(line), minimum, feature.strip()))
    return out


def _vermin_available() -> bool:
    try:
        import vermin  # noqa: F401
    except ImportError as exc:
        logger.debug("vermin is not installed, floor check skipped: %s", type(exc).__name__)
        return False
    return True


def _vermin_args(target: str) -> list[str]:
    return ["-t=" + target + "-", "--no-config-file", "--violations", "--no-parse-comments", "--backport", "typing_extensions", "--format", "parsable"]


@functools.lru_cache(maxsize=4)
def _vermin_config(target: str) -> Any:
    """vermin's settings for this gate; ``CorpusError`` when it does not take them (a *target* that is no version)."""
    from vermin import Arguments, Config

    config, options = Config(), _vermin_args(target)
    answer = Arguments([*options, "."]).parse(config)
    if answer.get("code") or "usage" in answer:
        raise CorpusError(f"vermin {_vermin_version()} does not take the options {' '.join(options)}")
    return config


def _vermin_version() -> str:
    try:
        return importlib.metadata.version("vermin")
    except importlib.metadata.PackageNotFoundError:  # best-effort: the version only keys the cache; unknown costs a re-analysis
        return "unknown"


def _result_key(data: bytes, target: str, version: str) -> str:
    """What vermin's answer for one file depends on: its bytes, the floor, vermin's version and the options this module passes."""
    digest = hashlib.sha256()
    for part in (_ENTRY_FORMAT, target, version, " ".join(_vermin_args(target))):
        digest.update(part.encode("utf-8"))
        digest.update(b"\0")
    digest.update(data)
    return digest.hexdigest()


def _result_dir() -> Path:
    """Per-user cache of vermin results, under the home directory (not the shared temp directory: another user must not plant entries).

    Created once per home directory and process: a ``mkdir`` per file made 3,600 system calls for nothing."""
    return _result_dir_of(cache_home())


@functools.lru_cache(maxsize=4)
def _result_dir_of(home: Path) -> Path:
    directory = user_cache_dir("py_ci_shared", "vermin", within=home)
    drop_old_entries(directory)
    return directory


def _load_result(key: str) -> Optional[list[str]]:
    try:
        lines = read_cache_json(_result_dir() / f"{key}.json")
    except (OSError, ValueError):  # swallow-ok: an unreadable entry is a miss; the file is analysed again  # best-effort: a miss only costs a re-analysis
        return None
    return lines if isinstance(lines, list) and all(isinstance(line, str) for line in lines) else None


def _store_result(key: str, lines: list[str]) -> None:
    """Keep *lines*, which name no path: the key is the file's bytes, so another file with the same bytes must get its own path."""
    try:
        write_cache_json(_result_dir() / f"{key}.json", lines)
    except OSError as exc:
        logger.warning("vermin result cache not written (%s); the next run analyses these files again", exc)


def _vermin_lines(path: str, source: bytes, config: Any) -> list[str]:
    """vermin's lines for one file, each without the path in front. Whatever goes wrong in vermin, and a line it is not known to print, is an exception: no
    answer must not be taken for a clean file."""
    from vermin import visit

    with no_compiler_warnings():  # vermin takes a warning that is an error for a file it cannot parse
        answer = visit(source, config, path)
    if not hasattr(answer, "output_text"):
        raise ValueError("vermin cannot parse it")
    head, lines = f"{path}:", [line for line in answer.output_text().split("\n") if line]
    for line in lines:
        if not line.startswith(head) or not _TAIL.fullmatch(line[len(head) :]):
            raise ValueError(f"vermin printed {line[:200]!r}")
    return [line[len(head) :] for line in lines]


def _with_a_deep_stack(work: "Callable[[], list[str]]") -> list[str]:
    """What *work* returns, run in a thread that has room for ``_DEEP_LIMIT`` calls inside each other."""
    limit, size = sys.getrecursionlimit(), threading.stack_size(_DEEP_STACK)
    try:
        sys.setrecursionlimit(max(limit, _DEEP_LIMIT))
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(work).result()
    finally:
        sys.setrecursionlimit(limit)
        threading.stack_size(size)


def _lines_of(path: str, target: str, version: str) -> list[str]:
    """vermin's lines for the file at *path*, from the cache when its bytes were seen before with this floor and this vermin."""
    source = read_bytes_cached(path)
    key = _result_key(source, target, version)
    lines = _load_result(key)
    if lines is None:
        config = _vermin_config(target)
        try:
            lines = _vermin_lines(path, source, config)
        except RecursionError:
            lines = _with_a_deep_stack(lambda: _vermin_lines(path, source, config))
        _store_result(key, lines)
    return lines


def _answer(path: str, target: str, version: str) -> tuple[list[str], str]:
    """``(vermin's lines for the file, "")``, or no line and the reason why vermin has no answer."""
    try:
        with own_memo():
            return _lines_of(path, target, version), ""
    except CorpusError:
        raise
    except Exception as exc:  # best-effort: the reason goes to the caller, which stops the run or names the file
        logger.debug("vermin failed on %s", path, exc_info=True)
        return [], f"{type(exc).__name__}: {str(exc)[:300]}"


def _no_answer(version: str, failed: "list[str]", asked: int, *, allow_unparsed: bool) -> None:
    """``CorpusError`` naming the files that vermin has no answer for; with *allow_unparsed* they are left out with a warning."""
    if failed:
        message = f"vermin {version} has no answer for {len(failed)} of {asked} file(s), so their API level is not known:\n  " + "\n  ".join(failed[:20])
        if not allow_unparsed:
            raise CorpusError(message)
        logger.warning("%s", message)


def _run_vermin(path: str, target: str, version: str, failed: "list[str]") -> list[tuple[str, int, str, str]]:
    """Hits for one file; when vermin has no answer for it, none, and the reason goes to *failed* (see :func:`_no_answer`)."""
    tails, problem = _answer(path, target, version)
    if problem:
        failed.append(f"{path}: {problem}")
    return parse_vermin_output("\n".join(f"{path}:{tail}" for tail in tails))


def _passes(call: ast.Call, argument: "Optional[tuple[str, int]]") -> bool:
    """*call* passes the new argument, by keyword or by position (always true for a method that is new itself)."""
    return argument is None or len(call.args) > argument[1] or any(kw.arg == argument[0] for kw in call.keywords)


#: Methods that take one argument: a call with more is not theirs.
_ONE_ARGUMENT = frozenset({"removeprefix", "removesuffix", "with_stem", "hardlink_to"})


def _is_another_function(call: ast.Call, func: ast.Attribute, aliases: ImportAliases, own: "dict[str, set[str]]", defined: "set[str]") -> bool:
    """Whether the call is one of a function or method of the same name: of a module (``compat.removeprefix(name, "x")``) or of a class of this file."""
    receiver = func.value
    if func.attr in _ONE_ARGUMENT and len(call.args) > 1:
        return True
    if isinstance(receiver, ast.Name) and receiver.id in ("self", "cls"):
        return func.attr in defined
    if isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Name):
        return func.attr in own.get(receiver.func.id, ())
    head = head_name(receiver)
    # A module is spelled in lower case; `ROOT` or `Path` imported from one is a value or a class.
    return head is not None and aliases.is_imported(head) and (aliases.qualified_name(receiver) or "").rpartition(".")[2].islower()


def _method_hits(parsed: ParsedFile, target: str) -> Iterator[tuple[str, int, str, str]]:
    """The calls of ``_METHODS`` newer than *target*, whatever they are called on (pandas' ``series.str.removeprefix`` is not the one of ``str``)."""
    floor = tuple(map(int, target.split(".")))
    aliases = ImportAliases.from_tree(parsed.tree)
    own = {c.name: {n.name for n in c.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))} for c in nodes_of(parsed.tree, ast.ClassDef)}
    defined = set().union(*own.values()) if own else set()
    for call in nodes_of(parsed.tree, ast.Call):
        func = call.func
        if not isinstance(func, ast.Attribute) or func.attr not in _METHODS or getattr(func.value, "attr", "") == "str":
            continue
        if _is_another_function(call, func, aliases, own, defined):
            continue
        argument, minimum, feature = _METHODS[func.attr]
        if tuple(map(int, minimum.split("."))) > floor and _passes(call, argument):
            yield str(resolve_cached(parsed.path)), call.lineno, minimum, feature


def _findings(parsed: ParsedFile, hits: Iterable[tuple[str, int, str, str]], target: str) -> list[Finding]:
    """The *hits* of one file that no version guard covers."""
    guards: "dict[str, set[int]]" = {}
    out = []
    for _, line, minimum, feature in hits:
        if minimum not in guards:
            guards[minimum] = guarded_lines(parsed.tree, minimum)
        if line in guards[minimum]:
            continue
        message = f"{feature} requires Python {minimum}, above the floor {target}; guard it (sys.version_info / hasattr / try-except) or raise the floor"
        out.append(Finding(parsed.rel, line, RULE, message))
    return out


def _found_check(
    root: PathLike,
    *,
    pyproject: Optional[PathLike] = None,
    target: Optional[str] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    """:func:`find_api_floor` as a per-file check."""
    floor = target or target_from_pyproject(Path(pyproject) if pyproject is not None else Path(root) / "pyproject.toml")
    version = _vermin_version() if _vermin_available() else ""
    found: list[Finding] = []
    failed: list[str] = []

    def visit(parsed: ParsedFile) -> None:
        if not version:
            return
        path = str(resolve_cached(parsed.path))
        hits = _run_vermin(path, floor, version, failed)
        seen = {(line, _member(feature)) for _, line, _, feature in hits}
        hits += [hit for hit in _method_hits(parsed, floor) if (hit[1], _member(hit[3])) not in seen]
        found.extend(_findings(parsed, hits, floor))

    def finish(scan: ScanResult) -> list[Finding]:
        scan.assert_ok(allow_unparsed=allow_unparsed)
        if not version:
            message = "vermin is not installed, so no API level was checked: pip install 'py-ci-shared[api]' (or vermin) in this environment"
            return [Finding("<environment>", 1, RULE_UNAVAILABLE, message)]
        _no_answer(version, failed, scan.parsed_count, allow_unparsed=allow_unparsed)
        return sorted(found, key=lambda f: (f.path, f.line, f.message))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


@checked_per_file(_found_check)
def find_api_floor(
    root: PathLike,
    *,
    pyproject: Optional[PathLike] = None,
    target: Optional[str] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Unguarded API uses newer than the floor (*target*, else ``requires-python`` of *pyproject*, else of
    ``<root>/pyproject.toml``). Without vermin: one ``api-floor-unavailable`` finding, never an empty list. *allow_unparsed* leaves out the files that cannot
    be parsed, and those that vermin fails on."""
    found: list[Finding] = run_check(
        _found_check(root, pyproject=pyproject, target=target, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    )
    return found


def _member(feature: str) -> str:
    """The method name of a feature such as ``'bytes.removeprefix' member``, or the whole text: vermin and the gate name the receiver differently."""
    quoted = feature.split("'")
    return quoted[1].rpartition(".")[2] if len(quoted) > 2 else feature


def _gate_check(
    root: PathLike,
    *,
    pyproject: Optional[PathLike] = None,
    target: Optional[str] = None,
    baseline_path: Optional[PathLike] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    """:func:`assert_api_floor` as a per-file check."""

    def report(found: "list[Finding]") -> None:
        unavailable = [f for f in found if f.rule == RULE_UNAVAILABLE]
        if unavailable:
            raise AssertionError(unavailable[0].render())
        guidance = "guard the call on sys.version_info / hasattr, use the older spelling, or raise requires-python"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="api_floor", refresh_command="PY_CI_SHARED_REFRESH=api_floor")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} API use(s) newer than requires-python; {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _found_check(root, pyproject=pyproject, target=target, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git).then(report)


@checked_per_file(_gate_check)
def assert_api_floor(
    root: PathLike,
    *,
    pyproject: Optional[PathLike] = None,
    target: Optional[str] = None,
    baseline_path: Optional[PathLike] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any unguarded too-new API, or with *baseline_path* on one the (shrink-only) baseline does not accept. A
    missing vermin always fails."""
    run_check(_gate_check(
        root,
        pyproject=pyproject,
        target=target,
        baseline_path=baseline_path,
        refresh=refresh,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
    ))
