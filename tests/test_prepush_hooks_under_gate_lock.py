"""This repository's own heavy pre-push hooks run behind the host gate lock.

Several sessions push to different repositories at once; a hook that starts mypy or a pytest run reserves commit for its whole address
space, and a dozen of them used up the Windows commit limit. A hook added without the lock puts that back, so this fails it: the fix is
``python -m py_ci_shared.wrap_prepush_hooks . --write --also "from py_ci_shared.cli import main"``.
"""

from __future__ import annotations

from pathlib import Path

from py_ci_shared.wrap_prepush_hooks import assert_pre_push_hooks_under_lock

REPO_ROOT = Path(__file__).resolve().parents[1]
# run-all-self starts a Python one-liner, which names no heavy program, so it is named here.
_ALSO = ("from py_ci_shared.cli import main",)


def test_every_heavy_pre_push_hook_is_behind_the_host_gate_lock() -> None:
    assert_pre_push_hooks_under_lock(REPO_ROOT / ".pre-commit-config.yaml", also=_ALSO)
