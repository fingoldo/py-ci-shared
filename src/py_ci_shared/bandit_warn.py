#!/usr/bin/env python
"""Warn-only security-lint check for the pre-commit hook.

Runs ``bandit -ll`` (medium+ severity, matching the CI step) over the staged Python
files under the project's source path and exits 0 whatever it finds, so findings surface
locally as WARNINGS at commit time instead of only showing up later in the CI
artifact. An option it does not know, or ``--src-path`` without a value, exits 2: such a
hook would scan nothing, and pre-commit does not show the output of one that exits 0.

Never blocks the commit and never rewrites anything -- bandit has no auto-fix mode.

Shared across projects via the py-ci-shared package. The source-path filter comes from a
``--src-path`` CLI argument (``--src-path src/mlframe`` or ``--src-path=src/mlframe``) or, if absent,
the PY_CI_SHARED_SRC_PATH env var -- since which files count as "production code" (vs.
test, script and doc folders) is project-specific. CLI flag is preferred over env var because
pre-commit's hook schema has no ``env:`` key, so an env var would need an extra shell
wrapper to set portably across platforms; a CLI arg works directly in ``entry:``.

The source path and the staged paths are compared as ``/``-separated path segments, so ``src\\pkg``
matches ``src/pkg/a.py`` and ``src/pkg`` does not match ``src/pkg_other/a.py``. When .py files were
staged but none falls under the source path, a warning says so instead of silently scanning nothing.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from collections.abc import Sequence
from typing import Optional

from ._core.command_line import usage_error, wrong_options

__all__ = ["main", "pop_option", "resolve_src_files", "select_src_files"]

_TOOL_TIMEOUT_S = 600  # a hung tool must not hang the hook; this runner is warn-only, so an expiry is reported as "skipped"


def pop_option(argv: Sequence[str], name: str, *, tag: str = "warn") -> "tuple[Optional[str], list[str]]":
    """``(value, remaining argv)`` for ``name VALUE`` or ``name=VALUE``; a trailing ``name`` with no value warns."""
    rest: list[str] = []
    value: Optional[str] = None
    items = list(argv)
    i = 0
    while i < len(items):
        arg = items[i]
        if arg == name:
            if i + 1 < len(items):
                value = items[i + 1]
                i += 2
                continue
            print(f"[{tag}] {name} was given without a value -- ignoring it", file=sys.stderr)
        elif arg.startswith(name + "="):
            value = arg.split("=", 1)[1]
        else:
            rest.append(arg)
        i += 1
    return value, rest


def _norm(path: str) -> str:
    p = path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.strip("/") if p not in ("", ".", "/") else ""


def select_src_files(files: Sequence[str], src_path: str) -> list[str]:
    """The ``.py`` entries of *files* under *src_path*, matched on whole path segments (never a substring)."""
    src = _norm(src_path)
    out = []
    for f in files:
        if not f.endswith(".py"):
            continue
        if not src or f"/{_norm(f)}/".find(f"/{src}/") != -1:
            out.append(f)
    return out


def resolve_src_files(argv: Sequence[str], tag: str) -> "Optional[list[str]]":
    """The staged .py files to check, or None when the hook should skip (nothing to scope to / nothing matched)."""
    src_path, rest = pop_option(argv, "--src-path", tag=tag)
    if not src_path:
        src_path = os.environ.get("PY_CI_SHARED_SRC_PATH")
    if not src_path:
        print(f"[{tag}] no --src-path given and PY_CI_SHARED_SRC_PATH env var not set -- skipping (nothing to scope the scan to)", file=sys.stderr)
        return None
    files = select_src_files(rest, src_path)
    staged_py = [a for a in rest if a.endswith(".py")]
    dirs = [a for a in rest if os.path.isdir(a)]
    if dirs:
        # 49-F9: a directory argument was ignored and the run exited 0 without a word; these hooks take file paths.
        print(f"[{tag}] {dirs!r} is a directory, not a file: the hook scans staged .py files only, so nothing was scanned", file=sys.stderr)
    if staged_py and not files:
        print(
            f"[{tag}] {len(staged_py)} staged .py file(s), none under --src-path {src_path!r} -- nothing scanned. "
            "Check the path (it is matched on whole /-separated segments).",
            file=sys.stderr,
        )
    return files or None


def _tool_installed(module: str) -> bool:
    """True when ``python -m <module>`` can be imported; a missing tool exits 1 like a finding, so probe first."""
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):  # best-effort: an unprobeable tool counts as not installed; main() prints the skip line
        return False


def main(argv: "Optional[Sequence[str]]" = None) -> int:
    """Run bandit at medium severity and above on the staged source files and print the findings as warnings; exits 0 even when it finds something."""
    args = list(sys.argv[1:] if argv is None else argv)
    wrong = wrong_options(args, "--src-path")
    if wrong:
        return usage_error("bandit-warn", wrong)
    files = resolve_src_files(args, "bandit-warn")
    if not files:
        return 0
    if not _tool_installed("bandit"):
        print("[bandit-warn] skipped: bandit is not installed (pip install bandit); nothing was scanned.", file=sys.stderr)
        return 0
    cmd = [sys.executable, "-I", "-m", "bandit", "-ll", *files]
    try:
        code = subprocess.run(cmd, check=False, timeout=_TOOL_TIMEOUT_S).returncode
    except Exception as exc:  # bandit missing / any error -> warn, never block
        print(f"[bandit-warn] skipped: {exc}", file=sys.stderr)
        return 0
    if code not in (0, 1):  # bandit exits 1 for findings; anything else is bandit failing, which says nothing about the code (49-F12)
        print(f"[bandit-warn] bandit itself failed (exit {code}); nothing was judged.", file=sys.stderr)
        return 0
    if code == 1:
        print(
            "\n[bandit-warn] The findings above are WARNINGS ONLY -- the commit is NOT blocked. "
            "This hook does not say whether CI runs bandit; check your own workflow for that.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    sys.exit(main())
