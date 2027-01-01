"""A tracked Python file under an ``env``, ``venv``, ``build`` or ``dist`` directory is invisible to code_audit.

The code_audit scanners prune those directory names whatever git tracks, so a tracked ``src/pkg/env/`` (an RL
``env`` package, a config ``env`` package) is never read by any of them. The shared core keeps such a package, so the
two families disagree about what the corpus is (40-T1). This gate reports every tracked file that the code_audit walk
would skip by default, so the package is either renamed or the disagreement is removed deliberately. (The gate
``code_audit_meta`` skips fewer of them: only ``venv``, ``node_modules`` and what its caller names.)

An untracked file is not reported: a virtual environment in ``env/`` is nobody's package. Outside git nothing says what is
tracked, so every file under ``env/`` and its like counts there, and ``build/``, ``dist/``, ``venv/`` and ``node_modules/`` are left out.

Usage in a consumer's meta test::

    from py_ci_shared.tracked_env_packages import assert_tracked_env_packages

    def test_tracked_env_packages():
        assert_tracked_env_packages("src")
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

from ._core import DEFAULT_EXCLUDE, Finding, ParsedFile
from ._core.corpus import _SOFT_EXCLUDE, git_listing
from ._core.perfile import collected_over

__all__ = ["RULE", "assert_tracked_env_packages", "find_tracked_env_packages"]

RULE = "tracked-env-packages"


def pruned_dir_names() -> frozenset[str]:
    """The directory names that code_audit prunes by default and in which the shared core reads a tracked file."""
    from .code_audit import DEFAULT_EXCLUDE_DIRS  # local: it loads every scanner

    return (DEFAULT_EXCLUDE_DIRS - DEFAULT_EXCLUDE) | (DEFAULT_EXCLUDE_DIRS & _SOFT_EXCLUDE)


def find_tracked_env_packages(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every tracked Python file under *root* whose directory path code_audit would prune, sorted by path; outside git every such file.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    pruned = pruned_dir_names()

    def of_file(parsed: ParsedFile) -> list[tuple[str, str]]:
        """The file and the first of its folders that code_audit prunes."""
        return [(parsed.rel, part) for part in parsed.rel.split("/")[:-1] if part in pruned][:1]

    inside, scan = collected_over(root, of_file, min_files=min_files, use_git=use_git)
    scan.assert_ok(allow_unparsed=allow_unparsed)
    listed = None if use_git is False else git_listing(Path(root), include_untracked=False)
    tracked = None if listed is None else frozenset(listed)
    what = "Python" if tracked is None else "tracked Python"
    out: list[Finding] = []
    for rel, segment in inside:
        if tracked is None or rel in tracked:
            message = f"{what} under '{segment}/', which the code_audit scanners skip; rename the package or move it out of '{segment}/'"
            out.append(Finding(rel, 1, RULE, message))
    return sorted(out, key=lambda f: (f.path, f.line))


def assert_tracked_env_packages(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on any tracked Python file that code_audit would prune. There is no baseline: the gate is hard."""
    found = find_tracked_env_packages(root, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    if found:
        raise AssertionError(f"{len(found)} tracked-env-packages finding(s):\n  " + "\n  ".join(f.render() for f in found))
