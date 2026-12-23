"""Shared check: the suite examines the code in THIS checkout, not a copy installed somewhere else.

Everything else a suite asserts is worthless if this fails, and nothing else notices. Two ways it goes
wrong, one found in each of the repos that carried a copy of this check:

* **A namespace portion.** A stale editable-install mapping (the checkout it pointed at was deleted) makes
  ``import pkg`` fall through to a directory on ``sys.path`` that merely has the package's name -- a second
  clone's repo root, say. It imports, reports ``__file__ = None``, and fails later with
  ``cannot import name '_json' from 'pkg' (unknown location)``, naming neither cause nor path (autopsia,
  2026-08-24).
* **The original tree.** Under an editable install, a COPY of the repository (a CI checkout, a bisect
  worktree, a mutation sandbox) imports the original tree unless its conftest puts its own ``src`` first.
  A mutation sweep of such a copy killed 0 of 164 mutants, because the tests read the unmutated original
  (dash_app_core).

``assert_modules_resolve_to_checkout`` covers the first and the ordinary case of the second; checking a
SUBMODULE matters, because a namespace parent can still hand out correct submodules through the editable
finder. ``assert_a_copy_imports_itself`` is the teeth for the second: in an ordinary checkout the paths
coincide whether or not the fix is in place, so only a real copy can tell.

Usage::

    from py_ci_shared.checkout_resolution import assert_modules_resolve_to_checkout

    def test_the_suite_tests_this_checkout():
        assert_modules_resolve_to_checkout(REPO_ROOT, ["pkg", "pkg.core"])
"""

from __future__ import annotations
from ._core.paths import display_root

import importlib
import logging
import importlib.util
import os
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

from ._core.git import git_env
from ._core.scratch import copy_tree

__all__ = ["assert_a_copy_imports_itself", "assert_modules_resolve_to_checkout", "module_resolution_problems", "resolved_in_a_copy"]

logger = logging.getLogger(__name__)

_COPY_IGNORE = ("__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".ruff_cache", "*.egg-info", ".venv", "venv", "node_modules")


def _copy_ignore(directory: str, names: "list[str]") -> "set[str]":
    """What ``copytree`` leaves out of *directory*: the fixed names, and any directory that is a virtual environment under another name (a ``pyvenv.cfg`` inside).

    A venv kept in the checkout as ``.venv-311`` or ``env`` copied thousands of third-party files into the probe's workdir (53 s against 9-13 s on dash_app_core)."""
    skipped = set(shutil.ignore_patterns(*_COPY_IGNORE)(directory, names))
    for name in names:
        path = os.path.join(directory, name)
        if name not in skipped and (os.path.isfile(os.path.join(path, "pyvenv.cfg")) or _is_junction(path)):
            skipped.add(name)
    return skipped


def _is_junction(path: str) -> bool:
    """A Windows junction, a folder that is really another one. It is no symbolic link to Python, and ``copytree`` copies all that lies behind it."""
    try:
        tag = getattr(os.lstat(path), "st_reparse_tag", 0)
    except OSError as exc:
        logger.debug("could not look at %s: %s", path, type(exc).__name__)
        return False
    return bool(tag) and tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)


#: Marks a folder that this module made, so that a later call may delete it.
_COPY_MARK = ".copy-made-by-checkout-resolution"


def _fresh_copy(repo_root: Path, workdir: Path) -> Path:
    """A new copy of *repo_root* in ``workdir/copy``. One that an earlier call left there is deleted, any other folder of that name can be the user's."""
    copy = workdir / "copy"
    if copy.exists():
        if not (copy / _COPY_MARK).is_file():
            raise RuntimeError(f"{copy} was not made by this check, so it is not deleted; pass a work folder without a `copy` in it")
        shutil.rmtree(copy)
    copy.mkdir(parents=True)
    (copy / _COPY_MARK).touch()
    # symlinks=True copies a link as a link. The default copies the TARGET's content, so a repo symlink to a home directory would put
    # that directory's files into the probe's workdir, where pytest prints and an upload could publish them.
    copy_tree(repo_root, copy, symlinks=True, ignore=_copy_ignore)
    return copy


def _tests_of(copy: Path) -> Path:
    """The ``tests`` folder of *copy*. One that leads out of the copy is a link into a real folder: it is replaced, or the probe would be written there."""
    tests = copy / "tests"
    if tests.is_symlink() and not _is_within(tests.resolve(), copy.resolve()):
        tests.unlink()
    tests.mkdir(exist_ok=True)
    return tests


