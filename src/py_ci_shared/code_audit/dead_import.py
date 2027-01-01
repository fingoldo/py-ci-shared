"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations

import ast
import logging
import re
import unicodedata
from pathlib import Path
from collections.abc import Iterable

from .._core.node_index import nodes_of, tree_memo
from .._core.shared_helpers import exported_by, module_statements
from .._core.source import SourceReadError, parse_expression, read_source, spelled_out
from ._base import _rel, Finding, _DEFAULT_EXCLUDE_DIRS, each_py_file, _line_text, _read_src_lines, _safe_parse, walk_nodes

logger = logging.getLogger(__name__)

__all__ = ["scan_possibly_dead_import"]


def _alias_own_lineno(alias: ast.alias, node: "ast.Import | ast.ImportFrom", src_lines: list[str], claimed: set[int]) -> int:
    """The alias's own 1-based line number.

    ``ast.alias`` only gained ``lineno``/``col_offset`` in Python 3.10 (bpo-39235) -- on 3.8/3.9
    (this package's own supported floor, see pyproject.toml ``requires-python``), every alias in
    a multi-line ``from x import (a, b, c)`` block falls back to the SAME ``node.lineno`` with no
    fix possible via attribute access alone. Confirmed in CI on 3.8 (2026-08-04): that collision
    is exactly the bug the alias-own-line fix (see the caller's docstring) exists to prevent, so
    the fallback must not just silently reproduce it. Scan the statement's own source lines (node
    is Import/ImportFrom, which HAS had end_lineno since 3.8) for the first not-yet-claimed line
    whose text contains the alias's own name as a whole identifier -- ``claimed`` lets sibling
    aliases in the same block each get a distinct line even when one name is a substring of
    another (e.g. ``foo`` / ``foo_bar``), by ruling out lines already matched to an earlier alias.
    Comment-only lines are skipped: a why-comment justifying an otherwise-flagged import routinely
    repeats the name in prose (e.g. "consumed via `from x import foo`"), which would otherwise
    match before the scan reaches the real import line and misattribute the finding.
    """
    own_lineno = getattr(alias, "lineno", None)
    if own_lineno is not None:
        return int(own_lineno)
    name = alias.name.split(".")[0]
    pattern = re.compile(r"\b" + re.escape(name) + r"\b")
    end_lineno = node.end_lineno if node.end_lineno is not None else node.lineno
    for lineno in range(node.lineno, end_lineno + 1):
        if lineno in claimed:
            continue
        text = _line_text(src_lines, lineno)
        # A same-block explanatory comment (this project's own convention for documenting
        # otherwise-"dead" facade re-exports) routinely repeats the imported name in prose --
        # e.g. "consumed via `from x import clear_numeric_code_cache`" -- which would satisfy
        # the pattern on a comment line BEFORE the scan ever reaches the real import line,
        # misattributing the finding several lines off. Skip comment-only lines.
        if text.startswith("#"):
            continue
        if pattern.search(unicodedata.normalize("NFKC", text)):  # the tree holds the normal form of a name, the source may not
            claimed.add(lineno)
            return lineno
    return node.lineno


def _imported_bindings(tree: ast.Module, src_lines: list[str]) -> list[tuple[str, int, str]]:
    """``(bound_name, lineno, display_source)`` for every top-level (module-scope) ``import
    X``/``from X import Y [as Z]`` binding. Star imports and ``__all__``-listed names are excluded
    entirely (a star import can't be usage-checked by name; ``__all__`` membership already IS the
    usage). Wildcard aliasing (``as _``) is skipped -- a leading-underscore alias is a conventional
    "explicitly discard" marker, not a name meant to be referenced. ``from __future__ import ...``
    is skipped entirely -- a compiler directive, not a name ever meant to be referenced, so a
    "never referenced" check is a category error for it, not a real finding. A line already
    carrying a ``# noqa`` comment (any code) is skipped too -- the codebase has already reviewed
    and explicitly exempted that import; re-flagging it is pure noise, not a new signal. Checked
    on BOTH the statement's own line and each alias's own line, since a multi-line
    ``from x import (\n    a,  # noqa\n)`` block's per-name noqa lands on the alias line, not
    the statement line.
    """
    out: list[tuple[str, int, str]] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            out.extend(_plain_import_bindings(node, src_lines))
        elif isinstance(node, ast.ImportFrom):
            out.extend(_from_import_bindings(node, src_lines))
    return out


