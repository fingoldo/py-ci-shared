"""What the install commands of a CI job provide, read from the files of the repository without running anything.

``pyproject.toml`` projects with their extras, PEP 735 dependency groups, requirement files and the arguments of ``pip install`` and ``uv pip install``.
What cannot be read (a file named only at run time, a package that another tool installs) is recorded in :attr:`Provided.unresolved`, never left out.
What an installed package brings along by itself is not known, except for a project of this repository.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ._ci_markers import Version, and_markers, eval_marker
from ._core import Finding, SourceError, read_source
from ._core.shared_helpers import normalize_distribution_name as norm
from ._core.shared_helpers import shell_tokens
from ._core.source import resolve_cached
from ._core.documents import toml_of
from ._shell_words import is_known, shown, unknown, without_markers
from ._toml_compat import tomllib

logger = logging.getLogger(__name__)

RULE_UNPARSED = "unparsed-file"

_REQUIREMENT_OPTS = ("-r", "--requirement", "--requirements")
_EDITABLE_OPTS = ("-e", "--editable")
# pip / uv options that take a value (the value of most is not a requirement).
VALUED_OPTS = frozenset(
    {
        *_REQUIREMENT_OPTS, *_EDITABLE_OPTS, "--group", "--extra",
        "-c", "--constraint", "--constraints", "-b", "--build-constraint", "--build-constraints", "--override", "--overrides", "--excludes",
        "-i", "--index-url", "--extra-index-url", "-f", "--find-links", "-t", "--target", "--prefix", "--root", "--cert", "--client-cert",
        "--python", "-p", "-P", "--upgrade-package", "--upgrade-strategy", "--no-binary", "--only-binary", "--platform", "--python-version",
        "--implementation", "--abi", "--src", "--progress-bar", "--log", "--cache-dir", "--resolution", "--prerelease", "--prerelease-package",
        "--index-strategy", "--keyring-provider", "--exclude-newer", "--exclude-newer-package", "-C", "--config-settings", "--config-setting",
        "--config-settings-package", "--index", "--default-index", "--python-platform", "--trusted-host", "--allow-insecure-host", "--proxy",
        "--timeout", "--retries", "--resume-retries", "--report", "--root-user-action", "--exists-action", "--link-mode", "--fork-strategy",
        "--refresh-package", "--reinstall-package", "--no-build-isolation-package", "--no-build-package", "--no-binary-package",
        "--no-editable-package", "--no-sources-package", "--torch-backend", "--only-group", "--no-group", "--color", "--directory", "--project",
        "--config-file", "--use-feature", "--use-deprecated", "--python-preference",
    }
)  # fmt: skip
PEP508 = re.compile(r"^\s*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[(?P<extras>[^\]]*)\])?\s*(?P<rest>[^;]*)(?:;\s*(?P<marker>.*))?$")


# --------------------------------------------------------------------------------------------------------------------
# the repo: pyproject, requirement files, locks


def table(data: Any, *keys: str) -> dict[str, Any]:
    """The table that *keys* lead to in a TOML document, empty when there is none."""
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data if isinstance(data, dict) else {}


@dataclass
class Repo:
    root: Path
    problems: list[Finding] = field(default_factory=list)
    _toml: dict[Path, Optional[dict[str, Any]]] = field(default_factory=dict)
    _projects: dict[Path, dict[str, Path]] = field(default_factory=dict)  # by the folder that they are looked for from

    def rel(self, path: Path) -> str:
        try:
            return resolve_cached(path).relative_to(resolve_cached(self.root)).as_posix()
        except ValueError as exc:
            logger.debug("could not relate path to repo root, kept as given: %s", type(exc).__name__)
            return path.as_posix()

    def inside(self, path: Path) -> bool:
        try:
            resolve_cached(path).relative_to(resolve_cached(self.root))
            return True
        except ValueError as exc:
            logger.debug("could not relate path to repo root: %s", type(exc).__name__)
            return False

    def upwards(self, folder: Path) -> Iterator[Path]:
        """*folder* and the folders above it, up to the root of the repository."""
        for one in [folder, *folder.parents]:
            yield one
            if resolve_cached(one) == resolve_cached(self.root):
                return

    def unreadable(self, path: Path, exc: SourceError) -> None:
        self.problems.append(Finding(self.rel(path), (exc.line if exc.line is not None else 1), RULE_UNPARSED, f"{exc.kind}: {exc.message}"))

    def toml(self, path: Path) -> Optional[dict[str, Any]]:
        if path not in self._toml:
            data: Optional[dict[str, Any]] = None
            if path.is_file():
                try:
                    data = toml_of(read_source(path))
                except SourceError as exc:
                    self.unreadable(path, exc)
                except tomllib.TOMLDecodeError as exc:
                    self.problems.append(Finding(self.rel(path), getattr(exc, "lineno", 1) or 1, RULE_UNPARSED, f"unparsable: {exc}"))
            self._toml[path] = data
        return self._toml[path]

    def pyproject(self, directory: Path) -> dict[str, Any]:
        """The ``pyproject.toml`` of *directory*, empty when there is none."""
        return self.toml(directory / "pyproject.toml") or {}

    def project_name(self, directory: Path) -> str:
        """The normalised name of the project in *directory*, "" when it holds none."""
        name = table(self.pyproject(directory), "project").get("name")
        return norm(name) if isinstance(name, str) else ""

    def project_dir(self, cwd: Path) -> Optional[Path]:
        """The nearest folder at or above *cwd* that holds a project or a uv workspace."""
        if not self.inside(cwd):
            return None
        return next((d for d in self.upwards(cwd) if self.project_name(d) or table(self.pyproject(d), "tool", "uv", "workspace")), None)

    def members(self, directory: Path) -> list[Path]:
        """The projects of the uv workspace that *directory* is the root of."""
        workspace = table(self.pyproject(directory), "tool", "uv", "workspace")
        found: list[Path] = []
        for key in ("members", "exclude"):
            patterns = [pattern for pattern in workspace.get(key) or [] if isinstance(pattern, str)]
            hits = [path for pattern in patterns for path in sorted(directory.glob(pattern.strip("/") or "."))]
            found = [path for path in hits if self.project_name(path)] if key == "members" else [path for path in found if path not in hits]
        return found

    @functools.cached_property
    def scripts(self) -> dict[str, str]:
        """The console scripts of the projects of this repository, each with the module that it imports."""
        found: dict[str, str] = {}
        for directory in [self.root, *self.members(self.root)]:
            for key in ("scripts", "gui-scripts"):
                entries = table(self.pyproject(directory), "project", key)
                found.update({name.lower(): target.partition(":")[0].strip() for name, target in entries.items() if isinstance(target, str)})
        return found

    def project_named(self, name: str, cwd: Path) -> Optional[Path]:
        """The folder of the project of this repository called *name*: at or above *cwd*, the root, or a member of the root's workspace."""
        if cwd not in self._projects:
            known = self._projects[cwd] = {}
            for directory in [*(self.upwards(cwd) if self.inside(cwd) else ()), self.root, *self.members(self.root)]:
                known.setdefault(self.project_name(directory), directory)
        return self._projects[cwd].get(norm(name))

    def lock_names(self, cwd: Path) -> Optional[set[str]]:
        """Package names in the nearest ``uv.lock`` at or above *cwd* (within the repo), or None."""
        for d in self.upwards(cwd) if self.inside(cwd) else ():
            data = self.toml(d / "uv.lock")
            if data is not None:
                return {norm(p.get("name", "")) for p in data.get("package", []) if isinstance(p, dict) and p.get("name")}
        return None


