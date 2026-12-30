"""Shared check: a documented inventory is computed from the thing it documents.

``readme_env_var_parity.py`` already does this for environment variables. This module is
the same idea applied to the three inventories that drifted hardest in one consuming repo's
2026-09-02 documentation audit -- eleven findings between them, every one mechanical:

* **(a) Extras groups.** A README install block listed three packages that had since moved
  to core and omitted the group's two heaviest members; another group's bullet omitted two
  of its seven members; eight of sixteen declared groups appeared in the install block not
  at all; and the group advertised as the "full install (recommended)" silently omitted
  four groups, so the recommended install could not import three shipped modules.
* **(b) Module coverage.** Twelve shipped modules appeared in no documentation at all,
  including a whole subpackage and a CHANGELOG headline feature.
* **(c) Named things that do not exist.** CONTRIBUTING told contributors to use a pytest
  marker that is a collection ERROR under ``--strict-markers``, and pointed at a benchmark
  path that had moved.

* **(d) Lists.** A README that lists the folders of the screens, or the paths that start a hook, is compared with the folder
  or the script itself (:class:`DocumentedList`, :func:`find_list_drift`). The better repair is often to name the source instead.

Rule (b) is the risky one and is reported separately so a consumer can warn on it while
blocking (a) and (c): a deliberately-undocumented private helper is indistinguishable from
an oversight without an explicit by-design list.

``pytest``/``tomllib`` are imported lazily, matching this package's other modules.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ._core.folders import Listing
from ._core import DEFAULT_EXCLUDE, SourceReadError, exists_exact_case, iter_files, read_source
from ._core.documents import toml_of

__all__ = [
    "DocumentedList",
    "assert_no_inventory_drift",
    "find_aggregate_group_drift",
    "find_extras_documentation_drift",
    "find_list_drift",
    "find_phantom_doc_paths",
    "find_undeclared_markers",
    "find_undocumented_modules",
    "resolve_extras_group",
]

# Package names as they appear in a dependency spec, stripped of version/marker/extras.
_REQUIREMENT_NAME_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)")
# A self-referential extras spec: `mypkg[a,b]`.
_SELF_EXTRA_RE = re.compile(r"^[A-Za-z0-9._-]+\[([^\]]+)\]$")
# Words in a prose description that could be package names.
_PROSE_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9._-]{1,}")
# `@pytest.mark.<name>` mentioned anywhere in prose.
_MARKER_MENTION_RE = re.compile(r"@pytest\.mark\.(\w+)")
# A backtick-quoted token that looks like a repo path or glob (it contains a separator and
# no whitespace). Deliberately narrow: bare filename mentions in prose are far too noisy.
_BACKTICK_PATH_RE = re.compile(r"`([\w.*/\[\]{}-]*/[\w.*/\[\]{}-]*)`")
_PYTEST_BUILTIN_MARKERS = frozenset({"skip", "skipif", "xfail", "parametrize", "usefixtures", "filterwarnings", "tryfirst", "trylast", "no_cover"})


def _normalize(name: str) -> str:
    """PEP 503 name normalization, minus the variant suffixes wheels add."""
    normalized = re.sub(r"[-_.]+", "-", name).lower()
    return normalized[: -len("-binary")] if normalized.endswith("-binary") else normalized


def _requirement_name(spec: str) -> str:
    match = _REQUIREMENT_NAME_RE.match(spec.strip())
    return match.group(1) if match else spec.strip()


def _self_extras(head: str, optional_dependencies: Mapping[str, Any], project_name: Optional[str]) -> Optional[list[str]]:
    """The extras groups *head* pulls from THIS project (``mypkg[a,b]``), or None for any other package's extras.

    With *project_name* only that name is followed, so ``requests[socks]`` is the package ``requests``. Without it
    (a caller that has only the extras table) a spec is self-referential only when every extra it names is a group
    declared here.
    """
    match = _SELF_EXTRA_RE.match(head)
    if not match:
        return None
    referenced = [name.strip() for name in match.group(1).split(",") if name.strip()]
    if project_name is not None:
        return referenced if _normalize(_requirement_name(head)) == _normalize(project_name) else None
    return referenced if referenced and all(name in optional_dependencies for name in referenced) else None


def _project_name(data: Mapping[str, Any]) -> Optional[str]:
    name = data.get("project", {}).get("name")
    return name if isinstance(name, str) and name else None


def _load_pyproject(pyproject_path: Path) -> dict[str, Any]:

    data: dict[str, Any] = toml_of(read_source(pyproject_path))
    return data


def _read_doc(doc_path: Path, problems: list[str]) -> Optional[str]:
    """The text of *doc_path* (BOM stripped), or None after appending a problem when it cannot be decoded."""
    try:
        return read_source(doc_path)
    except SourceReadError as exc:
        problems.append(f"{doc_path.name}: unreadable, so it was not checked: {exc.message}")
        return None


def resolve_extras_group(
    optional_dependencies: dict[str, list[str]],
    group: str,
    _seen: set[str] | None = None,
    *,
    project_name: Optional[str] = None,
) -> set[str]:
    """Return the fully-resolved, normalized package set for one extras group.

    Self-referential specs (``mypkg[a,b]``) are followed transitively, which is the whole
    point: a README calling ``[all,dev]`` the recommended install is making a claim about
    what ``[all]`` RESOLVES to, not about the one line that declares it. Another package's
    extras (``requests[socks]``) are that package, not a reference (see :func:`_self_extras`).
    """
    seen = _seen if _seen is not None else set()
    if group in seen or group not in optional_dependencies:
        return set()
    seen.add(group)
    members: set[str] = set()
    for spec in optional_dependencies[group]:
        head = spec.split(";")[0].strip()
        referenced = _self_extras(head, optional_dependencies, project_name)
        if referenced is not None:
            for name in referenced:
                members |= resolve_extras_group(optional_dependencies, name, seen, project_name=project_name)
        else:
            members.add(_normalize(_requirement_name(head)))
    return members


def find_extras_documentation_drift(
    pyproject_path: Path,
    doc_path: Path,
    bullet_pattern: str,
    *,
    ignore_packages: Iterable[str] = (),
    undocumented_groups: Iterable[str] = (),
) -> list[str]:
    """Return one message per extras group that the docs describe wrongly or not at all.

    Args:
        pyproject_path: source of truth -- ``[project.optional-dependencies]``.
        doc_path: the prose file carrying the install block.
        bullet_pattern: a regex with two capture groups, ``(group_name)`` and
            ``(description)``, matching one documented extras bullet.
        ignore_packages: packages deliberately not enumerated in prose -- a shared
            transitive pin that appears in most groups and would clutter every bullet.
        undocumented_groups: groups deliberately absent from the install block, typically
            because a superset group documents them.

    Reports three drift shapes: a group with no bullet, a bullet naming a package the group
    does not contain (the "now core, still advertised" shape), and a bullet omitting a
    package the group does contain (the "two heaviest members missing" shape).
    """
    data = _load_pyproject(pyproject_path)
    optional_dependencies = data.get("project", {}).get("optional-dependencies", {})
    project = _project_name(data)
    ignored = {_normalize(name) for name in ignore_packages}
    exempt_groups = set(undocumented_groups)

    problems: list[str] = []
    text = _read_doc(doc_path, problems)
    if text is None:
        return problems
    documented: dict[str, str] = {}
    for match in re.finditer(bullet_pattern, text):
        documented[match.group(1)] = match.group(2)

    resolved = {group: resolve_extras_group(optional_dependencies, group, project_name=project) for group in optional_dependencies}
    # A prose token counts as a package claim only if it names a package declared
    # SOMEWHERE in the file's extras -- otherwise every ordinary English word in the
    # description would read as a phantom dependency.
    every_declared = set().union(*resolved.values()) if resolved else set()
    for group in sorted(optional_dependencies):
        if group in exempt_groups:
            continue
        if group not in documented:
            problems.append(f"{doc_path.name}: extras group [{group}] is declared in pyproject.toml but documented nowhere in the install block")
            continue
        actual = resolved[group] - ignored
        prose_tokens = {_normalize(token) for token in _PROSE_TOKEN_RE.findall(documented[group])}
        missing = sorted(name for name in actual if name not in prose_tokens)
        phantom = sorted(token for token in prose_tokens if token in every_declared and token not in actual and token not in ignored)
        if missing:
            problems.append(f"{doc_path.name}: [{group}] description omits {missing} (declared in pyproject.toml)")
        if phantom:
            problems.append(f"{doc_path.name}: [{group}] description names {phantom}, which the group does not contain")
    problems.extend(
        f"{doc_path.name}: install block documents extras group [{group}], which pyproject.toml does not declare"
        for group in sorted(documented)
        if group not in optional_dependencies
    )
    return problems


def find_aggregate_group_drift(pyproject_path: Path, doc_path: Path, pattern: str) -> list[str]:
    """Return one message if the docs' stated composition of an aggregate extras group
    disagrees with what the group actually references.

    An aggregate group (``all = ["mypkg[a,b,c]"]``) is documented by naming its member
    GROUPS, not its packages, so the package-level rule above cannot check it -- and it is
    the group a README calls the "full install (recommended)", which makes a silent omission
    there the most expensive documentation drift in the file.

    Args:
        pyproject_path: the ``pyproject.toml`` whose ``[project.optional-dependencies]`` is the source of truth.
        doc_path: the document whose prose states the aggregate group's composition.
        pattern: a regex with two capture groups, ``(group_name)`` and a comma-separated
            ``(member_group_list)``, matching the prose that states the composition.
    """
    data = _load_pyproject(pyproject_path)
    optional_dependencies = data.get("project", {}).get("optional-dependencies", {})
    project = _project_name(data)
    problems: list[str] = []
    text = _read_doc(doc_path, problems)
    if text is None:
        return problems
    for match in re.finditer(pattern, text):
        group, stated_list = match.group(1), match.group(2)
        stated = {name.strip() for name in stated_list.split(",") if name.strip()}
        actual: set[str] = set()
        for spec in optional_dependencies.get(group, []):
            referenced = _self_extras(spec.split(";")[0].strip(), optional_dependencies, project)
            if referenced is not None:
                actual |= set(referenced)
        if stated != actual:
            problems.append(f"{doc_path.name}: [{group}] is documented as {sorted(stated)} but pyproject.toml resolves it to {sorted(actual)}")
    return problems


def find_undocumented_modules(
    package_dir: Path,
    doc_paths: Sequence[Path],
    *,
    undocumented_by_design: Iterable[str] = (),
) -> list[str]:
    """Return the dotted name of every shipped module mentioned in none of ``doc_paths``.

    ``__init__.py`` files are represented by their package's dotted name. A module counts as
    documented if either its dotted name or its bare stem appears anywhere in any doc file --
    deliberately generous, because module-orientation docs write ``pythonlib.py`` and
    ``gpu_dispatch`` rather than fully-qualified paths, and the failure being caught is
    "documented NOWHERE", not "documented thinly". Private modules (a leading underscore on
    any path segment) and ``__main__`` are skipped: they are implementation detail of the
    package that documents them.
    """
    exempt = set(undocumented_by_design)
    unreadable: list[str] = []
    corpus = "\n".join(text for path in doc_paths if path.is_file() for text in [_read_doc(path, unreadable)] if text is not None)
    if unreadable:
        raise AssertionError("; ".join(unreadable))
    documented_words: set[str] = set()
    for word in re.findall(r"[A-Za-z_][\w.]*", corpus):
        # `pythonlib.py` and a sentence-final `utils.` both name the module, so the suffix and the full stop go.
        word = word.rstrip(".")
        documented_words.add(word)
        if word.endswith((".py", ".pyi")):
            documented_words.add(word.rsplit(".", 1)[0])
    package_name = package_dir.name
    undocumented: list[str] = []
    for module_path in iter_files(package_dir, ("*.py",), exclude=DEFAULT_EXCLUDE):
        relative = module_path.relative_to(package_dir)
        parts = list(relative.parts[:-1]) + ([] if relative.stem == "__init__" else [relative.stem])
        if not parts or any(part.startswith("_") for part in parts):
            continue
        dotted = ".".join([package_name, *parts])
        if dotted in exempt or dotted in corpus or parts[-1] in documented_words:
            continue
        # A module whose PARENT package is documented is covered at the granularity the docs
        # chose. Orientation docs describe a package and its purpose, not each of the files a
        # split produced; demanding a mention of every one of them turns this into noise
        # (measured: 121 findings instead of the 9 real gaps) and buries the module whose
        # WHOLE package is missing, which is the failure worth catching.
        parent = ".".join([package_name, *parts[:-1]])
        if len(parts) > 1 and (parent in corpus or parts[-2] in documented_words):
            continue
        undocumented.append(dotted)
    return undocumented


def _recent_lines(lines: list[str], keep: int | None) -> list[str]:
    """*lines* cut before the ``##`` heading that opens section ``keep + 1`` (all of them when *keep* is None)."""
    if keep is None:
        return lines
    seen = 0
    for index, heading in enumerate(lines):
        if heading.startswith("## "):
            seen += 1
            if seen > keep:
                return lines[:index]
    return lines


