"""Shared check: every git-URL dependency in pyproject.toml is pinned to a
full commit SHA, not floating on a branch/tag.

Generalizes a 2026-07-21 audit finding (S-04): a ``py-ci-shared`` git
dependency in one consuming repo floated on the default branch with no
commit pin, unlike a sibling ``pyutilz`` git dependency in the same file
which WAS pinned -- and the adjacent comment incorrectly claimed it
mirrored that pattern. A floating git dependency means every fresh
``pip install`` (a new dev machine, a CI runner, a Docker rebuild) can
silently pull in a DIFFERENT commit than the one actually developed/tested
against -- the exact reproducibility guarantee a version pin exists to
provide, undone by one un-pinned line.

Usage (in a consuming repo's test suite)::

    from pathlib import Path
    from py_ci_shared.git_dependency_pins import assert_all_git_dependencies_pinned

    def test_all_git_dependencies_pinned():
        assert_all_git_dependencies_pinned(Path(__file__).resolve().parents[2] / "pyproject.toml")

A requirements file can be given instead; the files that it includes are read with it.

Two further checks live here too. :func:`assert_pins_agree` fails unless every pin of one dependency across a
set of files (requirements, pyproject, the locks of uv, poetry and pdm, CI workflows) names the same commit, and
:func:`assert_installed_includes_pin` fails when the installed copy -- an editable checkout, or a git install
recorded in ``direct_url.json`` -- does not include the pinned commit.

Deliberately dependency-light: ``tomllib``/``pytest`` are imported lazily,
matching this package's other modules.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ._core.inputs import environment_value
from ._core.paths import display_root
from ._core.shared_helpers import normalize_distribution_name, shell_tokens
from ._core import SourceParseError, SourceReadError, read_source, relative_posix
from ._shell_blocks import same_mapping

__all__ = [
    "PyprojectParseError",
    "assert_all_git_dependencies_pinned",
    "assert_installed_includes_pin",
    "assert_pins_agree",
    "find_unpinned_git_dependencies",
    "installed_pin_problem",
    "pinned_shas",
]

logger = logging.getLogger(__name__)

# A git URL dependency, PEP 508 direct-reference form: `name @ git+URL[@ref]`. Captures the
# WHOLE URL blob (ref, if any, still embedded) -- ref extraction is done separately in
# _extract_ref, since a regex alone can't reliably tell an auth '@' (`git+https://user@host/...`)
# apart from a ref '@' (`git+https://host/...@ref`) when only ONE '@' is present in the blob.
# The name may carry extras (`foo[cli] @ git+...`).
_GIT_DEP_RE = re.compile(r"^\s*[\"']?[\w.-]+(?:\s*\[[^\]]*\])?\s*@\s*((?i:git)\+[^\s\"'#]+)", re.MULTILINE)
# Git accepts a SHA in either case; an uppercase one is still a full pin.
_FULL_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")


def _extract_ref(git_url: str) -> str | None:
    """Return the ref suffix of a ``git+URL[@ref]`` string, or ``None`` if no
    ref is present at all (the fully-unpinned, floats-on-whatever-HEAD-is case).

    An auth ``@`` (``git+https://user:pass@host/path``) always sits between
    ``://`` and the FIRST ``/`` that follows it (host/port can't contain a
    ``/``); any ``@`` after that first post-``://`` ``/`` is a ref separator,
    not auth. This correctly handles the no-ref case (whether or not auth is
    present) instead of assuming "one ``@`` present" always means "a ref is
    present" -- a bare ``git+https://host/path`` and a bare
    ``git+https://user@host/path`` (auth, no ref) both correctly resolve to
    "no ref", where a naive single-``@``-means-ref-separator regex would
    misparse the latter's auth ``@`` as if it introduced a ref.
    """
    scheme_end = git_url.find("://")
    if scheme_end == -1:
        # No scheme (e.g. a bare `git+ssh` shorthand this project doesn't use) --
        # fall back to "last '@', if any, is the ref separator".
        if "@" not in git_url:
            return None
        return git_url.rsplit("@", 1)[1]
    host_start = scheme_end + 3
    path_start = git_url.find("/", host_start)
    if path_start == -1:
        path_start = len(git_url)
    after_host = git_url[path_start:]
    if "@" not in after_host:
        return None
    return after_host.rsplit("@", 1)[1]


@dataclass(frozen=True)
class _Violation:
    """One unpinned git dependency: *legacy* is the string :func:`find_unpinned_git_dependencies` has always returned."""

    legacy: str
    name: str  # the dependency's name ("" when the line names none)
    how: str  # its ref, or "<no ref>", or "branch=..." for a source table
    needle: str  # text that locates the line in the file (49-T6)


def find_unpinned_git_dependencies(
    pyproject_path: Path,
    *,
    allow_unpinned_url_prefixes: Sequence[str] = (),
) -> list[str]:
    """Return every git-dependency line in ``pyproject_path`` whose ref is
    NOT a full 40-hex-character commit SHA (a branch name, a tag, a
    short/abbreviated SHA, or NO REF AT ALL all count as unpinned -- only
    the full SHA guarantees the exact commit, since a tag can be moved, a
    short SHA can become ambiguous as the repo grows, and no ref at all
    floats on whatever the default branch's HEAD happens to be at install
    time).

    Args:
        pyproject_path: The ``pyproject.toml`` to scan.
        allow_unpinned_url_prefixes: Git-URL prefixes exempt from the pin
            requirement -- intended for FIRST-PARTY dependencies (an upstream
            the same owner controls), where the supply-chain threat the SHA
            pin defends against does not apply: whoever could move the
            upstream ref could equally push to this repo directly, so the
            pin buys ~nothing while costing a hand-maintained SHA bump in
            every satellite on each upstream release. Only exempt a URL when
            a committed lockfile (``uv.lock``/``poetry.lock``) still pins the
            resolved commit -- the lock, not the pyproject line, is then what
            provides reproducibility. Leave empty (the default) for
            third-party git dependencies, where the SHA pin is the only
            defence and remains mandatory.

    Returns:
        The raw ref string found for each violation (e.g. ``"master"``,
        ``"v1.2.0"``, or the literal string ``"<no ref>"`` when none is
        present at all), not line numbers -- pyproject.toml dependency
        arrays are typically short enough that this is enough to locate
        the line.

    Raises:
        PyprojectParseError: the file is not valid TOML, so no dependency in it could be checked.
    """
    return [v.legacy for v in _find_violations(pyproject_path, allow_unpinned_url_prefixes=allow_unpinned_url_prefixes)]


def _find_violations(pyproject_path: Path, *, allow_unpinned_url_prefixes: Sequence[str] = ()) -> list[_Violation]:
    """Every unpinned git dependency, with the name and text that locate it (see :func:`find_unpinned_git_dependencies`)."""
    path = Path(pyproject_path)
    data: dict[str, Any] = {}
    if _is_requirements_file(path):
        requirements = _requirement_lines(path, set())
    else:
        data = _load_toml(path)
        tool = data.get("tool")
        others = {key: value for key, value in tool.items() if key != "py_ci_shared"} if isinstance(tool, dict) else tool
        requirements = list(_strings({**data, "tool": others}))  # the settings of these checks hold URLs that nothing installs
    violations: list[_Violation] = []
    for requirement in requirements:
        m = _GIT_DEP_RE.match(requirement)
        if m is None:
            continue
        git_url = m.group(1)
        if any(git_url.startswith(prefix) for prefix in allow_unpinned_url_prefixes):
            continue
        ref = _extract_ref(git_url)
        name_match = re.match(r"""^\s*["']?([\w.-]+)""", requirement)
        name = name_match.group(1) if name_match else ""
        if ref is None:
            violations.append(_Violation("<no ref>", name, "<no ref>", git_url))
        elif not _FULL_SHA_RE.match(ref):
            violations.append(_Violation(ref, name, ref, git_url))
    violations.extend(_source_table_violations(data, allow_unpinned_url_prefixes))
    return violations