Packages = dict[str, "list[Optional[str]]"]


@dataclass
class Provided:
    """What a job's install commands have provided so far."""

    dists: Packages = field(default_factory=dict)  # normalised dist -> its markers (None = unconditional)
    synced: Packages = field(default_factory=dict)  # what uv put into the environment of the project: an exact sync replaces it
    locked: set[str] = field(default_factory=set)  # every name of the lock that uv installed from
    projects: set[str] = field(default_factory=set)  # projects of this repository whose own dependencies were asked for
    unresolved: list[str] = field(default_factory=list)  # install forms this check cannot read
    doubts: list[str] = field(default_factory=list)  # forms that it reads, but that may leave out a package which is there all the same
    notes: list[str] = field(default_factory=list)
    reading: set[str] = field(default_factory=set)  # files and projects being read, so that one naming itself stops

    def add(self, name: str, marker: Optional[str] = None) -> None:
        self.dists.setdefault(norm(name), []).append(marker)

    def remove(self, name: str) -> None:
        self.dists.pop(norm(name), None)
        self.synced.pop(norm(name), None)

    def copy(self) -> Provided:
        dists, synced = ({name: list(markers) for name, markers in packages.items()} for packages in (self.dists, self.synced))
        return Provided(dists, synced, set(self.locked), set(self.projects), list(self.unresolved), list(self.doubts), list(self.notes))

    def available(self, python: Version, system: Optional[str] = None) -> set[str]:
        """The distributions that are there on that Python and system."""
        return {
            name
            for packages in (self.dists, self.synced)
            for name, markers in packages.items()
            if any(marker is None or eval_marker(marker, python, system) is not False for marker in markers)
        }


