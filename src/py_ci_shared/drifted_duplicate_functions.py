"""Copies of one function that have drifted apart.

A helper copy-pasted into several modules keeps working, so nothing forces the copies to stay in step. A
fix then reaches whichever copies the author happened to open. Eight modules of one package each carried
their own ``_fit_baseline_predict``; four had been corrected to return out-of-fold predictions and four had
not, because the correction was propagated by hand. The un-corrected copies fitted and predicted on the
same rows, so the residual they implied understated the true one -- and every band, quantile and
top-K-hardest selection derived from it was drawn on a distorted signal. Measured: mean |residual| 0.2092
in-sample against 0.2968 out-of-fold, with 244 of 400 rows landing in a different quintile band.

Two restrictions keep this from drowning in ordinary polymorphism, both calibrated on a ~3500-module
repository where the unrestricted rule reported 250 groups and this one reports 14:

* **Module-level functions only.** Methods sharing a name and signature are an interface, not a copy:
  ``predict``, ``forward`` and ``__repr__`` alone accounted for most of the noise.
* **High similarity, but not identity.** Identical copies are duplication, which other tools already report,
  and unrelated functions that merely share a name are not copies at all. What is dangerous is the pair that
  is almost the same -- one was fixed, the other was not.

Similarity is computed on the AST dump with the docstring dropped, so reformatting and re-wording do not
register while a changed statement does.
"""

from __future__ import annotations
from ._core.ast_try import TRY_NODES
from ._core.outcome import entries_word

import ast
import difflib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, NamedTuple, Optional, Union

from ._core import ParsedFile, ScanResult
from ._core.packed import FactLog
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import files_under_roots_excluding
from ._core.source import quiet_parse

__all__ = [
    "DriftGroup",
    "assert_no_drifted_duplicate_functions",
    "find_drifted_duplicate_functions",
]

# Below this the two bodies are different implementations rather than copies that moved apart.
_DEFAULT_SIMILARITY = 0.90


class DriftGroup:
    """One function name whose module-level copies are near-identical but not identical."""

    def __init__(self, name: str, sites: list[tuple[Path, int]], similarity: float, variants: int) -> None:
        """Record the group."""
        self.name = name
        self.sites = sites
        self.similarity = similarity
        self.variants = variants

    def __str__(self) -> str:
        """Render the name, the spread, and every site."""
        newline = chr(10)
        where = newline.join(f"        {p.as_posix()}:{line}" for p, line in self.sites)
        head = f"{self.name}: {len(self.sites)} copies in {self.variants} variants, similarity {self.similarity:.3f}"
        return head + newline + where


_FunctionNode = Union[ast.FunctionDef, ast.AsyncFunctionDef]


# Fields whose presence or spelling varies between interpreter versions without changing the code: the source
# form of a string literal, and the type-comment slot that the parser fills only on some grammars.
_VOLATILE_FIELDS = frozenset({"kind", "type_comment"})
_RENDERED_FIELDS: "dict[type, tuple[str, ...]]" = {}  # node type -> its fields without the volatile ones


def _canonical(value: object) -> str:
    """A version-stable rendering of an AST node or field value.

    ``ast.dump`` is not stable across interpreters: Python 3.11 prints ``args=[]``, ``keywords=[]`` and
    ``type_ignores=[]`` where 3.14 omits them, which halved the similarity of identical bodies. This renders
    only what the code says: empty lists, unset optional fields and the implicit ``Load`` context are skipped.
    """
    kind = type(value)
    fields = _RENDERED_FIELDS.get(kind)
    if fields is None:
        if isinstance(value, list):
            return "[" + ",".join([_canonical(item) for item in value]) + "]"
        if not isinstance(value, ast.AST):
            return repr(value)
        fields = _RENDERED_FIELDS[kind] = tuple(field for field in value._fields if field not in _VOLATILE_FIELDS)
    parts = []
    for field in fields:
        child = getattr(value, field, None)
        if child is None or child == [] or (field == "ctx" and isinstance(child, ast.Load)):
            continue
        parts.append(f"{field}={child!r}" if type(child) is str else f"{field}={_canonical(child)}")
    return f"{kind.__name__}({','.join(parts)})"


