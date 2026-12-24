"""A recorded file says where it came from, and is recorded again when its source has changed.

Fixtures recorded from a sibling repository go stale without a word: the tests stay green against an answer the server no longer
gives. A manifest beside them (``fixtures.lock.json``) has a row for each file::

    {"openapi.json":  {"kind": "mirror", "source": "contracts/openapi.json"},
     "treatment.json": {"kind": "recorded", "recorder": "tool/record_treatment.py", "paths": ["app/treatment.py"], "commit": "1a2b3c4"},
     "ulcer.json":     {"kind": "case", "date": "2026-10-24", "reason": "a case that once failed, kept as it was"}}

* every file of the folder has a row, and every row a file;
* **mirror**: the content equals the *source* of the sibling at *ref*;
* **recorded**: the *recorder* exists and names the file, and none of the *paths* changed between *commit* and *ref*;
* **case**: is not compared, and has a date and a reason.

The sibling is read with git at *ref* (``origin/master``, without a fetch). Without its checkout the gate raises
:class:`SiblingMissingError`, which is "could not run" and never a pass.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Union

from ._core import read_source
from ._core.corpus import iter_files_pruned
from ._core.git import git_text, run_git

__all__ = ["MANIFEST", "SiblingMissingError", "assert_recorded_files_are_current", "find_recorded_file_problems"]

MANIFEST = "fixtures.lock.json"
_NEEDS = {"mirror": ("source",), "recorded": ("recorder", "paths", "commit"), "case": ("date", "reason")}
_NOT_RECORDED = (MANIFEST, "README.md")


class SiblingMissingError(RuntimeError):
    """The sibling repository, or the commit to compare with, is not here: nothing was compared."""


def _check_sibling(sibling: Path, ref: str) -> None:
    found = run_git(sibling, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}") if sibling.is_dir() else None
    if found is None or found.returncode != 0:
        raise SiblingMissingError(f"recorded_files_manifest could not run: no {ref} in {sibling}")


def _unix(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def _mirror(file: Path, row: Mapping[str, Any], sibling: Path, ref: str) -> Iterator[str]:
    shown = run_git(sibling, "show", f"{ref}:{row['source']}")
    if shown.returncode != 0:
        yield f"{file.name}: {row['source']} does not exist at {ref}"
        return
    if _unix(shown.stdout) != _unix(file.read_bytes()):
        yield f"{file.name}: differs from {row['source']} at {ref}: copy it again"


def _recorded(root: Path, file: Path, row: Mapping[str, Any], sibling: Path, ref: str) -> Iterator[str]:
    recorder = root / str(row["recorder"])
    if not recorder.is_file():
        yield f"{file.name}: its recorder {row['recorder']} does not exist"
    elif file.name not in read_source(recorder):
        yield f"{file.name}: its recorder {row['recorder']} does not name it"
    changed = run_git(sibling, "diff", "--name-only", str(row["commit"]), ref, "--", *map(str, row["paths"]))
    if changed.returncode != 0:
        yield f"{file.name}: the commit {row['commit']} is not in the sibling repository"
        return
    names = git_text(changed.stdout).splitlines()
    if names:
        yield f"{file.name}: {', '.join(names[:3])} changed since {str(row['commit'])[:9]}: record it again"


def find_recorded_file_problems(
    repo_root: Union[str, Path], folder: str, sibling: Union[str, Path], *, manifest: str = MANIFEST, ref: str = "origin/master"
) -> list[str]:
    """Every file of *folder* whose row is missing, incomplete or no longer true. Raises :class:`SiblingMissingError`."""
    root, there = Path(repo_root), Path(sibling)
    _check_sibling(there, ref)
    base = root / folder
    rows: Mapping[str, Mapping[str, Any]] = json.loads(read_source(base / manifest))
    files = {p.relative_to(base).as_posix(): p for p in iter_files_pruned(base) if p.name not in (*_NOT_RECORDED, manifest)}
    problems = [f"{name}: has no row in {manifest}" for name in sorted(files.keys() - rows.keys())]
    problems += [f"{name}: has a row in {manifest} and is not there" for name in sorted(rows.keys() - files.keys())]
    for name in sorted(files.keys() & rows.keys()):
        row = rows[name]
        kind = str(row.get("kind", ""))
        lacks = [need for need in _NEEDS.get(kind, ()) if not row.get(need)]
        if kind not in _NEEDS:
            problems.append(f"{name}: its kind is {kind!r}, not one of {', '.join(_NEEDS)}")
        elif lacks:
            problems.append(f"{name}: a {kind} file needs {', '.join(lacks)}")
        elif kind == "mirror":
            problems.extend(_mirror(files[name], row, there, ref))
        elif kind == "recorded":
            problems.extend(_recorded(root, files[name], row, there, ref))
    return problems


def assert_recorded_files_are_current(
    repo_root: Union[str, Path], folder: str, sibling: Union[str, Path], *, manifest: str = MANIFEST, ref: str = "origin/master"
) -> None:
    """Fail on any problem, on an empty manifest, and (with :class:`SiblingMissingError`) without the sibling."""
    if not json.loads(read_source(Path(repo_root) / folder / manifest)):
        raise AssertionError(f"{folder}/{manifest} has no row: nothing was compared")
    problems = find_recorded_file_problems(repo_root, folder, sibling, manifest=manifest, ref=ref)
    if problems:
        raise AssertionError(f"{len(problems)} recorded file(s) to look at:\n  " + "\n  ".join(problems))