# --------------------------------------------------------------------------------------------------------------------
# requirements


@functools.lru_cache(maxsize=4096)
def split_requirement(spec: str) -> Optional[tuple[str, tuple[str, ...], Optional[str]]]:
    """``(name, extras, marker)`` of a PEP 508 line, a ``name @ url`` line or a ``git+...#egg=name`` URL; None when not one."""
    spec = spec.strip()
    marker: Optional[str] = None
    if " @ " in spec or re.match(r"^[A-Za-z0-9._-]+(\[[^\]]*\])?\s*@\s*\S", spec):
        head, _, tail = spec.partition("@")
        if ";" in tail:
            marker = tail.split(";", 1)[1].strip()
        m = PEP508.match(head)
        return (m.group("name"), tuple(split_extras(m.group("extras"))), marker) if m else None
    if re.match(r"^(git|hg|svn|bzr)\+|^https?://", spec):
        egg = re.search(r"[#&]egg=([A-Za-z0-9._-]+)(?:\[([^\]]*)\])?", spec)
        return (egg.group(1), tuple(split_extras(egg.group(2))), None) if egg else None
    m = PEP508.match(spec)
    if not m or not re.fullmatch(r"(?:[<>=!~]=?[^,]*(?:,|$)\s*)*|\(.*\)|", (m.group("rest") or "").strip()):
        return None
    return m.group("name"), tuple(split_extras(m.group("extras"))), m.group("marker")


def split_extras(text: Optional[str]) -> list[str]:
    return [e.strip() for e in (text or "").split(",") if e.strip()]


def show_arg(spec: str) -> str:
    return repr(shown(spec))


def _options(args: Sequence[str]) -> Iterator[tuple[str, Optional[str]]]:
    """``(option, value)`` pairs of pip and uv arguments, the value None for a flag; a positional is ``("", argument)``.

    ``--name=value``, ``-rFILE`` and a flag in front of a glued option (``-qr FILE``, ``-Ue .``) are split as pip does it."""
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        if arg == "--":
            yield from (("", one) for one in rest)
            return
        if not arg.startswith("-") or arg == "-":
            yield "", arg
        elif arg.startswith("--"):
            name, given, value = arg.partition("=")
            yield name, (value if given else (rest.pop(0) if rest else "") if name in VALUED_OPTS else None)
        else:
            for at, letter in enumerate(arg[1:], 2):
                if f"-{letter}" in VALUED_OPTS:
                    yield f"-{letter}", arg[at:].strip() or (rest.pop(0) if rest else "")
                    break
                yield f"-{letter}", None


