"""The visit cache knows a gate by the same name in every process.

A set among the settings of a gate, a default ``repr`` with an address in it or a value made anew in each run gives the gate another name in the next process: it is
then remembered every time and found never, which no test of one process sees and which costs a large repository its whole second run.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def _identities(folder: Path, home: Path, seed: str) -> "list[str]":
    """Of a first run: a gate that finds all it needs in a cache asks for no identity."""
    home.mkdir()
    env = {**os.environ, "PYTHONHASHSEED": seed, "HOME": str(home), "USERPROFILE": str(home), "PYTHONIOENCODING": "utf-8"}
    env.pop("PY_CI_SHARED_NO_CACHE", None)
    done = subprocess.run([sys.executable, str(Path(__file__).with_name("_gate_identities.py")), str(folder)], env=env, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr[-3000:]
    return sorted(line for line in done.stdout.splitlines() if len(line.rpartition(" ")[2]) == 64)


def test_every_gate_is_known_by_one_name_in_every_process(tmp_path: Path) -> None:
    first, second = (_identities(tmp_path / "repos", tmp_path / f"home{seed}", seed) for seed in ("1", "2"))
    assert len({line.partition(" ")[0] for line in first}) > 150, "the gates were not judged at all"
    other = sorted({line.partition(" ")[0] for line in set(first) ^ set(second)})
    assert not other, f"another process does not find what these gates left in the cache: {other}; is a set, an address or a time among their settings?"