def _body_dump(fn: _FunctionNode) -> str:
    """The function's defaults and body as a canonical rendering, with a leading docstring dropped.

    Defaults are part of what is compared, not of the grouping key: ``g(x, n=5)`` and ``g(x, n=10)`` are copies of
    one function whose default drifted.
    """
    body = list(fn.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    defaults = [*fn.args.defaults, *[d for d in fn.args.kw_defaults if d is not None]]
    kind = "async " if isinstance(fn, ast.AsyncFunctionDef) else ""
    return kind + _canonical(defaults) + _canonical(body)


def _signature_key(fn: _FunctionNode) -> str:
    """Parameter names and kinds only (no defaults, no annotations)."""
    a = fn.args
    parts = [f"/{p.arg}" for p in a.posonlyargs] + [p.arg for p in a.args]
    parts += [f"*{a.vararg.arg}"] if a.vararg else (["*"] if a.kwonlyargs else [])
    parts += [f"{p.arg}=" for p in a.kwonlyargs]
    parts += [f"**{a.kwarg.arg}"] if a.kwarg else []
    return ",".join(parts)


def _is_overload_stub(fn: _FunctionNode) -> bool:
    """A ``@overload`` signature: the stubs of one function differ by annotation by design, and are not copies of each other."""
    for deco in fn.decorator_list:
        target = deco.func if isinstance(deco, ast.Call) else deco
        if (target.id if isinstance(target, ast.Name) else target.attr if isinstance(target, ast.Attribute) else "") == "overload":
            return True
    return False


def _module_level_functions(tree: ast.Module) -> Iterable[_FunctionNode]:
    """Functions defined at module scope, including those inside a module-level ``if``/``try``/``with`` (the
    ``try: from fast import f`` / ``except ImportError: def f(...)`` fallback), but not methods or nested defs."""
    stack: list[ast.stmt] = list(tree.body)
    while stack:
        node = stack.pop(0)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not _is_overload_stub(node):
                yield node
        elif isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
            stack.extend(node.body)
            stack.extend(getattr(node, "orelse", []))
        elif isinstance(node, TRY_NODES):
            stack.extend(getattr(node, "body", []))
            for handler in getattr(node, "handlers", []):
                stack.extend(handler.body)
            stack.extend(getattr(node, "orelse", []))
            stack.extend(getattr(node, "finalbody", []))


def _best_pair_ratio(dumps: Sequence[str], similarity: float) -> float:
    """The largest ``SequenceMatcher.ratio()`` over the pairs of *dumps* when it reaches *similarity*; below it otherwise.

    A group is reported only when its best pair reaches *similarity*, so the exact ratio is needed only for pairs that can
    still reach it. The two cheap upper bounds of ``SequenceMatcher`` (total length, then shared characters) are computed here
    from one character count per body, because the matcher indexes its whole second sequence before it answers either of them.
    Pairs are then compared best bound first, so the value returned when it reaches *similarity* is exactly the brute-force maximum.
    """
    if len(set(dumps)) < len(dumps):
        return 1.0  # two identical bodies: no pair can be closer
    counts = [Counter(dump) for dump in dumps]
    candidates: list[tuple[float, int, int]] = []
    for j, second in enumerate(dumps):
        for i in range(j):
            length = len(dumps[i]) + len(second)
            if 2.0 * min(len(dumps[i]), len(second)) / length < similarity:
                continue
            smaller, larger = sorted((counts[i], counts[j]), key=len)
            bound = 2.0 * sum(min(n, larger[char]) for char, n in smaller.items()) / length
            if bound >= similarity:
                candidates.append((bound, j, i))
    candidates.sort(reverse=True)
    best = -1.0
    matcher = difflib.SequenceMatcher(None)
    for bound, j, i in candidates:
        if bound < best:
            break
        matcher.set_seqs(dumps[i], dumps[j])  # a no-op for the second body when it is the one already indexed
        best = max(best, matcher.ratio())
    return best


def _under_roots(path: Path, roots: Sequence[Path]) -> Path:
    """*path* relative to the scanned root that holds it, prefixed with the root's folder name when several roots are scanned.

    A report with the absolute path names the machine's temp or checkout directory in every line and differs from run to run.
    """
    for root in roots:
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        return Path(root.name) / relative if len(roots) > 1 else relative
    return Path(path.name)


class _Function(NamedTuple):
    """One module-level function that shares its name and signature with another one."""

    name: str
    signature: str
    path: Path
    line: int
    body: str  # as :func:`_body_dump` renders it


class _FileFunctions(NamedTuple):
    """The module-level functions of one file as text: a tree of each would be ten times larger, and only the bodies of namesakes that differ are looked at."""

    path: Path
    functions: "tuple[tuple[tuple[str, str], int, str], ...]"  # (name, signature), line, source text


def _functions_of(parsed: ParsedFile) -> "Optional[_FileFunctions]":
    lines = parsed.lines
    functions = tuple(
        ((node.name, _signature_key(node)), node.lineno, "\n".join(lines[node.lineno - 1 : node.end_lineno])) for node in _module_level_functions(parsed.tree)
    )
    return _FileFunctions(parsed.path, functions) if functions else None


def _rendered(text: str) -> str:
    """:func:`_body_dump` of the function that *text* holds; one that stood below an ``if`` or a ``try`` is still indented."""
    top = quiet_parse(f"if True:\n{text}" if text[:1].isspace() else text, "<function>").body[0]
    function = top.body[0] if isinstance(top, ast.If) else top
    if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
        raise TypeError(f"expected a function, got {type(function).__name__}")
    return _body_dump(function)


def _groups_from(functions: "list[_Function]", similarity: float, roots: Sequence[Path] = ()) -> list[DriftGroup]:
    groups: dict[tuple[str, str], list[_Function]] = defaultdict(list)
    for function in functions:
        groups[(function.name, function.signature)].append(function)

    found: list[DriftGroup] = []
    for (name, _signature), members in groups.items():
        if len(members) < 2:
            continue
        dumps = [member.body for member in members]
        if len(set(dumps)) == 1:
            continue
        best = _best_pair_ratio(dumps, similarity)
        if best >= similarity:
            found.append(
                DriftGroup(name, [(_under_roots(m.path, roots), m.line) for m in members], best, len(set(dumps)))
            )  # the display path only for a reported group
    return sorted(found, key=lambda g: (-g.similarity, g.name))


def _namesakes_check(files: "list[Path]", report: "Callable[[list[_Function], ScanResult], Any]", min_files: int = 1) -> FileCheck:
    """The check whose *report* gets the functions that share name and signature with another one, in the order the files are listed in."""
    heads: "FactLog[tuple[str, str]]" = FactLog()
    functions: "FactLog[_FileFunctions]" = FactLog()

    def visit(parsed: ParsedFile) -> None:
        found = _functions_of(parsed)
        if found is not None:
            heads.extend(head for head, _, _ in found.functions)
            functions.append(found)

    def finish(scan: ScanResult) -> Any:
        copies = Counter(heads)  # first the names alone: most functions have no namesake, and their bodies need not be held together
        position = {path: number for number, path in enumerate(files)}
        namesakes = [(one.path, *function) for one in functions for function in one.functions if copies[function[0]] > 1]
        texts: "dict[tuple[str, str], set[str]]" = defaultdict(set)
        for _, head, _, text in namesakes:
            texts[head].add(text)
        bodies = {text: _rendered(text) for of_head in texts.values() if len(of_head) > 1 for text in of_head}  # copies with the same text have not drifted
        found = [_Function(*head, path, line, bodies[text]) for path, head, line, text in namesakes if text in bodies]
        return report(sorted(found, key=lambda function: position[function.path]), scan)

    return FileCheck(files, visit, finish, min_files=min_files)


def _find_check(roots: Sequence[Path], exclude: Iterable[str] = (), similarity: float = _DEFAULT_SIMILARITY) -> FileCheck:
    return _namesakes_check(files_under_roots_excluding(roots, exclude), lambda functions, _scan: _groups_from(functions, similarity, roots))


@checked_per_file(_find_check)
def find_drifted_duplicate_functions(
    roots: Sequence[Path],
    exclude: Iterable[str] = (),
    similarity: float = _DEFAULT_SIMILARITY,
) -> list[DriftGroup]:
    """Return every module-level function name whose copies are near-identical but not identical.

    Copies are grouped by name AND parameter names/kinds: a same-named function taking different arguments is a
    different function, not a copy that drifted. A changed default is drift, not a different signature.
    Files that cannot be parsed are not reported here; :func:`assert_no_drifted_duplicate_functions` fails on them.
    """
    return run_check(_find_check(roots, exclude, similarity))


def _assert_check(
    roots: Sequence[Path],
    exclude: Iterable[str] = (),
    similarity: float = _DEFAULT_SIMILARITY,
    allow: Iterable[str] = (),
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    allowed = {entry.strip() for entry in allow if entry.strip()}

    def report(functions: "list[_Function]", scan: ScanResult) -> None:
        every = _groups_from(functions, similarity, roots)
        found = [g for g in every if g.name not in allowed]
        stale = sorted(allowed - {g.name for g in every})
        newline = chr(10)
        problems: list[str] = []
        try:
            scan.check_floor()
        except AssertionError as exc:
            problems.append(str(exc))
        if scan.unparsed and not allow_unparsed:
            problems.append(
                f"{len(scan.unparsed)} file(s) could not be parsed, so they were not compared:" + "".join(f"{newline}  {p.render()}" for p in scan.unparsed)
            )
        if found:
            listing = newline.join(str(g) for g in found)
            problems.append(
                newline.join(
                    [
                        f"{len(found)} function(s) exist as near-identical copies that have drifted apart.",
                        "  Nothing forces copies to stay in step, so a fix reaches whichever ones the author opened.",
                        "  Consolidate into one implementation the others import, or add the name to `allow` with a reason.",
                        listing,
                    ]
                )
            )
        if stale:
            problems.append(f"{len(stale)} `allow` {entries_word(len(stale))} no longer name a drifted group; remove them: {stale}")
        if problems:
            raise AssertionError(newline.join(problems))

    return _namesakes_check(files_under_roots_excluding(roots, exclude), report, min_files)


@checked_per_file(_assert_check)
def assert_no_drifted_duplicate_functions(
    roots: Sequence[Path],
    exclude: Iterable[str] = (),
    similarity: float = _DEFAULT_SIMILARITY,
    allow: Iterable[str] = (),
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Raise ``AssertionError`` listing every drifted group that is not explicitly allowed.

    ``allow`` holds function names a reader has judged to be legitimately separate. Prefer consolidating:
    a shared implementation the copies import is what stops the next fix reaching only some of them. An ``allow``
    entry that no longer names a drifted group fails too, as do unparsable files (unless *allow_unparsed*) and a scan with fewer than
    *min_files* parsed files.
    """
    run_check(_assert_check(roots, exclude, similarity, allow, min_files=min_files, allow_unparsed=allow_unparsed))