def _plain_import_bindings(node: ast.Import, src_lines: list[str]) -> list[tuple[str, int, str]]:
    """Bindings from one ``import X [as Y]`` statement, skipping private and noqa-exempt aliases."""
    out: list[tuple[str, int, str]] = []
    if "# noqa" in _line_text(src_lines, node.lineno):
        return out
    claimed: set[int] = set()
    for alias in node.names:
        bound = alias.asname or alias.name.split(".")[0]
        if bound.startswith("_") or alias.asname == alias.name:  # ``X as X`` is how PEP 484 writes a re-export
            continue
        # A multi-line import block's own alias may carry its own per-name rationale
        # comment on a different physical line than node.lineno -- check both.
        alias_lineno = _alias_own_lineno(alias, node, src_lines, claimed)
        if "# noqa" in _line_text(src_lines, alias_lineno):
            continue
        out.append((bound, alias_lineno, f"import {alias.name}" + (f" as {alias.asname}" if alias.asname else "")))
    return out


def _from_import_bindings(node: ast.ImportFrom, src_lines: list[str]) -> list[tuple[str, int, str]]:
    """Bindings from one ``from X import Y [as Z]`` statement, skipping star, future and noqa-exempt names."""
    out: list[tuple[str, int, str]] = []
    if node.module is None or node.module == "__future__":
        return out
    if "# noqa" in _line_text(src_lines, node.lineno):
        return out
    claimed: set[int] = set()
    for alias in node.names:
        if alias.name == "*":
            continue
        bound = alias.asname or alias.name
        if bound.startswith("_") or alias.asname == alias.name:
            continue
        # A multi-line parenthesized import block puts a per-name rationale comment on
        # the ALIAS's own line, not the statement line -- check both, since this is the
        # codebase's actual convention for per-name-reviewed re-exports.
        alias_lineno = _alias_own_lineno(alias, node, src_lines, claimed)
        if "# noqa" in _line_text(src_lines, alias_lineno):
            continue
        # Report the ALIAS's own line (not the enclosing statement's node.lineno):
        # a multi-line `from x import (a, b, c)` block has every alias share the SAME
        # node.lineno, so two independently-dead names in one such block previously
        # reported IDENTICAL (check, file, line) keys -- the baseline-diff harness keys
        # findings on exactly that tuple (see py_ci_shared.code_audit_meta._key), so the
        # second finding silently overwrote/masked the first in the results dict instead
        # of being a second, independently-reviewable finding. Confirmed in the wild
        # (2026-08-04): removing one dead name from such a block (via a noqa directive) caused a
        # SECOND, previously-hidden dead import in the same block to suddenly "appear" --
        # it was there all along, just masked by the key collision.
        out.append((bound, alias_lineno, f"from {node.module} import {alias.name}" + (f" as {alias.asname}" if alias.asname else "")))
    return out


def _quoted_annotation_names(tree: ast.Module) -> set[str]:
    """The names inside annotations that are written as strings: ``x: "Foo | None"``."""
    annotations: list[ast.expr] = []
    for node in nodes_of(tree, ast.arg, ast.AnnAssign, ast.FunctionDef, ast.AsyncFunctionDef):
        if isinstance(node, (ast.arg, ast.AnnAssign)) and node.annotation is not None:
            annotations.append(node.annotation)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns is not None:
            annotations.append(node.returns)
    names: set[str] = set()
    for quoted in (part for annotation in annotations for part in walk_nodes(annotation)):
        if isinstance(quoted, ast.Constant) and isinstance(quoted.value, str):
            try:
                parsed = parse_expression(quoted.value)
            except SyntaxError:
                continue  # a string of a ``Literal[...]`` is no annotation
            names.update(node.id for node in nodes_of(parsed, ast.Name))
    return names


def _names_referenced_in_file(tree: ast.Module) -> set[str]:
    """Every bare ``Name`` reference in ``tree``, those of quoted annotations included. An import statement holds no ``Name``, so what shares its line
    (``import os; HOME = os.getcwd()``) counts."""
    referenced = {node.id for node in nodes_of(tree, ast.Name)} | _quoted_annotation_names(tree)
    # `__all__ = ["name", ...]` entries and dynamic-lookup string arguments count as usage.
    return referenced | _string_spelled_references(tree)


_DYNAMIC_LOOKUP_CALLS = frozenset({"getattr", "hasattr", "setattr", "delattr", "import_module", "__import__"})