def _prefer_checkout(root: Path, module_names: list[str]) -> None:
    """Put the checkout's own package first on ``sys.path`` and forget copies imported from elsewhere.

    A worktree (or any second checkout) under an editable install imports the install's tree, so the suite would examine
    code it does not contain. The package found under ``root/src`` (or ``root``) is put first, and modules of that package
    imported from outside *root* are dropped so the next import takes the checkout's copy (37-F23).
    """
    for top in sorted({name.split(".")[0] for name in module_names}):
        for base in (root / "src", root):
            if (base / top / "__init__.py").is_file():
                if not sys.path or sys.path[0] != str(base):
                    sys.path.insert(0, str(base))
                for name in [m for m in sys.modules if m == top or m.startswith(top + ".")]:
                    origin = getattr(sys.modules[name], "__file__", None)
                    if origin is None or root not in Path(origin).resolve().parents:
                        del sys.modules[name]
                break


def module_resolution_problems(repo_root: Path, module_names: Iterable[str]) -> list[str]:
    """One message per module that is a namespace portion or resolves outside *repo_root*."""
    root = repo_root.resolve()
    problems = []
    names = list(module_names)
    _prefer_checkout(root, names)
    for name in names:
        module = importlib.import_module(name)
        origin = getattr(module, "__file__", None)
        if origin is None:
            problems.append(
                f"{name} has no __file__: it resolved to a namespace portion, not a real module. A stale editable "
                f"install is the usual cause; run `python -m pip install -e . --no-deps` from {display_root(root)}."
            )
            continue
        resolved = Path(origin).resolve()
        if root not in resolved.parents:
            problems.append(f"{name} resolved to {resolved}, outside {root}: the tests are examining some other copy of the code.")
    return problems


def assert_modules_resolve_to_checkout(repo_root: Path, module_names: Iterable[str]) -> None:
    """Fail the test when any of the named modules imports from somewhere other than the repository checkout, or when no names are given."""
    import pytest

    names = list(module_names)
    if not names:
        pytest.fail("no module names given, so nothing was checked")
    problems = module_resolution_problems(repo_root, names)
    if problems:
        pytest.fail("\n".join(problems))


def _run_probe_in_a_copy(
    repo_root: Path, package: str, workdir: Path, *, timeout: int, pytest_args: Iterable[str], plugin_autoload: bool = True
) -> "tuple[str, subprocess.CompletedProcess[str]]":
    copy = _fresh_copy(repo_root, workdir)
    (_tests_of(copy) / "test_zz_resolution_probe.py").write_text(
        f"import {package}\n\n\ndef test_probe():\n    print('RESOLVED:', {package}.__file__)\n",
        encoding="utf-8",
    )
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "tests/test_zz_resolution_probe.py",
        "-q",
        "--no-header",
        "-s",
        "-p",
        "no:randomly",
        "-p",
        "no:cacheprovider",
        *(["-n", "0"] if plugin_autoload and importlib.util.find_spec("xdist") is not None else []),
        *pytest_args,
    ]
    # Plugin autoload costs about 8 s per interpreter start in this environment; a probe that only checks what a copy
    # contains (not what it imports at startup) can turn it off.
    env = git_env({} if plugin_autoload else {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"})
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(copy), timeout=timeout, check=False, env=env)
    resolved = next((line.partition(": ")[2].strip() for line in proc.stdout.splitlines() if line.startswith("RESOLVED:")), "")
    return resolved, proc


def resolved_in_a_copy(
    repo_root: Path, package: str, workdir: Path, *, timeout: int = 300, pytest_args: Iterable[str] = (), plugin_autoload: bool = True
) -> str:
    """Copy the repository to *workdir*, import *package* inside the copy's own test run, return its ``__file__``.

    A copy left in *workdir* by an earlier call is replaced, never merged into. A folder ``copy`` that is not such a copy is an error.
    """
    return _run_probe_in_a_copy(repo_root, package, workdir, timeout=timeout, pytest_args=pytest_args, plugin_autoload=plugin_autoload)[0]


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError as exc:
        logger.debug("could not compare path with root: %s", type(exc).__name__)
        return False
    return True


def _tail(text: str, lines: int = 20) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def assert_a_copy_imports_itself(repo_root: Path, package: str, workdir: Path, *, timeout: int = 300, pytest_args: Iterable[str] = ()) -> None:
    """The teeth: a COPY of the repository must import its own package, not the original tree.

    The copy's pytest run must also succeed: a probe that failed is reported with its output, never read as
    "resolved nowhere". Containment is checked on path components, so a sibling ``copy2`` is not the copy.
    """
    import pytest

    resolved, proc = _run_probe_in_a_copy(repo_root, package, workdir, timeout=timeout, pytest_args=pytest_args)
    if proc.returncode != 0 or not resolved:
        pytest.fail(
            f"the resolution probe did not run cleanly in the copy under {workdir} (pytest exit {proc.returncode}):\n"
            f"{_tail(proc.stdout)}\n{_tail(proc.stderr)}"
        )
    if not _is_within(Path(resolved).resolve(), (workdir / "copy").resolve()):
        pytest.fail(f"a COPY of this repository imported {resolved}: the original tree, not itself. Its tests would examine unmodified code.")