def _is_requirements_file(path: Path) -> bool:
    """A pip requirements file (``requirements*.txt``, ``*.in``, ``constraints*.txt``) rather than TOML; a file with
    another suffix is TOML when its name says so, else it is sniffed: a ``[table]`` header or ``key = value`` line
    means TOML."""
    suffix = path.suffix.lower()
    if suffix == ".toml":
        return False
    if suffix in (".txt", ".in"):
        return True
    try:
        text = read_source(path)
    except SourceReadError as exc:
        logger.warning("substituted a fallback for %s: %s", type(exc).__name__, exc)
        logger.debug("could not read file, not a requirements file: %s", type(exc).__name__)
        return False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        return not re.match(r"^(\[.*\]|[\w.\"'-]+\s*=[^=])", stripped)
    return False


#: The options of a requirements file that name a requirement or another file, each with the short form of its kind.
_OPTIONS = {"-e": "-e", "--editable": "-e", "-r": "-r", "--requirement": "-r", "-c": "-r", "--constraint": "-r"}


def _option(line: str) -> "tuple[str, str]":
    """``("-e", target)`` or ``("-r", file)`` for such a line, however pip lets it be written (``-rfile``, ``--editable=url``); ``("", line)`` for any other."""
    if not line.startswith("-"):
        return "", line
    first, *rest = shell_tokens(line)
    name, value = (first.partition("=")[0], first.partition("=")[2]) if first.startswith("--") else (first[:2], first[2:])
    if name not in _OPTIONS:
        return "", line
    return _OPTIONS[name], value or " ".join(rest[:1])