# --------------------------------------------------------------------------------------------------------------------
# projects and dependency groups


def add_project(
    repo: Repo,
    directory: Path,
    extras: Sequence[str],
    provided: Provided,
    *,
    marker: Optional[str] = None,
    deps: bool = True,
    itself: bool = True,
) -> bool:
    """Add a local project, its dependencies and the named extras; False when *directory* has no readable ``[project]`` table.

    ``dynamic = ["dependencies"]`` (or ``"optional-dependencies"``) is read from ``[tool.setuptools.dynamic]``'s
    ``file =`` lists; a dynamic table this cannot read is recorded as unresolved, never as "no dependencies".
    Without *deps* (``--no-deps``) only the project is there, without *itself* only what it needs."""
    own = repo.project_name(directory)
    if not own:
        return False
    if itself:
        provided.add(own, marker)
    data = repo.pyproject(directory)
    project = table(data, "project")
    dynamic = project.get("dynamic") or []
    if not deps:
        if project.get("dependencies") or "dependencies" in dynamic or extras:
            provided.doubts.append(f"--no-deps leaves out what {own!r} needs")
        return True
    provided.projects.add(own)
    tables = table(data, "tool", "setuptools", "dynamic")
    if "dependencies" in dynamic:
        _dynamic_files(repo, directory, tables.get("dependencies"), "dependencies", provided)
    lines = list(project.get("dependencies") or [])
    if "optional-dependencies" in dynamic:
        optional = {norm(str(name)): spec for name, spec in table(tables, "optional-dependencies").items()}
        for extra in dict.fromkeys(extras):
            _dynamic_files(repo, directory, optional.get(norm(extra)), f"optional-dependencies[{extra}]", provided)
    else:
        lines += _extra_lines(own, table(project, "optional-dependencies"), extras, provided)
    for line in lines:
        parts = split_requirement(line)
        if parts is not None and norm(parts[0]) != own:
            add_named(repo, parts[0], parts[1], and_markers(marker, parts[2]), directory, provided)
    return True


def add_named(repo: Repo, name: str, extras: Sequence[str], marker: Optional[str], cwd: Path, provided: Provided, *, deps: bool = True) -> None:
    """Add a distribution by its name: with everything that it needs when it is a project of this repository."""
    directory = repo.project_named(name, cwd)
    key = f"project {directory}"
    if directory is None or key in provided.reading:
        provided.add(name, marker)
        return
    provided.reading.add(key)
    add_project(repo, directory, extras, provided, marker=marker, deps=deps)
    provided.reading.discard(key)


def _extra_lines(own: str, optional: Mapping[str, Any], extras: Sequence[str], provided: Provided) -> list[str]:
    """Every requirement line of *extras* and of the extras they name through ``own[other]`` self-references."""
    declared = {norm(str(name)): lines for name, lines in optional.items()}
    wanted = list(dict.fromkeys(extras))
    seen: set[str] = set()
    lines: list[str] = []
    while wanted:
        extra = wanted.pop()
        if norm(extra) in seen:
            continue
        seen.add(norm(extra))
        if norm(extra) not in declared:
            provided.notes.append(f"{own} has no extra {extra!r}")  # pip warns and continues
            continue
        for line in declared[norm(extra)]:
            parts = split_requirement(line)
            if parts is not None and norm(parts[0]) == own:
                wanted.extend(parts[1])
            else:
                lines.append(line)
    return lines


