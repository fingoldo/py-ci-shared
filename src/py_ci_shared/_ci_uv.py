"""What ``uv sync``, ``uv run``, ``uv add`` and ``uv export`` make of the environment of a project.

As uv does it: a sync installs the project, the extras and the dependency groups that are asked for, and the default groups; ``uv sync`` takes everything
else away again, ``uv run`` only adds, and ``uv run --isolated`` starts from an empty environment. The lock file is not read for what a sync installs:
its names are kept apart in ``Provided.locked``, for a gate that counts every one of them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

from ._ci_commands import UvCall
from ._ci_install_parts import Installer, Provided, Repo, add_named, add_project, dependency_group, extra_names, split_requirement
from ._core.shared_helpers import normalize_distribution_name as norm
from ._core.source import read_bytes_cached
from ._shell_words import is_known

_NOTHING = ("--dry-run", "--check", "--script")


def working_directory(call: UvCall, cwd: Path) -> Path:
    """Where uv works for *call*: ``--directory`` moves it, and the command that it runs."""
    for value in call.values("--directory"):
        cwd = cwd / value
    return cwd


def sync(repo: Repo, provided: Provided, call: UvCall, cwd: Path, *, exact: bool) -> None:
    """Bring the project's environment to what *call* asks for; *exact* removes what an earlier sync put there."""
    if call.has(*_NOTHING):
        return
    folder = working_directory(call, cwd)
    for value in call.values("--project"):
        folder = folder / value
    known = is_known(folder.as_posix()) and all(is_known(value) for value in call.values("--package", "--extra", "--group", "--only-group"))
    targets = _targets(repo, call, folder) if known else []
    if not targets:
        provided.unresolved.append(f"`uv {call.sub}` of a project this check cannot find")
        return
    fresh = Provided()
    for directory in targets:
        _install(repo, fresh, call, directory)
    for name in call.values("--no-install-package"):
        fresh.remove(name)
    if exact:
        provided.synced = fresh.dists
    else:
        for name, markers in fresh.dists.items():
            provided.synced.setdefault(name, []).extend(markers)
    provided.projects |= fresh.projects
    provided.unresolved += fresh.unresolved
    provided.notes += fresh.notes
    lock(repo, provided, targets[0], f"uv {call.sub}")


def lock(repo: Repo, provided: Provided, cwd: Path, how: str) -> None:
    """Note every name of the ``uv.lock`` that *how* installs from, or that there is none."""
    names = repo.lock_names(cwd)
    if names is None:
        provided.doubts.append(f"`{how}` with no uv.lock in the repo")
        return
    provided.locked |= names
    provided.notes.append(f"`{how}`: every package in uv.lock counted as installed")


def _targets(repo: Repo, call: UvCall, folder: Path) -> list[Path]:
    """The projects that a sync in *folder* installs: the nearest one, the one that ``--package`` names, or each member of a workspace without a root."""
    named = [repo.project_named(name, folder) for name in call.values("--package")]
    if named:
        return [directory for directory in named if directory is not None]
    directory = repo.project_dir(folder)
    if directory is None:
        return []
    if call.has("--all-packages") or not repo.project_name(directory):
        return [*([directory] if repo.project_name(directory) else []), *repo.members(directory)]
    return [directory]


def _install(repo: Repo, provided: Provided, call: UvCall, directory: Path) -> None:
    only = [*call.values("--only-group"), *(["dev"] if call.has("--only-dev") else [])]
    if not only:
        left_out = {norm(name) for name in call.values("--no-extra")}
        extras = extra_names(repo, directory) if call.has("--all-extras") else call.values("--extra")
        kept = [name for name in extras if norm(name) not in left_out]
        add_project(repo, directory, kept, provided, itself=not call.has("--no-install-project", "--no-install-workspace"))
    settings = repo.pyproject(directory).get("tool")
    uv = settings.get("uv") if isinstance(settings, dict) else None
    uv = uv if isinstance(uv, dict) else {}
    declared = repo.pyproject(directory).get("dependency-groups")
    names = {norm(str(name)): str(name) for name in (declared if isinstance(declared, dict) else {})}
    old_dev = [line for line in uv.get("dev-dependencies") or [] if isinstance(line, str)]
    for group in _groups(call, uv, [*names, *(["dev"] if old_dev else [])], only):
        for line in old_dev if group == "dev" else ():
            parts = split_requirement(line)
            if parts is not None:
                add_named(repo, parts[0], parts[1], parts[2], directory, provided)
        if group in names or not (group == "dev" and old_dev):
            dependency_group(repo, directory / "pyproject.toml", names.get(group, group), provided)


def _groups(call: UvCall, settings: Mapping[str, Any], declared: Sequence[str], only: Sequence[str]) -> list[str]:
    """The dependency groups of a sync, normalised: the default ones and those of the command line, without those that it leaves out."""
    default = settings.get("default-groups", ["dev"])
    chosen = [str(name) for name in default if norm(str(name)) in declared] if isinstance(default, list) else list(declared)
    if only:
        chosen = list(only)
    elif call.has("--all-groups"):
        chosen = list(declared)
    else:
        chosen = [*([] if call.has("--no-default-groups") else chosen), *call.values("--group"), *(["dev"] if call.has("--dev") else [])]
    left_out = {norm(name) for name in [*call.values("--no-group"), *(["dev"] if call.has("--no-dev") else [])]}
    return [name for name in dict.fromkeys(norm(name) for name in chosen) if name not in left_out]


def run_environment(repo: Repo, provided: Provided, call: UvCall, cwd: Path, *, syncs: bool = True) -> Provided:
    """What the command of ``uv run`` finds installed. What its sync puts into the project's environment stays in *provided*."""
    found = provided.copy()
    if syncs and not call.has("--no-sync", "--no-project"):
        if call.has("--isolated"):
            found = Provided()
            sync(repo, found, call, cwd, exact=True)
        else:
            sync(repo, provided, call, cwd, exact=call.has("--exact"))
            found = provided.copy()
    beside = Installer(repo, found, working_directory(call, cwd))
    for value in call.values("--with", "-w"):
        for spec in re.split(r",(?=\s*[A-Za-z0-9_.-]+\s*(?:[\[<>=!~@;,]|$))(?![^\[]*\])", value):  # a,b[c,d]==1,<2
            beside.target(spec, beside.cwd)
    for value in call.values("--with-editable"):
        beside.target(value, beside.cwd)
    for value in call.values("--with-requirements"):
        beside.option("-r", value, beside.cwd, 0)
    return found


def own_environment(script: Path) -> Optional[str]:
    """Why a script that ``uv run`` starts does not run in the project's environment, None when it does."""
    if not script.is_file():
        return None
    text = read_bytes_cached(script)[:20000]
    return "the script brings its own environment (# /// script)" if re.search(rb"(?m)^# /// script\s*$", text) else None
