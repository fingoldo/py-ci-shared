"""Shared check: declared architectural layers are not violated by an import.

``scan_import_cycles``-style tooling proves there is no cycle. It does not prove that the layer
which is supposed to be *reusable* stays reusable. A package extracted "for reuse" that imports the
product's own providers and screens is only reusable in the product it came from, and the fact is
invisible until someone tries the second consumer.

Found on 2026-09-02 as glossum P07-5: twelve files under ``lib/core/landing/`` -- the directory whose
whole purpose is to be product-neutral -- imported ``../../providers/theme_provider.dart`` and
``../../screens/landing/widgets/language_selector.dart``. The same round found the check that was
supposed to enforce this (``check-shared-purity.sh``) referenced in two documents and absent from
the repository (C02-8, C03-19), which is its own lesson: a rule nobody can run is a rule nobody has.

A rule is ``from_glob !-> to_glob`` with an optional reason and an allowlist of specific files. Both
relative (``../../providers/x.dart``) and absolute (``package:app/providers/x.dart``) imports are
resolved to a repo-relative path, so a rule cannot be evaded by changing import style.

Dart/TS/JS import lines are read with regexes after comments are removed (an import named in a ``//`` or
``/* */`` comment is not an import). Python files are read with ``ast``, since a Python import names a MODULE, not a
path: ``from ..providers import p`` and ``from pkg.providers import p`` are resolved to the repo-relative file.

Usage::

    from py_ci_shared.import_layering import LayerRule, assert_layering

    def test_core_does_not_import_the_product():
        assert_layering(
            REPO,
            rules=[
                LayerRule("lib/core/**", ["lib/providers/**", "lib/screens/**"],
                          reason="core/ is the product-neutral layer other apps consume"),
            ],
        )
"""

from __future__ import annotations

import ast
import fnmatch
import logging
import os
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ._core.folders import Listing
from ._core.node_index import nodes_of
from ._core.paths import display_root
from ._core import DEFAULT_EXCLUDE, ParsedFile, SourceError, iter_files, read_source, relative_posix
from ._core.perfile import collected_over
from ._core.source import resolve_cached, text_lines
from ._core.visit_cache import facts_of_files

__all__ = ["LayerRule", "assert_layering", "find_layering_violations"]

logger = logging.getLogger(__name__)

# Dart: `import '...'` / `export '...'`; TS/JS: `import {x} from '...'`, `export * from '...'`,
# `require('...')`; Python-style `from x import y` is matched by the same `from` form when the
# module is quoted (a bare Python module name is not a path and is skipped downstream anyway).
_IMPORT_RES = (
    re.compile(r"""^\s*(?:import|export)\s+['"]([^'"]+)['"]"""),
    re.compile(r"""\bfrom\s+['"]([^'"]+)['"]"""),
    re.compile(r"""require\(['"]([^'"]+)['"]\)"""),
)
_SOURCE_SUFFIXES = (".dart", ".py", ".ts", ".tsx", ".js", ".mjs")


@dataclass(frozen=True)
class LayerRule:
    """``from_glob`` must not import anything matching one of ``forbidden``."""

    from_glob: str
    forbidden: Sequence[str]
    reason: str = ""
    allow_files: Sequence[str] = field(default_factory=tuple)
    advisory: bool = False


def _repo_relative_target(importer: Path, raw: str, repo_root: Path, package_roots: dict[str, str], disk: Listing) -> "str | None":
    """Resolve an import string to a repo-relative POSIX path, or None when it is external."""
    if raw.startswith("dart:") or raw.startswith("http"):
        return None
    if raw.startswith("package:"):
        rest = raw[len("package:") :]
        pkg, _, tail = rest.partition("/")
        root = package_roots.get(pkg)
        if root is None:
            return None
        return f"{root}/{tail}"
    if raw.startswith("."):
        try:
            return resolve_cached(importer.parent / raw).relative_to(resolve_cached(repo_root)).as_posix()
        except (ValueError, OSError) as exc:
            logger.debug("import target is outside the repo or unreadable: %s", type(exc).__name__)
            return None
    if "/" in raw and not raw.startswith("/"):
        # A bare relative path (Dart allows `import 'widgets/x.dart';` inside the same directory).
        candidate = importer.parent / raw
        if disk.kind(os.fspath(candidate)):
            try:
                return resolve_cached(candidate).relative_to(resolve_cached(repo_root)).as_posix()
            except (ValueError, OSError) as exc:
                logger.debug("import target is outside the repo or unreadable: %s", type(exc).__name__)
                return None
    return None


