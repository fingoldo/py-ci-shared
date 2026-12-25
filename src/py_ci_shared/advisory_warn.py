#!/usr/bin/env python
"""Warn-only advisory-taste check for the pre-commit hook.

Runs mccabe complexity (``ruff check --select C90``, matching the CI step) over the staged
Python files under the project's source path, plus ``pip-audit`` (dependency CVE feed) once per
invocation that has staged source files. Exits 0 whatever it finds -- mirrors lint-advisory.yml's own
posture exactly: complexity is a design-taste signal rather than a correctness bug, and a CVE feed's fix
isn't always on your own timeline, so neither ever blocks a commit in CI either. Only a command line it
cannot use (an unknown option, ``--src-path`` without a value) exits 2.

Never blocks the commit and never rewrites anything.

Shared across projects via the py-ci-shared package. The source-path filter comes from a
``--src-path`` CLI argument (``--src-path src/mlframe`` or ``--src-path=src/mlframe``) or, if absent,
the PY_CI_SHARED_SRC_PATH env var -- same convention and same segment-wise matching as bandit_warn.py.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from typing import Optional

from ._core.command_line import usage_error, wrong_options
from .bandit_warn import _tool_installed, resolve_src_files

__all__ = ["main"]

_TOOL_TIMEOUT_S = 600  # a hung tool must not hang the hook; this runner is warn-only, so an expiry is reported as "skipped"
_PIP_AUDIT_TIMEOUT_S = 900  # pip-audit asks the network for every installed package


def _found(module: str, args: "list[str]", timeout: int) -> bool:
    """Run ``python -m`` *module* and tell whether it found something. One that is missing or fails to run says so on stderr, and the others still run."""
    name = module.replace("_", "-")
    if not _tool_installed(module):
        print(f"[advisory-warn] skipped {name}: {module} is not installed (pip install {name}); nothing was scanned.", file=sys.stderr)
        return False
    # Windows' default console codepage (cp1251/cp437/...) can't encode characters some tools print
    # (pip-audit's own report formatter includes non-ASCII glyphs) -- forcing PYTHONIOENCODING=utf-8
    # on the child process avoids a crash that would otherwise look like this hook itself is broken.
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    try:
        return subprocess.run([sys.executable, "-I", "-m", module, *args], env=env, check=False, timeout=timeout).returncode != 0
    except Exception as e:  # one bad command must not skip checking the rest; any error -> warn, never block
        print(f"[advisory-warn] skipped {name}: {e}", file=sys.stderr)
        return False


def main(argv: "Optional[Sequence[str]]" = None) -> int:
    """Run ruff and pip-audit for the staged source files and print what they find as warnings; a finding never fails the commit."""
    args = list(sys.argv[1:] if argv is None else argv)
    wrong = wrong_options(args, "--src-path")
    if wrong:
        return usage_error("advisory-warn", wrong)
    files = resolve_src_files(args, "advisory-warn")
    # A commit that stages no source file (README only, tests only) runs nothing: pip-audit goes to the network
    # and its result does not depend on the commit, so there is no reason to pay for it here.
    if not files:
        return 0

    # Same select as lint-blocking's `--ignore C901`-excluded complexity plus lint-advisory's own
    # unrestricted "Run ruff (full - advisory)" step: full configured select/ignore from
    # pyproject.toml with NOTHING ignored, so anything C901 (blocking) hides also surfaces here.
    warned = _found("ruff", ["check", *files], _TOOL_TIMEOUT_S)
    warned |= _found("ruff", ["check", "--select", "C90", "--statistics", *files], _TOOL_TIMEOUT_S)

    # pip-audit scans the whole installed environment, not per-file, so it runs once regardless of
    # which files changed (unlike the complexity check above) -- same as lint-advisory.yml's own
    # single per-run step.
    warned |= _found("pip_audit", ["--desc"], _PIP_AUDIT_TIMEOUT_S)

    if warned:
        print(
            "\n[advisory-warn] The findings above are WARNINGS ONLY -- the commit is NOT blocked. "
            "This hook does not say whether CI runs these checks; check your own workflow for that (49-F13).",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    sys.exit(main())