def _expanded(name: str) -> str:
    """*name* with each ``${NAME}`` that the environment sets replaced, as pip does it in a requirements file."""
    return re.sub(r"\$\{([A-Z0-9_]+)\}", lambda m: environment_value(m.group(1)) or m.group(0), name)


def _named(requirement: str) -> str:
    """A bare URL (``git+https://...@sha#egg=name``) as ``name @ URL``, with the name of the fragment or else of the repository."""
    if not requirement.lower().startswith("git+"):
        return requirement
    egg = re.search(r"[#&]egg=([\w.-]+)", requirement)
    return f"{egg.group(1) if egg else _repository_name(requirement) or '_'} @ {requirement}"


def _repository_name(url: str) -> str:
    """``m`` of ``git+https://host/o/m.git@ref#egg=x`` and of ``https://host/o/m?branch=main#sha``."""
    url = re.split(r"[\s#?]", url, maxsplit=1)[0]
    ref = _extract_ref(url)
    last = re.split(r"[/:]", (url if ref is None else url[: -len(ref) - 1]).rstrip("/"))[-1]
    return last[:-4] if last.endswith(".git") else last


def _requirement_lines(path: Path, seen: set[Path]) -> list[str]:
    """Every requirement line of a pip requirements file with comments stripped, backslash continuations joined and
    ``-r``/``-c`` includes followed (relative to the including file, each file once)."""
    resolved = path.resolve()
    if resolved in seen:
        return []
    seen.add(resolved)
    text = read_source(path)
    out: list[str] = []
    for raw in re.sub(r"\\r?\n", " ", text).splitlines():
        # A comment starts at a '#' that begins the line or follows whitespace; a URL fragment ('.git#egg=') stays.
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        if not line:
            continue
        kind, value = _option(line)
        if kind == "-r":
            out.extend(_requirement_lines(path.parent / _expanded(value), seen))
        else:
            out.append(_named(value))
    return out


class PyprojectParseError(SourceParseError):
    """The pyproject file is not valid TOML."""


def _load_toml(path: Path) -> dict[str, Any]:
    from ._toml_compat import tomllib

    text = read_source(path)
    try:
        data: dict[str, Any] = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise PyprojectParseError(path, f"not valid TOML: {exc}", getattr(exc, "lineno", None)) from exc
    return data