def _strip_comments(text: str) -> str:
    """*text* with ``//`` line comments and ``/* */`` block comments removed outside string literals; newlines kept."""
    out: list[str] = []
    i, n = 0, len(text)
    quote = ""
    while i < n:
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote or ch == "\n":
                quote = ""
            i += 1
            continue
        if ch in "'\"`":
            quote = ch
            out.append(ch)
            i += 1
            continue
        if text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end == -1 else end
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            stop = n if end == -1 else end + 2
            out.append("\n" * text.count("\n", i, stop))
            i = stop
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _python_module_file(module: str, base_dirs: Sequence[Path], disk: Listing) -> "Path | None":
    """The file a dotted *module* names under the first base dir holding it (``a/b.py`` or ``a/b/__init__.py``)."""
    parts = [part for part in module.split(".") if part]
    for base in base_dirs:
        for candidate in (base.joinpath(*parts).with_suffix(".py"), base.joinpath(*parts, "__init__.py")):
            if parts and disk.kind(os.fspath(candidate)) == "file":
                return candidate
    return None


def _import_requests(node: ast.Import | ast.ImportFrom) -> list[tuple[int, str, list[str]]]:
    """``(level, module, imported names)`` for an ``import`` or ``from ... import`` node."""
    if isinstance(node, ast.Import):
        return [(0, alias.name, []) for alias in node.names]
    return [(node.level, node.module or "", [alias.name for alias in node.names if alias.name != "*"])]


def _import_bases(path: Path, repo_root: Path, package_roots: "dict[str, str]", level: int, module: str) -> "tuple[list[Path], str]":
    """The directories an import is looked up under, and the module name left to look up in them."""
    if level:
        anchor = path.parent
        for _ in range(level - 1):
            anchor = anchor.parent
        return [anchor], module
    head, _, rest = module.partition(".")
    if head in package_roots:
        return [repo_root / package_roots[head]], rest
    return [repo_root, repo_root / "src"], module


def _request_targets(bases: Sequence[Path], level: int, module: str, names: Sequence[str], disk: Listing) -> list[Path]:
    """The files one import request resolves to; none for a third-party or stdlib module."""
    found = [f for f in (_python_module_file(f"{module}.{n}" if module else n, bases, disk) for n in names) if f is not None]
    if found:
        return found
    inits = (base / "__init__.py" for base in bases)
    own = _python_module_file(module, bases, disk) if module else next((path for path in inits if disk.kind(os.fspath(path)) == "file"), None)
    if own is None and not level and module and not any(disk.kind(os.fspath(b / module.split(".")[0])) for b in bases):
        return []  # a third-party or stdlib module: not a path in this repository
    return [own if own is not None else bases[0].joinpath(*module.split(".")).with_suffix(".py")]


_Requests = list[tuple[int, list[tuple[int, str, list[str]]]]]  # (line, what it asks for) for each import statement


def _python_requests(parsed: ParsedFile) -> "list[tuple[str, _Requests]]":
    return [(parsed.rel, [(node.lineno, _import_requests(node)) for node in nodes_of(parsed.tree, ast.Import, ast.ImportFrom)])]


def _python_targets(
    path: Path, statements: "_Requests", repo_root: Path, package_roots: "dict[str, str]", disk: Listing, led: "dict[tuple[Any, ...], list[str]]"
) -> Iterator[tuple[int, str]]:
    """``(line, repo-relative target)`` for every import in a Python file that resolves inside the repository: the
    submodule an imported name is, when it is one, else the module imported from. *led* keeps where a request led: thousands of files import the same modules."""
    folder = os.fspath(path.parent)
    for line, requests in statements:
        seen: set[str] = set()
        for level, module, names in requests:
            key = folder if level else "", level, module, *names
            if key not in led:
                bases, rest = _import_bases(path, repo_root, package_roots, level, module)
                led[key] = [relative_posix(target, repo_root) for target in _request_targets(bases, level, rest, names, disk)]
            for rel in led[key]:
                if rel not in seen:
                    seen.add(rel)
                    yield line, rel


def _text_requests(path: Path) -> "tuple[list[tuple[int, str]], Optional[tuple[int, str, str]]]":
    """``([(line, quoted import)], None)`` of a file that is not Python, or no import and the reason why it cannot be read."""
    try:
        text = _strip_comments(read_source(path))
    except SourceError as exc:
        return [], (exc.line if exc.line is not None else 1, exc.kind, exc.message)
    out: "list[tuple[int, str]]" = []
    for i, line in enumerate(text_lines(text), start=1):
        match = next(filter(None, (pattern.search(line) for pattern in _IMPORT_RES)), None)
        if match is not None:
            out.append((i, match.group(1)))
    return out, None


