"""The standalone ``host-gate-lock`` package is a byte-for-byte copy of the modules in ``src/py_ci_shared`` and runs without them.

Hooks run ``python -m host_gate_lock`` so that another session's ``pip install`` of an older py-ci-shared cannot take the lock away. The package
therefore has to stay equal to the module the rest of the code and the tests exercise, and it has to work as a top-level module.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE = REPO_ROOT / "packages" / "host_gate_lock"
SOURCE = REPO_ROOT / "src" / "py_ci_shared"


@pytest.mark.parametrize("name", ["host_gate_lock.py", "host_load.py"])
def test_the_package_copy_equals_the_source_module(name: str) -> None:
    assert (PACKAGE / name).read_bytes() == (SOURCE / name).read_bytes(), f"copy {name} into packages/host_gate_lock after editing it"


def test_the_package_declares_exactly_the_two_modules_and_no_dependency() -> None:
    text = (PACKAGE / "pyproject.toml").read_text(encoding="utf-8")
    assert 'py-modules = ["host_gate_lock", "host_load"]' in text and "dependencies = []" in text


def _run(args: list[str], lock_dir: Path) -> "subprocess.CompletedProcess[str]":
    env = {**os.environ, "PYTHONPATH": str(PACKAGE), "AUTOPSIA_GATE_LOCK_DIR": str(lock_dir)}
    env.pop("AUTOPSIA_GATE_LOCK_TICKET", None)
    return subprocess.run([sys.executable, "-m", "host_gate_lock", *args], cwd=str(PACKAGE), env=env, capture_output=True, text=True, check=False, timeout=120)


def test_the_lock_runs_as_a_top_level_module(tmp_path: Path) -> None:
    done = _run(["--status"], tmp_path)
    assert done.returncode == 0 and "idle" in done.stdout


def test_the_headroom_wait_works_without_the_parent_package(tmp_path: Path) -> None:
    """The headroom import falls back from ``.host_load`` to ``host_load``; this runs that branch and the wrapped command."""
    marker = tmp_path / "ran"
    done = _run(["--min-headroom-gib", "0.001", "--", sys.executable, "-c", f"open(r'{marker}', 'w').close()"], tmp_path)
    assert done.returncode == 0, done.stderr
    assert marker.exists()
