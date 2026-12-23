"""``scripts/profile_code_audit.py`` profiles the run that a gate makes, and leaves the caches of the user alone."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _profile(home: Path, *args: str) -> "subprocess.CompletedProcess[str]":
    env = {**os.environ, "PYTHONPATH": str(REPO / "src"), "USERPROFILE": str(home), "HOME": str(home), "PYTHONIOENCODING": "utf-8"}
    command = [sys.executable, str(REPO / "scripts" / "profile_code_audit.py"), *args]
    return subprocess.run(command, env=env, cwd=home, capture_output=True, text=True, encoding="utf-8", timeout=240)


def test_it_profiles_the_production_run_and_marks_the_opt_in_scanners(tmp_path):
    package, home = tmp_path / "pkg", tmp_path / "home"
    (package / "legacy").mkdir(parents=True)
    home.mkdir()
    (package / "a.py").write_text("def load(path):\n    try:\n        return open(path)\n    except Exception:\n        return None\n", encoding="utf-8")
    (package / "legacy" / "b.py").write_text("x = 1\n", encoding="utf-8")
    result = _profile(home, str(package))
    assert result.returncode == 0, result.stderr
    assert "walk: 1 files" in result.stdout  # legacy is left out unless the caller names other directories
    for part in ("PRODUCTION RUN", "run_all_checked", "EACH SCANNER ALONE", "  default run: ", "  opt-in: "):
        assert part in result.stdout, part
    assert not list(home.rglob("*.json")), "a remembered result would make the next run a replay of 0.02 s"


def test_a_directory_that_is_not_there_is_a_usage_error(tmp_path):
    result = _profile(tmp_path, str(tmp_path / "absent"))
    assert (result.returncode, result.stdout) == (2, "")
    assert "usage" in result.stderr