def _is_ignored_token(target: str, ignored: set[str]) -> bool:
    # An ignore entry ending in `/` reads as a directory and covers what is under it.
    # It was matched exactly, so `lib/shared/` in the list did not cover
    # `lib/shared/access/` and every path inside an ignored directory still reported.
    return target in ignored or any(target.startswith(prefix) for prefix in ignored if prefix.endswith("/")) or "://" in target or target.startswith(("-", "/"))


def _looks_like_path(target: str) -> bool:
    return target.endswith("/") or "*" in target or bool(re.search(r"\.\w+$", target))


def _doc_label(doc_path: Path, repo_root: Path) -> str:
    # Repo-relative when possible: a project with both `README.md` and
    # `lib/src/README.md` gets two findings labelled `README.md:5` otherwise, and the
    # reader cannot tell which file to open.
    try:
        return doc_path.resolve().relative_to(repo_root.resolve()).as_posix()
    except (ValueError, OSError):  # best-effort: falls back to the bare file name, only used as a label
        return doc_path.name


def find_phantom_doc_paths(
    doc_paths: Sequence[Path],
    repo_root: Path,
    *,
    search_roots: Sequence[Path] = (),
    ignore: Iterable[str] = (),
    recent_sections: Mapping[str, int] | None = None,
) -> list[str]:
    """Return one message per backtick-quoted repo path or glob in prose that matches nothing.

    Scoped to backticked tokens containing a ``/``: a bare filename mention in prose is
    normal English about a module, while an explicit path is a claim about the tree. A token
    additionally has to LOOK like a path -- carry a file extension, a trailing slash, or a
    glob character -- so that an ordinary slashed phrase (``try/except``, ``and/or``) is not
    read as a broken path.

    Args:
        doc_paths: the documents whose backticked repo paths are checked.
        repo_root: the directory a documented path is resolved against by default.
        search_roots: extra directories a documented path may be relative to, beyond
            ``repo_root``. Docs routinely write a path relative to the source package
            (``web/browser.py``) rather than to the repo, and both are legitimate.
        ignore: path tokens to skip entirely (deliberately aspirational or externally-owned ones).
        recent_sections: ``{filename: n}`` -- scan only the first ``n`` ``##`` sections of that
            document. For a CHANGELOG this is the difference between a useful check and an
            impossible one: an old entry names the tree AS IT WAS, so a refactor that moves a
            directory makes every entry that ever mentioned it fail, and the only way to go green
            is to rewrite history into something that did not happen. Measured on one consuming
            repo after its core extraction: 61 of 70 findings were changelog entries that were
            true on the day they were written. The newest section describes the tree that exists
            now and is worth checking; the ones below it are a record. Keyed by file NAME rather
            than applied to every doc, because a README's sections are all current and trimming
            them would quietly stop checking most of it.
    """
    ignored = set(ignore)
    roots = [repo_root, *search_roots]
    there = Listing()
    problems: list[str] = []
    for doc_path in doc_paths:
        if not doc_path.is_file():
            continue
        text = _read_doc(doc_path, problems)
        if text is None:
            continue
        lines = _recent_lines(text.splitlines(), (recent_sections or {}).get(doc_path.name))
        for line_number, line in enumerate(lines, start=1):
            for target in _BACKTICK_PATH_RE.findall(line):
                if _is_ignored_token(target, ignored) or not _looks_like_path(target):
                    continue
                # Also relative to the doc's OWN directory. A `SCRIPTS.md` living in `e2e/` writes
                # `tests/*.spec.ts` because that is what a reader standing in `e2e/` types, and the
                # prose is right - only a repo-root reading of it is wrong.
                candidates = [*roots, doc_path.parent]
                if any(exists_exact_case(root / target, root, there=there) or any(root.glob(target)) for root in candidates):
                    continue
                problems.append(f"{_doc_label(doc_path, repo_root)}:{line_number}: `{target}` does not exist in the repo")
    return problems