def _targets_of(paths: "Sequence[Path]", repo_root: Path, package_roots: "dict[str, str]") -> "Iterator[tuple[list[tuple[int, str]], Optional[tuple[int, str, str]]]]":
    """For each of *paths* its imports that lead into the repository, or the reason why they are not known. What a file asks for is remembered with the file;
    where that leads is looked up anew, in one listing of the folders."""
    disk = Listing()
    led: "dict[tuple[Any, ...], list[str]]" = {}
    python = [path for path in paths if path.suffix == ".py"]
    requested, scan = collected_over(python, _python_requests, root=repo_root, min_files=0)
    statements = dict(requested)
    broken = {problem.rel: (problem.line or 1, problem.kind, problem.message) for problem in scan.unparsed}
    texts = [path for path in paths if path.suffix != ".py"]
    quoted = dict(zip(texts, facts_of_files(texts, _text_requests, repo_root)))
    for path in paths:
        if path in quoted:
            lines, problem = quoted[path]
            targets = ((line, _repo_relative_target(path, raw, repo_root, package_roots, disk)) for line, raw in lines)
            yield [(line, target) for line, target in targets if target is not None], problem
        else:
            rel = relative_posix(path, repo_root)
            yield list(_python_targets(path, statements.get(rel, []), repo_root, package_roots, disk, led)), broken.get(rel)


def _rule_problems(rel: str, targets: Iterable[tuple[int, str]], applicable: Sequence[LayerRule]) -> list[str]:
    """One problem string per import in *targets* that a rule in *applicable* forbids for the file *rel*."""
    out: list[str] = []
    for i, target in targets:
        for rule in applicable:
            if rel in rule.allow_files:
                continue
            for forbidden in rule.forbidden:
                if fnmatch.fnmatch(target, forbidden):
                    tag = "ADVISORY " if rule.advisory else ""
                    because = f" ({rule.reason})" if rule.reason else ""
                    out.append(f"{tag}{rel}:{i}: imports {target} - {rule.from_glob} must not depend " f"on {forbidden}{because}.")
                    break
    return out


def find_layering_violations(
    repo_root: Path,
    rules: Iterable[LayerRule],
    *,
    package_roots: "dict[str, str] | None" = None,
    source_suffixes: Sequence[str] = _SOURCE_SUFFIXES,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> list[str]:
    """Return one problem string per import that crosses a declared layer boundary.

    ``package_roots`` maps a package name to the repo-relative directory its ``package:`` imports
    resolve to (e.g. ``{"glossum": "lib"}``), so ``package:glossum/providers/x.dart`` is checked by
    the same rule as ``../../providers/x.dart``.
    """
    package_roots = dict(package_roots or {})
    rules = list(rules)
    problems: list[str] = []
    judged: "list[tuple[Path, str, list[LayerRule]]]" = []
    for path in iter_files(repo_root, tuple(f"*{suffix}" for suffix in source_suffixes), exclude=DEFAULT_EXCLUDE | {".dart_tool"}):
        rel = relative_posix(path, repo_root)
        applicable = [r for r in rules if fnmatch.fnmatch(rel, r.from_glob)]
        if applicable:
            judged.append((path, rel, applicable))
    for (_, rel, applicable), (targets, broken) in zip(judged, _targets_of([path for path, _, _ in judged], repo_root, package_roots)):
        if broken is None:
            problems.extend(_rule_problems(rel, targets, applicable))
        elif not allow_unparsed:
            line, kind, message = broken
            problems.append(f"{rel}:{line}: cannot be {'parsed' if kind == 'unparsable' else 'read'}, so its imports were not checked: {message}")
    examined = len(judged)
    if rules and examined < min_files:
        problems.append(
            f"no source file under {display_root(repo_root)} matched any rule's from_glob "
            f"({[r.from_glob for r in rules]}) - this check examined nothing ({examined} file(s) matched, need {min_files}), which reads as a pass."
        )
    return problems


def assert_layering(
    repo_root: Path,
    rules: Iterable[LayerRule],
    *,
    package_roots: "dict[str, str] | None" = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on any non-advisory layering violation; write advisory ones to stderr."""
    import pytest

    problems = find_layering_violations(repo_root, rules, package_roots=package_roots, min_files=min_files, allow_unparsed=allow_unparsed)
    blocking = [p for p in problems if not p.startswith("ADVISORY ")]
    for p in problems:
        if p.startswith("ADVISORY "):
            print(p, file=sys.stderr)
    if blocking:
        pytest.fail(f"{len(blocking)} layering violation(s):\n  " + "\n  ".join(blocking))