def _listed_in_all(node: ast.stmt) -> "ast.expr | None":
    """What the statement puts into ``__all__``: an assignment, ``+=``, ``append`` or ``extend``."""
    call = node.value if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) else None
    if call is not None and isinstance(call.func, ast.Attribute) and call.func.attr in ("append", "extend") and call.args:
        if isinstance(call.func.value, ast.Name) and call.func.value.id == "__all__":
            return call.args[0]
    return exported_by(node)


def _string_spelled_references(tree: ast.Module) -> set[str]:
    """Names a module consumes by spelling them as a string, and only where a string is a genuine reference:
    the entries of a module-level ``__all__`` and the string arguments of a dynamic-lookup call
    (``getattr``/``hasattr``/``setattr``/``delattr``/``importlib.import_module``/``__import__``). Any other
    string literal (a dict key, a log message, a label) is NOT a reference to an import of the same name."""
    return set(tree_memo(tree, "dead_import.string_spelled", lambda: _read_string_spelled(tree)))


def _read_string_spelled(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in module_statements(tree.body):
        exports = _listed_in_all(node)
        if exports is not None:
            # Any expression, not just a literal: ``__all__ = sorted({"a", "b"})`` names the same re-exports.
            for elt in nodes_of(exports, ast.Constant):
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    names.add(elt.value)
    for call in nodes_of(tree, ast.Call):
        func = call.func
        callee = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if callee not in _DYNAMIC_LOOKUP_CALLS:
            continue
        for arg in call.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.isidentifier():
                names.add(arg.value)
    return names


def _consumed_names(tree: ast.Module) -> tuple[set[str], set[str]]:
    """The names a module reads as an attribute or spells as a string, and the names its ``from ... import`` statements bring.

    Both come from ONE walk of the tree: as two walks for two disjoint node types they took 0.73 s against 0.39 s over src/pyutilz."""
    attr_names = _string_spelled_references(tree)
    imported: set[str] = set()
    for node in nodes_of(tree, ast.Attribute, ast.ImportFrom):
        if isinstance(node, ast.Attribute):
            attr_names.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            imported.update(alias.name for alias in node.names if alias.name != "*")
    return attr_names, imported


def _unreferenced_bindings(py: Path, tree: ast.Module) -> list[tuple[str, int, str]]:
    """The import bindings of one module that the module itself never uses."""
    bindings = _imported_bindings(tree, _read_src_lines(py))
    if py.name == "__init__.py":
        # A package ``__init__.py`` is a public facade. A plain ``import pkg.module`` there is kept on
        # purpose (it often installs a patch as a side effect), so only ``from X import Y`` re-exports
        # are checked. A re-export listed in ``__all__`` already counts as used (see
        # ``_names_referenced_in_file``), and one consumed as ``package.name`` is caught by the corpus
        # attribute check, so what remains is a re-export nothing consumes.
        plain_import_lines = {node.lineno for node in tree.body if isinstance(node, ast.Import)}
        bindings = [b for b in bindings if b[1] not in plain_import_lines]
    if not bindings:
        return []
    referenced = _names_referenced_in_file(tree)
    return [b for b in bindings if b[0] not in referenced]


def _importing_files(open_names: set[str], from_import_names_by_file: dict[Path, set[str]]) -> dict[str, list[Path]]:
    """The files that do ``from <anything> import name``, for each of *open_names*."""
    out: dict[str, list[Path]] = {name: [] for name in open_names}
    for path, names in from_import_names_by_file.items():
        for name in names & open_names:
            out[name].append(path)
    return out


def _is_consumed_by_another_files_from_import(name: str, this_file: Path, importing: dict[str, list[Path]]) -> bool:
    """True if some file OTHER than ``this_file`` does ``from <anything> import name``. Excludes
    ``this_file`` itself so the import binding being checked can't trivially "consume itself" by
    virtue of being a ``from`` import in the first place."""
    return any(other != this_file for other in importing[name])


def _spells_one_of(names: set[str], py: Path) -> bool:
    """Whether one of *names* stands in the text of *py* as a whole word, an escape in a string read as what it means."""
    try:
        text = spelled_out(read_source(py))
    except SourceReadError as exc:
        logger.debug("%s cannot be read, so it consumes nothing: %s", py, exc)
        return False
    return any(name in text and re.search(rf"\b{name}\b", text) for name in names)  # the first test is fast, and ``io`` stands in every ``function``


def scan_possibly_dead_import(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
    consumer_roots: Iterable[Path] = (),
) -> list[Finding]:
    """Find a module-level ``import X``/``from X import Y`` binding that's never referenced as a
    bare name anywhere else in its own file, AND never accessed as ``<anything>.Y`` anywhere in
    the whole scanned corpus -- a genuinely unused import, not a facade re-export consumed
    indirectly elsewhere.

    A naive "grep the bare name within this one file" dead-import check has a real false-positive
    class: a name imported purely to be re-exported through a facade module is legitimately
    unused WITHIN its own file, but IS consumed elsewhere via ``facade_module.name`` attribute
    access -- indistinguishable from a bare-name-only scan. Confirmed in the wild during the
    2026-07-21 full-audit (production_scrapers): 9 of 12 audit-suspected "dead" re-exports in
    ``bruteforce_cipher.py`` turned out to be live, consumed via ``import bruteforce_cipher as b;
    b.<name>`` in test files -- only found by hand-grepping every test file for that indirect
    attribute-access pattern, which is exactly what this scanner automates.

    Whole-corpus attribute-access matching is NOT import-alias-resolved (doesn't confirm the
    ``.name`` access is actually on THIS module) -- a deliberately conservative, cheap heuristic:
    a same-named attribute ANYWHERE in the corpus suppresses the finding. False negatives (a
    genuinely dead import sharing its name with an unrelated attribute elsewhere) are the safe
    failure mode; per ``feedback_no_padding_parametric_pins``, this scanner never manufactures a
    finding through guesswork.

    ``consumer_roots`` (e.g. a repo's ``tests/`` and ``benchmarks/``) are indexed for the attribute and
    ``from X import Y`` lookups above but never themselves scanned for findings: a re-export that only a
    test or benchmark consumes is live, so it must not be reported as dead in the package it comes from.

    Severity: Low (a real but low-urgency hygiene finding -- an unused import costs nothing at
    runtime; the risk it guards against is reader confusion and import-time side-effect surprise,
    not a correctness bug).
    """
    unreferenced: list[tuple[Path, str, int, str]] = []
    corpus_attr_names: set[str] = set()
    from_import_names_by_file: dict[Path, set[str]] = {}

    def visit(py: Path) -> None:
        tree = _safe_parse(py)
        if tree is None:
            return
        attr_names, from_import_names_by_file[py] = _consumed_names(tree)
        corpus_attr_names.update(attr_names)
        unreferenced.extend((py, *binding) for binding in _unreferenced_bindings(py, tree))

    each_py_file(root, exclude_dirs, visit)

    # A consumer can only clear a name that is still open, and only by spelling it: every other file of the consumers is read as text and not as a tree.
    unreferenced = [one for one in unreferenced if one[1] not in corpus_attr_names]
    open_names = {name for _, name, _, _ in unreferenced}
    importing = _importing_files(open_names, from_import_names_by_file)
    wanted = {name for py, name, _, _ in unreferenced if not _is_consumed_by_another_files_from_import(name, py, importing)}

    consumed_attrs: set[str] = set()
    consumed_from: dict[Path, set[str]] = {}

    def consume(py: Path) -> None:
        tree = _safe_parse(py) if _spells_one_of(wanted, py) else None
        if tree is not None:
            attr_names, consumed_from[py] = _consumed_names(tree)
            consumed_attrs.update(attr_names)

    for consumer_root in consumer_roots:
        if not wanted or not consumer_root.is_dir() or consumer_root.resolve() == root.resolve():
            continue
        each_py_file(consumer_root, exclude_dirs, consume)
    corpus_attr_names |= consumed_attrs
    from_import_names_by_file.update(consumed_from)
    importing = _importing_files(open_names, from_import_names_by_file)

    findings: list[Finding] = []
    for py, name, lineno, display in unreferenced:
        if name in corpus_attr_names:
            continue  # possibly a facade re-export consumed as <module>.name elsewhere
        if _is_consumed_by_another_files_from_import(name, py, importing):
            continue  # a facade re-export consumed via `from this_module import name` elsewhere
        findings.append(
            Finding(
                check="possibly_dead_import",
                severity="Low",
                file=_rel(py, root),
                line=lineno,
                snippet=_line_text(_read_src_lines(py), lineno),
                detail=(
                    f"'{display}' binds '{name}', never referenced as a bare name in this file and never "
                    f"accessed as '<anything>.{name}' anywhere in the scanned corpus -- looks genuinely "
                    f"unused, not a facade re-export. Remove it, or if it IS consumed indirectly in a way "
                    f"this scan can't see (e.g. via getattr(), a string-keyed dispatch table, or an "
                    f"external consumer outside this scan root), leave a comment explaining why."
                ),
            )
        )
    return findings