def find_undeclared_markers(doc_paths: Sequence[Path], pyproject_path: Path) -> list[str]:
    """Return one message per ``@pytest.mark.<name>`` named in prose but never declared.

    Under ``--strict-markers`` an undeclared marker is a collection ERROR, so a contributor
    following the documentation cannot run the suite at all.
    """
    data = _load_pyproject(pyproject_path)
    # A marker line is `name: description` or `name(args): description`.
    declared = {re.split(r"[:(]", entry, maxsplit=1)[0].strip() for entry in data.get("tool", {}).get("pytest", {}).get("ini_options", {}).get("markers", [])}
    declared |= _PYTEST_BUILTIN_MARKERS
    problems: list[str] = []
    for doc_path in doc_paths:
        if not doc_path.is_file():
            continue
        text = _read_doc(doc_path, problems)
        if text is None:
            continue
        for line_number, line in enumerate(text.splitlines(), start=1):
            problems.extend(
                f"{doc_path.name}:{line_number}: @pytest.mark.{marker} is documented but not declared in [tool.pytest.ini_options] markers -- a collection ERROR under --strict-markers"
                for marker in _MARKER_MENTION_RE.findall(line)
                if marker not in declared
            )
    return problems


@dataclass(frozen=True)
class DocumentedList:
    """One list in a document and the thing it lists.

    *listed* is a regular expression whose group 1 is the text of the list in *doc*, and *item* one whose group 1 is an entry in
    it. The source is a glob from the repository's root (``lib/screens/*/``; the names of what it finds are the entries), or a
    file with a regular expression for its list and one for an entry. A slash at the end of an entry does not count.
    """

    doc: str
    listed: str
    source: "str | tuple[str, str, str]"
    item: str = r"`([^`]+)`"
    ignored: "tuple[str, ...]" = ()