def _strings(node: object, in_array: bool = False) -> Iterator[str]:
    """Every string anywhere in a parsed TOML document, in document order: dependency arrays of any shape and
    location (``[project]``, optional dependencies, dependency groups, build requires, tool tables). In an array a
    bare URL and ``-e URL`` (pdm, tox) are requirements too."""
    if isinstance(node, str):
        kind, value = _option(node.strip()) if in_array else ("", node)
        yield _named(value if kind == "-e" else node.strip()) if in_array else node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value, in_array=True)


def _git_sources(node: "dict[str, Any]", of_dependencies: bool = False) -> "Iterator[tuple[str, dict[str, Any]]]":
    """``(name, table)`` of each dependency that a table with a ``git`` key describes: in ``[tool.uv.sources]`` and in every
    ``...dependencies`` table (poetry, pixi), whatever group, feature or target that stands in."""
    for key, value in node.items():
        for entry in value if isinstance(value, list) else [value]:
            if not isinstance(entry, dict):
                continue
            if of_dependencies and "git" in entry:
                yield key, entry
            else:
                yield from _git_sources(entry, of_dependencies=key == "sources" or key.endswith("dependencies"))


def _source_table_violations(data: dict[str, Any], allow_unpinned_url_prefixes: Sequence[str]) -> list[_Violation]:
    """Git sources declared as tables, ``foo = { git = "...", branch/tag/rev = "..." }``. Only a full-SHA ``rev`` pins;
    ``branch``/``tag`` or nothing is reported as ``name: branch=main``."""
    out: list[_Violation] = []
    for name, entry in _git_sources(data):
        url = str(entry["git"])
        if any(url.startswith(prefix) or f"git+{url}".startswith(prefix) for prefix in allow_unpinned_url_prefixes):
            continue
        rev = entry.get("rev")
        if isinstance(rev, str) and _FULL_SHA_RE.match(rev):
            continue
        how = next((f"{key}={entry[key]}" for key in ("rev", "branch", "tag") if key in entry), "<no ref>")
        out.append(_Violation(f"{name}: {how}", str(name), how, url))
    return out


def assert_all_git_dependencies_pinned(
    pyproject_path: Path,
    *,
    allow_unpinned_url_prefixes: Sequence[str] = (),
) -> None:
    """Fail if any git-URL dependency in ``pyproject_path`` isn't pinned to
    a full 40-hex-character commit SHA. Call this directly as the body of
    a ``test_*`` function -- no baseline/refresh mechanism, unlike the
    code-audit/LOC-budget helpers in this package, since an unpinned
    THIRD-PARTY git dependency is unconditionally wrong (there's no
    legitimate "grandfathered" case for a reproducibility guarantee).

    Args:
        pyproject_path: The ``pyproject.toml`` to scan.
        allow_unpinned_url_prefixes: First-party git-URL prefixes exempt from
            the pin requirement -- see
            :func:`find_unpinned_git_dependencies` for when that is
            defensible and what has to hold instead (a committed lockfile).
    """
    import pytest

    try:
        found = _find_violations(pyproject_path, allow_unpinned_url_prefixes=allow_unpinned_url_prefixes)
    except (PyprojectParseError, SourceReadError) as exc:
        pytest.fail(f"{exc}\nNo git dependency in it could be checked; Fix the file.")
    if found:
        text = read_source(pyproject_path)
        shown = []
        for v in found:
            line = _line_of(text, v.needle)
            where = f"{pyproject_path.name}:{line}" if line else pyproject_path.name
            shown.append(f"{v.name}: {v.how} ({where})" if v.name else f"{v.legacy} ({where})")
        pytest.fail(
            f"{len(found)} git-URL dependenc{'y is' if len(found) == 1 else 'ies are'} "
            f"not pinned to a full commit SHA in {pyproject_path.name} -- a fresh install can silently "
            f"resolve to a different commit than the one actually developed/tested against:\n  " + "\n  ".join(shown)
        )


def _line_of(text: str, needle: str) -> int:
    """1-based line of the first line of *text* containing *needle*; 0 when none does."""
    for number, line in enumerate(text.splitlines(), 1):
        if needle and needle in line:
            return number
    return 0


