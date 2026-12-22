#!/usr/bin/env python
"""Drop-in ``pre-commit`` replacement that survives concurrent-session stash-restore races.

``pre_commit.staged_files_only`` stashes a repo's unstaged tracked-file changes to a patch file
before running hooks (so hooks see only staged content), then tries to restore that patch
afterward. In a repo with multiple concurrent git sessions (parallel agents, multiple terminals),
another session can modify the SAME unstaged files while ours are stashed; the restore-patch then
fails to apply (``git apply: patch does not apply``) even after pre-commit's own one retry
(checkout-and-reapply), and the un-caught ``CalledProcessError`` aborts the entire commit -- even
though every real hook (mypy, tests, lint...) already ran and passed. The files being COMMITTED
are unaffected by this failure; only some OTHER file's unstaged edits (not part of this commit,
usually another session's own working copy) couldn't be silently restored.

This module monkeypatches ``pre_commit.staged_files_only._unstaged_changes_cleared`` so that final
failure is non-fatal: it's logged at ERROR level and printed to stderr as a banner with the exact
``git apply`` command (the affected unstaged changes are never silently dropped -- the patch file
stays on disk, and a copy is kept under ``.git/safe-precommit-unrestored/``, where pre-commit's own
cache cleanup cannot remove it), and the commit proceeds instead of aborting.

The other half of the race is an edit that another session SAVES while the hooks run. Upstream answers a patch that does not apply with
``git checkout -- .``, which drops every such edit, also in files the patch never touches, and says only "Rolling back fixes". Here the
restore then goes file by file: a file outside the patch is left alone, a file whose two changes do not overlap keeps both, and only where they do
is the stashed version put back. The version it replaces is copied to ``.git/safe-precommit-unrestored/`` first and named in a banner; a version that
cannot be copied is not replaced.

Usage
-----
Either invoke directly instead of ``pre-commit``::

    safe-precommit run --hook-stage pre-commit
    python -m py_ci_shared.safe_precommit run --hook-stage pre-commit

or (recommended, fully automatic) point the generated git hook at this module -- see
``py_ci_shared.install_safe_hook``, which rewrites ``.git/hooks/pre-commit`` to invoke
``python -m py_ci_shared.safe_precommit hook-impl ...`` instead of ``python -mpre_commit
hook-impl ...``, so plain ``git commit`` gets the patched behavior with no one needing to
remember a wrapper command.

Version coupling: the patched function is a maintained copy of ``pre_commit``'s own
``_unstaged_changes_cleared`` (currently tracking pre-commit's ``staged_files_only.py``), not a
generic wrapper -- a ``pre-commit`` upgrade that changes that function's internals will not break
this (the patch only replaces the module attribute; unrelated pre-commit internals are untouched),
but WILL silently stop reflecting any behavior change pre-commit makes to that function until this
copy is updated to match. ``_verify_patch_target()`` below does a best-effort staleness check at
import time so drift is visible (a log warning), not silently wrong.
"""

from __future__ import annotations
from ._core.console import write_text

import contextlib
import logging
import os
import re
import shutil
import sys
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from types import ModuleType

__all__ = ["UNRESTORED_DIR", "main", "patch_stash_restore"]

logger = logging.getLogger(__name__)

#: Where an unrestorable patch is copied, relative to the repository's git dir.
UNRESTORED_DIR = "safe-precommit-unrestored"

_REQUIRED_ATTRIBUTES = ("cmd_output", "cmd_output_b", "_CHECKOUT_CMD", "_git_apply", "CalledProcessError", "FatalError", "logger")


def _unrestored_dir(sfo: ModuleType, *parts: str) -> str:
    """The path of *parts* under ``<git dir>/safe-precommit-unrestored/``, its directory created."""
    git_dir = sfo.cmd_output("git", "rev-parse", "--absolute-git-dir")[1].strip()
    path = os.path.join(git_dir, UNRESTORED_DIR, *parts)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def _preserve_unrestored_patch(sfo: ModuleType, patch_filename: str) -> "str | None":
    """Copy *patch_filename* into ``<git dir>/safe-precommit-unrestored/``; the copy's path, or None if that failed."""
    try:
        target = _unrestored_dir(sfo, os.path.basename(patch_filename))
        shutil.copy2(patch_filename, target)
        return target
    except Exception as exc:  # the loud report below must happen even when the copy cannot be made
        logger.warning("could not preserve the unrestored patch: %s", type(exc).__name__)
        return None


def _report_unrestored(sfo: ModuleType, patch_filename: str) -> None:
    kept = _preserve_unrestored_patch(sfo, patch_filename)
    copies = f"{patch_filename}" + (f" and {kept}" if kept else "")
    sfo.logger.error(
        "Could not restore unstaged changes from %s (conflicted with concurrent edits from another session). "
        "The patch is PRESERVED at %s -- inspect it and `git apply` it if those changes are still needed. "
        "Proceeding with the commit.",
        patch_filename,
        copies,
    )
    banner = "=" * 78
    write_text(
        err=True,
        text=f"\n{banner}\nsafe-precommit: UNSTAGED CHANGES WERE NOT RESTORED to the working tree.\n"
        f'They are saved in: {copies}\nRestore with:      git apply --3way "{kept or patch_filename}"\n{banner}\n\n',
    )
    sys.stderr.flush()