def _entries_of(root: Path, rel: str, listed: str, item: str, problems: list[str]) -> Optional[set[str]]:
    text = _read_doc(root / rel, problems) if (root / rel).is_file() else None
    found = re.search(listed, text, re.DOTALL) if text is not None else None
    entries = {m.group(1).strip().rstrip("/") for m in re.finditer(item, found.group(1))} if found else set()
    if entries:
        return entries
    problems.append(f"{rel}: no list matches {listed!r}: the comparison would pass with nothing compared")
    return None


def find_list_drift(repo_root: Path, lists: Iterable[DocumentedList]) -> list[str]:
    """What each document lists and the source does not have, and the reverse. An empty side is a problem, not a pass."""
    problems: list[str] = []
    for row in lists:
        documented = _entries_of(repo_root, row.doc, row.listed, row.item, problems)
        if isinstance(row.source, str):
            where = row.source
            actual: Optional[set[str]] = {p.name for p in repo_root.glob(where.rstrip("/")) if p.is_dir() or not where.endswith("/")}
            if not actual:
                problems.append(f"{where}: names nothing under the repo root")
        else:
            where = row.source[0]
            actual = _entries_of(repo_root, *row.source, problems)
        if not documented or not actual:
            continue
        ignored = set(row.ignored)
        problems.extend(f"{row.doc}: lists `{name}`, which {where} does not have" for name in sorted(documented - actual - ignored))
        problems.extend(f"{row.doc}: leaves out `{name}` of {where}; or name the source instead of a list" for name in sorted(actual - documented - ignored))
    return problems


def assert_no_inventory_drift(problems: Sequence[str], what: str) -> None:
    """Fail with every problem listed, or do nothing. Shared by all four rules above."""
    import pytest

    if problems:
        pytest.fail(f"{len(problems)} {what}:\n  " + "\n  ".join(problems))