# ---------------------------------------------------------------------------------------------------------------------
# Pins that agree, and an installed copy that includes the pin.
#
# A full SHA on every line (above) is necessary and not sufficient. Two further failures were measured on 2026-09-11:
# mlframe carried 16 pyutilz pins across 9 workflow files naming two different commits, and realtime_applications'
# requirements.txt and pyproject.toml named two different commits for one project -- a bump that misses a line leaves
# CI testing a different commit from the one it claims. And the editable pyutilz checkout on the development machine
# was 8 commits behind master, so baselines refreshed that day were built with scanners no pin used.
# ---------------------------------------------------------------------------------------------------------------------

_SHA40 = r"([0-9a-fA-F]{40})(?![0-9a-fA-F])"


def _pin_patterns(name: str) -> list[re.Pattern[str]]:
    # The name must start where a name starts: `notpyutilz.git@<sha>` is not a pin of `pyutilz`.
    n = r"(?<![\w.-])" + re.escape(name)
    words = r"(?<![\w.-])" + "[-_.]".join(map(re.escape, re.split(r"[-_.]+", name)))
    folder = rf"['\"]?(?:[^\s'\"]*/)?{re.escape(name)}/?['\"]?"
    checkout = rf"checkout\s+(?:-\S+\s+)*['\"]?{_SHA40}"
    asked = r"(?:\?[^#\s\"']*)?"  # uv writes what was asked for between the URL and the commit: `.git?branch=master#<sha>`
    return [
        re.compile(rf"{n}\.git{asked}[@#]{_SHA40}"),
        re.compile(rf"://[^\s\"'?#]*/{re.escape(name)}{asked}[@#]{_SHA40}"),
        re.compile(rf"(?i){words}[-_](?:ref|rev|sha|commit)\s*[:=]\s*['\"]?{_SHA40}"),
        re.compile(rf"\bgit\s+-C\s+{folder}\s+{checkout}"),
        re.compile(rf"\bcd\s+{folder}\s*(?:&&|;)\s*git\s+{checkout}"),
    ]


#: Lock files in TOML. Every other lock is read line by line only.
_TOML_LOCKS = frozenset({"uv.lock", "poetry.lock", "pdm.lock"})


def _commit_of(source: "dict[str, Any]") -> Optional[str]:
    """The commit that a table names: ``rev`` of a source, or what uv (behind the ``#`` of the URL), poetry, pdm or a ``pylock.toml`` resolved it to."""
    resolved = (source.get(key) for key in ("rev", "resolved_reference", "revision", "commit-id"))
    return next((str(value) for value in (*resolved, str(source.get("git", "")).rpartition("#")[2]) if _FULL_SHA_RE.match(str(value))), None)


def _locked_from_git(data: "dict[str, Any]") -> "Iterator[tuple[str, dict[str, Any]]]":
    """``(name, table with its commit)`` of each package that a lock file takes from git."""
    for package in (entry for key in ("package", "packages") for entry in data.get(key) or () if isinstance(entry, dict)):
        for source in (package.get("source"), package.get("vcs"), package):
            if isinstance(source, dict) and ("git" in source or source.get("type") == "git"):
                yield str(package.get("name")), source


def _table_pins(path: Path, name: str) -> "tuple[set[str], str]":
    """The commits that the tables of a TOML file give for *name*, and what is wrong with the file ("" when all of them could be read)."""
    if path.suffix.lower() != ".toml" and path.name not in _TOML_LOCKS:
        return set(), ""
    try:
        data = _load_toml(path)
    except PyprojectParseError as exc:
        return set(), exc.message
    wanted = normalize_distribution_name(name)

    def is_it(key: str, source: "dict[str, Any]") -> bool:
        return wanted in (normalize_distribution_name(key), normalize_distribution_name(_repository_name(str(source.get("git") or source.get("url") or ""))))

    asked = [_commit_of(source) for key, source in _git_sources(data) if is_it(key, source)]
    locked = [_commit_of(source) for key, source in _locked_from_git(data) if is_it(key, source)]
    return {commit.lower() for commit in (*asked, *locked) if commit}, f"{name} comes from git, and this check finds no commit there" if None in locked else ""