def _dynamic_files(repo: Repo, directory: Path, spec: Any, what: str, provided: Provided) -> None:
    """Read a ``[tool.setuptools.dynamic]`` entry's ``file =`` requirement files; anything else is unresolved."""
    files = spec.get("file") if isinstance(spec, dict) else None
    files = [files] if isinstance(files, str) else files
    if not isinstance(files, list) or not files or not all(isinstance(f, str) for f in files):
        provided.unresolved.append(f"{repo.rel(directory / 'pyproject.toml')}: {what} are dynamic, and not a [tool.setuptools.dynamic] file = list")
        return
    for name in files:
        key = str((directory / name).resolve())
        if key in provided.reading:
            continue
        provided.reading.add(key)
        try:
            Installer(repo, provided, directory).requirements(directory / name)
        finally:
            provided.reading.discard(key)


def extra_names(repo: Repo, directory: Path) -> list[str]:
    """Every extra that the project in *directory* declares, the dynamic ones too."""
    data = repo.pyproject(directory)
    tables = (table(data, "project", "optional-dependencies"), table(data, "tool", "setuptools", "dynamic", "optional-dependencies"))
    return list(dict.fromkeys(str(name) for table in tables for name in table))


def dependency_group(repo: Repo, pyproject: Path, group: str, provided: Provided, seen: Optional[set[str]] = None) -> None:
    groups = {norm(str(name)): entries for name, entries in table(repo.toml(pyproject), "dependency-groups").items()}
    seen = seen if seen is not None else set()
    if norm(group) in seen:
        return
    seen.add(norm(group))
    if norm(group) not in groups:
        provided.unresolved.append(f"--group {group}: no [dependency-groups].{group} in {repo.rel(pyproject)}")
        return
    for entry in groups[norm(group)]:
        if isinstance(entry, dict) and "include-group" in entry:
            dependency_group(repo, pyproject, entry["include-group"], provided, seen)
        elif isinstance(entry, str):
            parts = split_requirement(entry)
            if parts:
                add_named(repo, parts[0], parts[1], parts[2], pyproject.parent, provided)


# --------------------------------------------------------------------------------------------------------------------
# pip install

_URLISH = re.compile(r"^\w+\+|^https?://|^[A-Za-z0-9._-]+(\[[^\]]*\])?\s*@")
_ARCHIVES = (".whl", ".tar.gz", ".zip")
_WITH_EXTRAS = re.compile(r"(?P<path>.*?)(?:\[(?P<extras>[^\]]*)\])?")


