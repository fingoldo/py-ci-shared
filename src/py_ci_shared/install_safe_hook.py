#!/usr/bin/env python
"""One-time per-clone setup: point the generated git hook(s) at ``safe_precommit`` instead of raw
``pre_commit``, so plain ``git commit`` / ``git merge`` / ``git push`` transparently survive the concurrent-
session stash-restore race (see ``py_ci_shared.safe_precommit`` for the full explanation) without
anyone needing to remember a wrapper command.

Patches every hook that ``pre-commit`` installed in the clone: it takes the unstaged changes out of the working tree at each of
its stages, ``pre-push`` included, whose gates run longest. A hook of the same name that another tool wrote (git-lfs has a
``pre-push`` too) is left alone.

git's ``pre-commit`` hook does NOT fire on ``git merge``, only on a direct ``git commit``, so a repo relying solely on it has a
real gap: a merge commit can introduce a blocking-gate violation -- e.g. an un-filtered Black reformat from one merge parent --
with zero local hook coverage, surfacing only once pushed to CI. Confirmed 2026-07-16 on mlframe:
a "Merge remote-tracking branch 'origin/master' into HEAD" commit shipped a raw-Black-reformatted
file that the repo's OWN blocking ``black-filtered-blocking`` pre-commit hook would have caught on
a direct commit. The ``pre-merge-commit`` hook closes this: run once per
clone, `python -m pre_commit install --hook-type pre-merge-commit` (creates the hook file) then
this script (points it at the safe wrapper); each consuming repo's ``.pre-commit-config.yaml``
blocking hooks also need ``pre-merge-commit`` added to their ``stages:`` list to actually fire at
that stage (a hook's explicit ``stages: [pre-commit]`` does not implicitly include other stages).

Idempotent -- safe to run repeatedly. Re-run after ``pre-commit install`` (it regenerates the hook
file(s) from its own template and resets this override).

``--check`` writes nothing. It exits 1 when the clone lacks a git hook that ``.pre-commit-config.yaml`` uses (the ``default_install_hook_types`` and
every stage a hook names, except ``manual``), or when a hook that should run the safe wrapper does not. A clone without its hooks commits and pushes
as if every local check had passed, and nothing else says so.

Usage::

    python -m py_ci_shared.install_safe_hook
    python -m py_ci_shared.install_safe_hook --check
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from ._core.baseline import replace_file
from ._core.documents import yaml_of

__all__ = ["OLD_STAGES", "hook_types_in_use", "main", "missing_hooks_problem"]

logger = logging.getLogger(__name__)

_TARGET = "-mpre_commit"
_REPLACEMENT = "-m py_ci_shared.safe_precommit"
#: Every git hook that ``pre-commit`` can install, those of a commit first.
_HOOK_NAMES = (
    "pre-commit",
    "pre-merge-commit",
    "pre-push",
    "prepare-commit-msg",
    "commit-msg",
    "post-checkout",
    "post-commit",
    "post-merge",
    "post-rewrite",
    "pre-rebase",
)
_CONFIG = ".pre-commit-config.yaml"
#: Stage names that pre-commit renamed and still accepts.
OLD_STAGES = {"commit": "pre-commit", "push": "pre-push", "merge-commit": "pre-merge-commit"}
_INSTALL_PYTHON = re.compile(r"^INSTALL_PYTHON=(['\"]?)(.+?)\1\s*$", re.M)
_PROBE = "import py_ci_shared.safe_precommit, pre_commit"


def _interpreter_problem(hook_text: str) -> Optional[str]:
    """Why the interpreter the hook bakes in cannot run the safe wrapper (47-T3); None when it can or when there is none.

    A hook whose ``INSTALL_PYTHON`` is not a file falls back to ``pre-commit`` on PATH in pre-commit's own template, so nothing is probed there.
    """
    match = _INSTALL_PYTHON.search(hook_text)
    if match is None or not Path(match.group(2)).is_file():
        return None
    python = match.group(2)
    proc = subprocess.run([python, "-c", _PROBE], capture_output=True, timeout=120, check=False)
    if proc.returncode == 0:
        return None
    lines = proc.stderr.decode("utf-8", "replace").strip().splitlines()
    detail = lines[-1] if lines else f"exit {proc.returncode}"
    return (
        f"the hook's interpreter {python} cannot run the safe wrapper ({detail}). Install py-ci-shared and pre-commit into it, "
        "or re-run `pre-commit install -f` from the project environment, then re-run install_safe_hook"
    )


def _git_rev_parse(*args: str, repo: Optional[Path] = None) -> str:
    """``git rev-parse`` in *repo*, by default the current directory with the user's GIT_DIR honoured (this tool patches the repository the
    user is in). Raises ``CalledProcessError`` when git fails, as its callers expect."""
    from ._core.errors import CoreError
    from ._core.git import git_text, run_git

    try:
        out = run_git(repo, "rev-parse", *args, inherit_location=repo is None)
    except CoreError as exc:
        raise subprocess.CalledProcessError(127, ("git", "rev-parse", *args), b"", str(exc).encode("utf-8", "replace")) from exc
    if out.returncode != 0:
        raise subprocess.CalledProcessError(out.returncode, out.args, out.stdout, out.stderr)
    return git_text(out.stdout).strip()


def _hooks_dir(repo: Optional[Path] = None) -> Path:
    """The directory git runs hooks from: ``core.hooksPath`` when set, else ``<git-dir>/hooks`` (``--git-path hooks``
    answers both, and a linked worktree's shared hooks too)."""
    path = Path(_git_rev_parse("--git-path", "hooks", repo=repo))
    return path if path.is_absolute() else (repo or Path.cwd()) / path


def _names(value: Any) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def _mappings(value: Any) -> list[dict[str, Any]]:
    """The entries of a list that are mappings: a config that is being edited may hold a lone ``-``, and pre-commit itself says what is wrong with it."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def hook_types_in_use(config: Any) -> list[str]:
    """The git hooks that a parsed ``.pre-commit-config.yaml`` needs in a clone. A hook without ``stages`` runs in whatever is installed, so it adds nothing."""
    data = config if isinstance(config, dict) else {}
    used = _names(data.get("default_install_hook_types")) or ["pre-commit"]
    used += _names(data.get("default_stages"))
    for repo in _mappings(data.get("repos")):
        for hook in _mappings(repo.get("hooks")):
            used += _names(hook.get("stages"))
    return [name for name in dict.fromkeys(OLD_STAGES.get(stage, stage) for stage in used) if name != "manual"]


def _hooks_needed(config: Path) -> list[str]:
    """The git hooks that the file *config* needs; empty when it cannot be read."""
    import yaml

    try:
        data = yaml_of(config.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:  # pre-commit itself refuses to run any hook with it
        logger.warning("%s cannot be read, so the hooks it needs are unknown: %s", config, exc)
        return []
    return hook_types_in_use(data)


def _missing(hooks_dir: Path, needed: list[str]) -> list[str]:
    return [name for name in needed if not (hooks_dir / name).exists()]


def _needed_here() -> list[str]:
    """The hooks that the repository the user is in needs; empty when no configuration says so."""
    try:
        config = Path(_git_rev_parse("--show-toplevel")) / _CONFIG
    except subprocess.CalledProcessError:  # best-effort: a bare repository has no configuration to compare with
        return []
    return _hooks_needed(config) if config.is_file() else []


def _to_look_at(hooks_dir: Path, needed: list[str]) -> list[Path]:
    """The hooks to judge one by one: those that are there, and the hook of a commit where nothing says that the clone needs others only."""
    return [hooks_dir / name for name in _HOOK_NAMES if (hooks_dir / name).exists() or (name == "pre-commit" and not needed)]


def _missing_message(hooks_dir: Path, missing: list[str]) -> str:
    flags = " ".join(f"--hook-type {name}" for name in missing)
    return (
        f"{hooks_dir} has no {', '.join(missing)} hook, which {_CONFIG} uses, so those checks never run in this clone: "
        f"run `python -m pre_commit install {flags}`, then `python -m py_ci_shared.install_safe_hook`."
    )


def missing_hooks_problem(repo_root: Path) -> Optional[str]:
    """One line naming the git hooks that the repository's ``.pre-commit-config.yaml`` uses and this clone does not have, with the command that
    installs them; None when there is nothing to say (all installed, no such file, not a git repository)."""
    config = repo_root / _CONFIG
    if not config.is_file():
        return None
    try:
        hooks_dir = _hooks_dir(repo_root)
    except subprocess.CalledProcessError:  # best-effort: outside a git repository there is no hook to install
        return None
    missing = _missing(hooks_dir, _hooks_needed(config))
    return _missing_message(hooks_dir, missing) if missing else None


def _belongs_to_another_tool(hook_path: Path, data: bytes) -> bool:
    """git-lfs and others install hooks of these names. The two hooks of a commit are always judged: there the wrapper is the point."""
    return hook_path.name not in ("pre-commit", "pre-merge-commit") and _TARGET.encode("utf-8") not in data


def _check_one(hook_path: Path) -> int:
    """0 when the hook is patched, or is not there and may be missing; 1 when it is not patched (47-T4)."""
    if not hook_path.exists():
        if hook_path.name == "pre-commit":
            print(f"{hook_path} does not exist: run `pre-commit install` first.")
            return 1
        return 0
    data = hook_path.read_bytes()
    if _REPLACEMENT.encode("utf-8") in data:
        print(f"{hook_path} is patched.")
        return 0
    if _belongs_to_another_tool(hook_path, data):
        return 0
    print(f"{hook_path} is NOT patched: run `python -m py_ci_shared.install_safe_hook` in this clone.")
    return 1


def _patch_one(hook_path: Path) -> int:
    if not hook_path.exists():
        # The others only exist after an explicit `--hook-type` install -- not an error, just nothing to patch yet.
        if hook_path.name == "pre-commit":
            print(f"{hook_path} does not exist -- run `pre-commit install` first.", file=sys.stderr)
            return 1
        return 0

    # Bytes, not text: the hook keeps its own encoding and line endings (a locale codec or newline translation would
    # rewrite a non-ASCII hook, or turn LF into CRLF on Windows and break the shebang line).
    data = hook_path.read_bytes()
    if _REPLACEMENT.encode("utf-8") in data:
        print(f"{hook_path} is already patched.")
        return 0
    if _belongs_to_another_tool(hook_path, data):
        return 0
    if _TARGET.encode("utf-8") not in data:
        print(
            f"Could not find `{_TARGET}` in {hook_path} (unexpected pre-commit hook template); " "leaving it untouched.",
            file=sys.stderr,
        )
        return 1
    problem = _interpreter_problem(data.decode("utf-8", "replace"))
    if problem is not None:
        print(f"Not patching {hook_path}: {problem}.", file=sys.stderr)
        return 1

    if hook_path.is_symlink():  # write_bytes follows the link, so the patch would land on whatever the link points at
        print(f"{hook_path} is a symlink; leaving it untouched.", file=sys.stderr)
        return 1
    staged = hook_path.with_name(hook_path.name + ".py-ci-shared.tmp")
    staged.write_bytes(data.replace(_TARGET.encode("utf-8"), _REPLACEMENT.encode("utf-8")))
    shutil.copymode(hook_path, staged)
    replace_file(staged, hook_path)  # git runs this file on every commit: it is never left half-written
    print(f"Patched {hook_path}: `python {_TARGET}` -> `python {_REPLACEMENT}`.")
    return 0


def _check(hooks_dir: Path) -> int:
    """Report every hook that is missing or not patched; writes nothing."""
    needed = _needed_here()
    missing = _missing(hooks_dir, needed)
    if missing:
        print(_missing_message(hooks_dir, missing))
    results = [_check_one(path) for path in _to_look_at(hooks_dir, needed)]
    return 1 if missing or any(results) else 0


def _patch(hooks_dir: Path) -> int:
    """Patch every hook that is there, and name those that the configuration uses and the clone lacks."""
    needed = _needed_here()
    missing = _missing(hooks_dir, needed)
    results = [_patch_one(path) for path in _to_look_at(hooks_dir, needed)]
    if missing:
        print(_missing_message(hooks_dir, missing), file=sys.stderr)
    return 1 if "pre-commit" in missing or any(results) else 0


def main(argv: list[str] | None = None) -> int:
    """Patch the git hooks of the current repository to run through the safe pre-commit wrapper; returns 1 outside a git repository."""
    args = list(sys.argv[1:] if argv is None else argv)
    check = args == ["--check"]
    if args and not check:
        print(f"install_safe_hook takes no arguments but --check; got: {' '.join(args)}", file=sys.stderr)
        return 2
    try:
        hooks_dir = _hooks_dir()
    except subprocess.CalledProcessError:
        print("Not inside a git repository.", file=sys.stderr)
        return 1

    return _check(hooks_dir) if check else _patch(hooks_dir)


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