def _step_pins(lines: Sequence[str], name: str) -> Iterator[tuple[int, str]]:
    """``(line, commit)`` of each ``ref:`` beside a ``repository: <owner>/<name>``, the two inputs of ``actions/checkout``."""
    repository = re.compile(rf"\brepository:\s*['\"]?[\w.-]+/{re.escape(name)}['\"]?\s*(?:\s#.*)?$")
    for index in (index for index, line in enumerate(lines) if repository.search(line)):
        for at, key in same_mapping(lines, index):
            if key["key"] == "ref" and _FULL_SHA_RE.match(key["value"]):
                yield at + 1, key["value"].lower()


def pinned_shas(files: Sequence[Path], name: str, *, root: Path | None = None, unreadable: Optional[list[str]] = None) -> dict[str, list[str]]:
    """``{sha: ["file:line", ...]}`` for every pin of *name*, a repository or a distribution, in *files*:

    * a URL ``<name>.git@<sha>`` or ``<name>.git#<sha>``, also without ``.git`` and with uv's ``?branch=...`` before the commit;
    * ``rev = "<sha>"`` of a uv, poetry or pixi source, and the commit in ``uv.lock``, ``poetry.lock``, ``pdm.lock`` and ``pylock.toml``;
    * ``<name>-ref: <sha>`` (an action input) and a variable such as ``<NAME>_REF`` or ``<NAME>_SHA``;
    * ``git -C <name> checkout <sha>``, ``cd <name> && git checkout <sha>``, and ``ref:`` beside ``repository: <owner>/<name>``.

    ``uses: <owner>/<name>/...@<sha>`` is no pin of the package. SHAs are lower-cased so one commit in two spellings is one
    pin. A file that cannot be read, or a lock that takes *name* from git without a commit, is appended to *unreadable*
    (``path: why``) when given; it is never silently treated as holding no pins by the assert."""
    found: dict[str, list[str]] = {}
    patterns = _pin_patterns(name)
    for path in files:
        rel = relative_posix(path, root) if root is not None else Path(path).as_posix()
        try:
            text = read_source(path)
        except SourceReadError as exc:
            if unreadable is not None:
                unreadable.append(f"{rel}: {exc.message}")
            continue
        lines = text.splitlines()
        pins = [(number, sha.lower()) for number, line in enumerate(lines, 1) for pattern in patterns for sha in pattern.findall(line)]
        commits, gap = _table_pins(Path(path), name)
        if gap and unreadable is not None:
            unreadable.append(f"{rel}: {gap}")
        others = [(number, sha) for number, line in enumerate(lines, 1) for sha in commits if sha in line.lower()]
        others += _step_pins(lines, name) if Path(path).suffix in (".yml", ".yaml") else []
        for number, sha in sorted([*pins, *(set(others) - set(pins))]):
            found.setdefault(sha, []).append(f"{rel}:{number}")
    return found


def assert_pins_agree(files: Sequence[Path], name: str, *, root: Path | None = None, min_pins: int = 1) -> str:
    """Fail unless every pin of *name* in *files* names one commit, every file could be read, and at least *min_pins*
    were found; return the commit ("" when *min_pins* is 0 and there are none)."""
    import pytest

    unreadable: list[str] = []
    found = pinned_shas(list(files), name, root=root, unreadable=unreadable)
    if unreadable:
        pytest.fail(f"{len(unreadable)} file(s) could not be read, so their pins of {name} are unknown -- Fix them:\n  " + "\n  ".join(unreadable))
    total = sum(len(v) for v in found.values())
    if total < min_pins:
        pytest.fail(f"found {total} pin(s) of {name}, expected at least {min_pins} -- Check the file list and the pin spellings")
    if not found:
        return ""
    if len(found) > 1:
        detail = "\n".join(f"  {sha[:12]}: {', '.join(where)}" for sha, where in sorted(found.items(), key=lambda kv: -len(kv[1])))
        pytest.fail(f"{name} is pinned to {len(found)} different commits; Update every pin to one commit:\n{detail}")
    return next(iter(found))