class Installer:
    """Adds to *provided* what one install command installs. Paths on the command line are relative to *cwd*."""

    def __init__(self, repo: Repo, provided: Provided, cwd: Path) -> None:
        self.repo = repo
        self.provided = provided
        self.cwd = cwd
        self.deps = True
        self.extras: list[str] = []  # ``--extra`` of ``uv pip install -r pyproject.toml``
        self.all_extras = False

    def run(self, args: Sequence[str]) -> None:
        """The arguments behind ``pip install``."""
        options = list(_options(args))
        names = {name for name, _ in options}
        if names & {"--dry-run", "--help", "-h"}:
            return
        self.deps = "--no-deps" not in names
        self.extras = [value for name, value in options if name == "--extra" and value]
        self.all_extras = "--all-extras" in names
        for name, value in options:
            if value is not None:
                self.option(name, value, self.cwd, 0)

    def option(self, name: str, value: str, base: Path, depth: int) -> None:
        """One install option: *base* is what ``-r``/``-e`` paths are relative to (the requirements file's directory inside one)."""
        if name in (*_EDITABLE_OPTS, ""):
            self.target(value, base)
        elif name in (*_REQUIREMENT_OPTS, "--group") and not is_known(value):
            self.provided.unresolved.append(f"{name} {show_arg(value)}: a file named only at run time")
        elif name in _REQUIREMENT_OPTS:
            self.requirements(base / value, depth + 1)
        elif name == "--group":
            file_part, _, group = value.rpartition(":")
            dependency_group(self.repo, (self.cwd / file_part) if file_part else self.cwd / "pyproject.toml", group, self.provided)

    def requirements(self, path: Path, depth: int = 0) -> None:
        """The lines of a requirements file, or what a ``pyproject.toml`` or ``pylock.toml`` given as one asks for."""
        if depth > 10:
            return
        if not path.is_file():
            self.provided.unresolved.append(f"-r {self.repo.rel(path)}: no such file in the repo")
            return
        if path.suffix in (".toml", ".py", ".cfg"):
            self._metadata(path)
            return
        try:
            text = read_source(path)
        except SourceError as exc:
            self.repo.unreadable(path, exc)
            return
        for raw in re.sub(r"\\\r?\n", " ", text).splitlines():
            line = re.sub(r"\$\{(\w+)\}", lambda m: unknown(f"${m.group(1)}"), re.sub(r"(^|\s)#.*$", "", raw)).strip()
            if line.startswith("-"):
                for name, value in _options(shell_tokens(line)):
                    if value is not None:
                        self.option(name, value, path.parent, depth)
            elif line:
                self.target(re.split(r"\s+--?[a-z]", line, maxsplit=1)[0], path.parent)  # name==1.0 --hash=sha256:...

    def _metadata(self, path: Path) -> None:
        if path.name.startswith("pylock."):
            for package in (self.repo.toml(path) or {}).get("packages") or []:
                self.provided.add(str(package.get("name")), package.get("marker"))
            return
        extras = extra_names(self.repo, path.parent) if self.all_extras else self.extras
        if path.name != "pyproject.toml" or not add_project(self.repo, path.parent, extras, self.provided, deps=self.deps, itself=False):
            self.provided.unresolved.append(f"-r {self.repo.rel(path)}: no [project] table to read")

    def target(self, spec: str, base: Path) -> None:
        """One requirement argument: a name, a URL, ``name @ url``, a local path (with extras) or a wheel."""
        spec = spec.strip()
        if not spec:
            return
        if not is_known(spec):
            self._partly_known(spec, base)
            return
        path_part, marker = spec, None
        if ";" in spec and not _URLISH.match(spec):
            path_part, marker = (s.strip() for s in spec.split(";", 1))
        is_path = path_part.startswith((".", "/", "~", "file:")) or (bool(re.search(r"[\\/]", path_part)) and not _URLISH.match(path_part))
        if is_path or path_part.endswith(_ARCHIVES) or (path_part.endswith("]") and path_part.partition("[")[0].endswith(_ARCHIVES)):
            self._path(path_part, marker, base)
            return
        parts = split_requirement(spec)
        if parts is None:
            self.provided.unresolved.append(f"install argument {spec!r} is not a requirement this check can read")
            return
        self._named(parts[0], parts[1], parts[2])

    def _named(self, name: str, extras: Sequence[str], marker: Optional[str]) -> None:
        add_named(self.repo, name, extras, marker, self.cwd, self.provided, deps=self.deps)

    def _partly_known(self, spec: str, base: Path) -> None:
        """A target holding a value of the running job. What can still be read is ``name==${VERSION}`` (the name),
        ``${{ runner.temp }}/pyutilz[x]`` (a path outside the checkout, named by its last component) and
        ``.[all,${EXTRA}]`` (the known extras); an unknown extra of this repository's project is unresolved."""
        head = spec.split("\x00", 1)[0]
        named = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[([^\]]*)\])?\s*(?:[<>=!~]=?|@|;)", head)
        if named:
            self._named(named.group(1), split_extras(named.group(2)), None)
            return
        outside = re.match(r"^/?(?:.*/)?(?P<name>[A-Za-z0-9._-]+)/?(?:\[[^\]]*\])?$", re.split(r"\x00[^\x00]*\x00", spec)[-1])
        if outside and "/" in spec.rpartition("\x00")[2] and "[" not in head:
            self.provided.add(outside.group("name"))
            self.provided.notes.append(f"{show_arg(spec)}: a path outside the checkout, read as distribution {outside.group('name')!r}")
            return
        asked = head.partition("[")[0].strip()
        if "[" not in head or asked.endswith(_ARCHIVES) or (base / asked).is_dir() or self.repo.project_named(asked, self.cwd) is not None:
            self.provided.unresolved.append(f"install argument {show_arg(spec)} depends on a value only known at run time")
        if "[" in head:
            self.target(without_markers(spec), base)

    def _path(self, path_part: str, marker: Optional[str], base: Path) -> None:
        m = _WITH_EXTRAS.fullmatch(path_part)
        raw_path = (m["path"] if m else path_part).replace("file:", "")
        extras = split_extras(m["extras"] if m else None)
        name = re.split(r"[\\/]", raw_path.rstrip("/\\"))[-1]
        if name.endswith(_ARCHIVES) or "*" in name:
            self._archive(re.split(r"[-*]", name)[0], raw_path, extras, marker, base)
            return
        directory = (base / raw_path).resolve()
        if self.repo.inside(directory) and directory.is_dir():
            if not add_project(self.repo, directory, extras, self.provided, marker=marker, deps=self.deps):
                self.provided.unresolved.append(f"install argument {path_part!r}: {self.repo.rel(directory) or '.'} has no [project] table to read")
            return
        name = directory.name or name
        self.provided.add(name, marker)
        self.provided.notes.append(f"{path_part}: a path outside the checkout, read as distribution {name!r}")

    def _archive(self, stem: str, raw_path: str, extras: Sequence[str], marker: Optional[str], base: Path) -> None:
        """A built distribution: by name when it is spelled out, else the project that is built where the file lies (``dist/*.whl``)."""
        if stem:
            self._named(stem, extras, marker)
            return
        folder = (base / raw_path).parent
        built = next((d for d in (folder, folder.parent, base) if self.repo.inside(d) and self.repo.project_name(d)), None)
        if built is None:
            self.provided.unresolved.append(f"install argument {raw_path!r}: a wheel of a project this check cannot find")
        else:
            add_project(self.repo, built, extras, self.provided, marker=marker, deps=self.deps)