@dataclass
class _Restored:
    """What a restore that went file by file could not do silently."""

    #: Files whose version from while the hooks ran was replaced by the stashed one, and where that version was copied (None: it had been deleted).
    replaced: dict[str, "str | None"] = field(default_factory=dict)
    #: Files whose stashed changes are still only in the patch.
    unrestored: list[str] = field(default_factory=list)


def _applies(sfo: ModuleType, patch_filename: str, *selection: str) -> bool:
    """Apply the files of the patch that *selection* names, all of them or none; tried as pre-commit's own ``_git_apply`` tries it."""
    commands = (("git", *config, "apply", "--whitespace=nowarn", *selection, patch_filename) for config in ((), ("-c", "core.autocrlf=false")))
    return any(sfo.cmd_output_b(*command, check=False)[0] == 0 for command in commands)


def _names(output: bytes) -> list[str]:
    return [os.fsdecode(name) for name in output.split(b"\0") if name]


def _pattern(name: str) -> str:
    """*name* as a ``git apply --include`` pattern that matches only itself."""
    return re.sub(r"([\\*?\[])", r"\\\1", name)


def _replace_with_stashed(sfo: ModuleType, patch_filename: str, name: str, env: "dict[str, str]", result: _Restored) -> None:
    """Put the stashed version of one conflicting file back, once the version that is there now is safe in a copy."""
    changed = sfo.cmd_output_b("git", "--literal-pathspecs", "diff", "--quiet", "--no-ext-diff", "--", name, check=False)[0] != 0
    present = os.path.lexists(name)
    copy = None
    if changed and present:
        try:
            copy = _unrestored_dir(sfo, f"{os.path.basename(patch_filename)}-replaced", *name.split("/"))
            shutil.copy2(name, copy, follow_symlinks=False)
        except Exception as exc:  # the version that is there now would be lost, so it stays and the stashed one is reported instead
            logger.warning("could not copy %s before restoring it: %s", name, type(exc).__name__)
            result.unrestored.append(name)
            return
    checkout = ("git", "-c", "submodule.recurse=0", "--literal-pathspecs", "checkout", "--", name)
    if changed and sfo.cmd_output_b(*checkout, env=env, check=False)[0] == 0 and _applies(sfo, patch_filename, f"--include={_pattern(name)}"):
        result.replaced[name] = copy
        return
    # The stashed version fits nothing that is there now, so what was there comes back.
    if copy is not None:
        shutil.copy2(copy, name, follow_symlinks=False)
    elif not present and os.path.lexists(name):
        os.unlink(name)
    result.unrestored.append(name)


def _restore_by_file(sfo: ModuleType, patch_filename: str, env: "dict[str, str]") -> _Restored:
    """Restore a patch that does not apply as a whole: everything that fits first, then the conflicting files one at a time."""
    result = _Restored()
    lines = _names(sfo.cmd_output_b("git", "apply", "--numstat", "-z", patch_filename, check=False)[1])
    names = [line.split("\t", 2)[2] for line in lines if line.count("\t") >= 2]
    touched = set(_names(sfo.cmd_output_b("git", "diff", "--name-only", "-z", "--no-ext-diff", "--ignore-submodules", check=False)[1])).intersection(names)
    if len(touched) < len(names) and _applies(sfo, patch_filename, *(f"--exclude={_pattern(name)}" for name in sorted(touched))):
        names = [name for name in names if name in touched]
    for name in names:
        if not _applies(sfo, patch_filename, f"--include={_pattern(name)}"):
            _replace_with_stashed(sfo, patch_filename, name, env, result)
    return result


def _report_replaced(sfo: ModuleType, replaced: "dict[str, str | None]") -> None:
    sfo.logger.warning("%s file(s) were changed while the hooks ran and conflicted with the stashed changes.", len(replaced))
    banner = "=" * 78
    listing = "".join(f"  {name}\n    {f'kept in {copy}' if copy else '(it had been deleted)'}\n" for name, copy in replaced.items())
    write_text(
        err=True,
        text=f"\n{banner}\nsafe-precommit: FILES CHANGED WHILE THE HOOKS RAN were put back to their unstaged version from before the commit.\n"
        f"A hook's fix or another session wrote the versions that were replaced. Compare them and re-apply what is still needed:\n{listing}{banner}\n\n",
    )
    sys.stderr.flush()