def _git(args: list[str], cwd: Path):
    """Run git in *cwd* and nowhere else, through the ``_core`` runner.

    A pre-commit hook runs with GIT_DIR and GIT_INDEX_FILE exported for the repository being committed, and git obeys
    them over its working directory: inside a hook, ``rev-parse HEAD`` in the dependency's checkout answered with the
    committing repository's HEAD, and the pin check failed every commit. ``run_git`` drops those variables for every
    caller now. Output is decoded as UTF-8 (never the locale codec).
    """
    import subprocess

    from ._core.git import git_text, run_git

    proc = run_git(cwd, *args, timeout=60)
    return subprocess.CompletedProcess(proc.args, proc.returncode, git_text(proc.stdout), git_text(proc.stderr))


_INSTALL_DIRS = frozenset({"site-packages", "dist-packages"})


def _checkout_root(path: Path) -> Path | None:
    """The git checkout that OWNS *path*, or None.

    Climbing to the nearest ``.git`` is not enough: a package installed into ``repo/.venv/.../site-packages`` sits under
    the CONSUMING repository's ``.git``, and reading that repository's HEAD as the dependency's was wrong. So the climb
    stops at an install directory, and the checkout found must track the file.
    """
    for parent in [path, *path.parents]:
        if parent.name in _INSTALL_DIRS:
            return None
        if (parent / ".git").exists():
            probe = path if path.is_file() else next((c for c in sorted(path.glob("*.py"))), path)
            if _git(["ls-files", "--error-unmatch", "--", relative_posix(probe, parent)], parent).returncode != 0:
                return None
            return parent
    return None


def _direct_url_commit(dist: str) -> str | None:
    import json
    from importlib import metadata

    try:
        raw = metadata.distribution(dist).read_text("direct_url.json")
    except metadata.PackageNotFoundError as exc:
        logger.debug("distribution not installed, no direct_url: %s", type(exc).__name__)
        return None
    if not raw:
        return None
    commit = json.loads(raw).get("vcs_info", {}).get("commit_id")
    return commit if isinstance(commit, str) else None


def installed_pin_problem(package: str, pinned_sha: str, *, dist: str | None = None) -> tuple[str | None, str | None]:
    """``(problem, skip_reason)`` for the installed *package* against *pinned_sha*.

    An editable checkout must contain the pinned commit as an ancestor of its HEAD. A git install records the commit
    it came from in ``direct_url.json``, which must equal the pin. A copy installed from a plain directory, as CI does
    after cloning at the pin, records neither: that is a reason to skip, not a problem.
    """
    import importlib

    module = importlib.import_module(package)
    location = Path(module.__file__ or "").resolve()
    root = _checkout_root(location.parent)
    if root is not None:
        head = _git(["rev-parse", "HEAD"], root).stdout.strip()
        if _git(["cat-file", "-e", f"{pinned_sha}^{{commit}}"], root).returncode != 0:
            return f"{package} is an editable checkout at {display_root(root)} ({head[:12]}) without the pinned commit {pinned_sha[:12]}; Fetch and update it", None
        if _git(["merge-base", "--is-ancestor", pinned_sha, "HEAD"], root).returncode != 0:
            return (
                f"{package} at {display_root(root)} is at {head[:12]}, which does not include the pinned commit {pinned_sha[:12]}; Update the checkout to the pin or past it",
                None,
            )
        return None, None
    commit = _direct_url_commit(dist or package)
    if commit is None:
        return None, f"{package} is installed from a plain directory ({location.parent}); it records no commit to compare with the pin"
    if commit.lower() != pinned_sha.lower():
        return f"{package} was installed from commit {commit[:12]}, but the pin is {pinned_sha[:12]}; Reinstall it at the pin", None
    return None, None


def assert_installed_includes_pin(package: str, pinned_sha: str, *, dist: str | None = None) -> None:
    """Fail when the installed *package* does not include *pinned_sha*; skip, saying why, when it cannot tell."""
    import pytest

    problem, skip = installed_pin_problem(package, pinned_sha, dist=dist)
    if problem:
        pytest.fail(problem)
    if skip:
        pytest.skip(skip)