def pip_uninstall(provided: Provided, args: Sequence[str]) -> None:
    for name, value in _options(args):
        parts = split_requirement(value) if value and not name else None
        if parts is not None:
            provided.remove(parts[0])


@functools.lru_cache(maxsize=1)
def installed_map() -> dict[str, tuple[str, ...]]:
    """Import name -> distributions, from the running interpreter's installed metadata; read again after a package was installed or removed."""
    return _installed_map(tuple((folder, _changed_at(folder)) for folder in sys.path))


def _changed_at(folder: str) -> int:
    try:
        return os.stat(folder or ".").st_mtime_ns
    except OSError:  # best-effort: a folder of sys.path that does not exist holds no package
        return 0


@functools.lru_cache(maxsize=1)
def _installed_map(_folders: "tuple[tuple[str, int], ...]") -> dict[str, tuple[str, ...]]:
    """:func:`installed_map` for one state of ``sys.path``: reading it takes seconds in a large environment."""
    from importlib import metadata

    getter = getattr(metadata, "packages_distributions", None)
    if getter is not None:
        return {k: tuple(norm(d) for d in v) for k, v in getter().items()}
    out: dict[str, set[str]] = {}
    for dist in metadata.distributions():
        name = dist.metadata["Name"]
        if not name:
            continue
        top = dist.read_text("top_level.txt") or ""
        tops = set(top.split()) or {str(f).split("/")[0].removesuffix(".py") for f in (dist.files or []) if "/" in str(f) or str(f).endswith(".py")}
        for t in tops:
            out.setdefault(t, set()).add(norm(name))
    return {k: tuple(sorted(v)) for k, v in out.items()}