def _patched_unstaged_changes_cleared(sfo: ModuleType) -> Callable[[str], contextlib.AbstractContextManager[None]]:
    """Build the patched ``_unstaged_changes_cleared`` context manager bound to ``sfo``'s own state.

    ``sfo`` is the live ``pre_commit.staged_files_only`` module -- reusing its already-imported
    ``git``/``FatalError``/``CalledProcessError``/``cmd_output``/``cmd_output_b``/``_CHECKOUT_CMD``/
    ``_git_apply``/``logger`` keeps this copy consistent with whatever pre-commit itself resolved,
    rather than re-importing (and potentially diverging on) those names ourselves.
    """

    @contextlib.contextmanager
    def _unstaged_changes_cleared(patch_dir: str) -> Generator[None]:
        tree = sfo.cmd_output("git", "write-tree")[1].strip()
        diff_cmd = (
            "git",
            "diff-index",
            "--ignore-submodules",
            "--binary",
            "--exit-code",
            "--no-color",
            "--no-ext-diff",
            tree,
            "--",
        )
        retcode, diff_stdout, diff_stderr = sfo.cmd_output_b(*diff_cmd, check=False)
        if retcode == 0:
            yield
        elif retcode == 1 and not diff_stdout.strip():
            yield
        elif retcode == 1 and diff_stdout.strip():
            patch_filename = f"patch{int(time.time())}-{os.getpid()}"
            patch_filename = os.path.join(patch_dir, patch_filename)
            sfo.logger.warning("Unstaged files detected.")
            sfo.logger.info("Stashing unstaged files to %s.", patch_filename)
            os.makedirs(patch_dir, exist_ok=True)
            with open(patch_filename, "wb") as patch_file:
                patch_file.write(diff_stdout)

            no_checkout_env = dict(os.environ, _PRE_COMMIT_SKIP_POST_CHECKOUT="1")
            try:
                sfo.cmd_output_b(*sfo._CHECKOUT_CMD, env=no_checkout_env)
                yield
            finally:
                # No bare `return`/`break` in this finally: doing so would silently swallow any
                # exception that propagated from the `yield` above (e.g. a real hook failure) --
                # only the restore outcome is decided here, never whether the block itself failed.
                # PATCHED: the original answers a conflict with `git checkout -- .` and a second try, which drops
                # whatever was written meanwhile, and raises (aborting the commit) when that fails too. The staged
                # changes being committed are unaffected either way.
                outcome = _Restored()
                try:
                    sfo._git_apply(patch_filename)
                except sfo.CalledProcessError:
                    outcome = _restore_by_file(sfo, patch_filename, no_checkout_env)
                if outcome.replaced:
                    _report_replaced(sfo, outcome.replaced)
                if outcome.unrestored:
                    _report_unrestored(sfo, patch_filename)
                else:
                    sfo.logger.info("Restored changes from %s.", patch_filename)
        else:  # pragma: win32 no cover
            e = sfo.CalledProcessError(retcode, diff_cmd, b"", diff_stderr)
            raise sfo.FatalError(
                f"pre-commit failed to diff -- perhaps due to permissions?\n\n{e}",
            )

    return _unstaged_changes_cleared


def _verify_patch_target(sfo) -> list[str]:
    """Best-effort staleness check: warn (never raise) if the live function's required attributes
    have drifted from what this copy expects, so a future pre-commit upgrade fails loudly via a
    log line instead of silently patching the wrong thing. Returns the missing attribute names."""
    missing = [name for name in _REQUIRED_ATTRIBUTES if not hasattr(sfo, name)]
    if missing:
        logging.getLogger("pre_commit").warning(
            "safe_precommit: pre_commit.staged_files_only is missing expected attribute(s) %s -- "
            "the stash-race patch may be stale for this pre-commit version and was NOT applied.",
            missing,
        )
    return missing


def patch_stash_restore() -> bool:
    """Monkeypatch ``pre_commit.staged_files_only._unstaged_changes_cleared`` in place.

    Returns True if the patch was applied, False if it was skipped (pre-commit not importable, or
    the staleness check found the target function's dependencies missing).
    """
    try:
        import pre_commit.staged_files_only as sfo
    except ImportError as exc:
        logger.debug("pre-commit staged-files module not importable: %s", type(exc).__name__)
        return False
    if _verify_patch_target(sfo):
        return False  # the copy would call an attribute this pre-commit version does not have
    sfo._unstaged_changes_cleared = _patched_unstaged_changes_cleared(sfo)
    return True


def main(argv: list[str] | None = None) -> int:
    """Run the pre-commit command line with its stash-restore step patched to be safe, and return its exit code."""
    patch_stash_restore()
    try:
        from pre_commit.main import main as pc_main
    except ImportError:  # 47-T3: name the interpreter and the fix instead of a bare traceback
        sys.stderr.write(
            f"pre-commit is not installed in {sys.executable}; install it there (pip install pre-commit) or re-run `pre-commit install -f` from the project environment\n"
        )
        return 1

    return int(pc_main(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
