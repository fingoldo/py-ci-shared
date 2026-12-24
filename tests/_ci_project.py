"""The sample project of the CI install tests: package ``mypkg``, whose entry ``mypkg.nightly`` imports what only the extra ``signal`` installs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Optional, Union

import yaml

PYPROJECT = """[project]
name = "mypkg"
version = "0.1.0"
dependencies = ["numpy>=1.20"]

[project.optional-dependencies]
dev = ["pytest"]
signal = ["pywavelets"]
db = ["zstandard"]
all = ["mypkg[signal,db]"]

[dependency-groups]
dev = ["pytest", "ruff"]
"""
PACKAGE = {
    "mypkg/__init__.py": "",
    "mypkg/nightly.py": "from . import features\n\n\ndef main():\n    return features.transform([1])\n",
    "mypkg/features.py": "import numpy\nimport pywt\n\n\ndef transform(x):\n    return pywt.dwt(numpy.asarray(x), 'haar')\n",
}
DEV = 'pip install -e ".[dev]"'  # what the job has installed when nothing gives it the extra
NIGHTLY = "python -m mypkg.nightly"
WORKFLOW = ".github/workflows/nightly.yml"

#: One step of a job: the script it runs, or the step written out.
Step = Union[str, Mapping[str, Any]]


def workflow(jobs: Mapping[str, Sequence[Step]], *, top: Optional[Mapping[str, Any]] = None, **job: Any) -> str:
    """The text of a workflow with *jobs* (name -> steps) on Ubuntu with Python 3.11; *job* holds more keys for each of them, *top* for the file."""
    first: list[Step] = [{"uses": "actions/checkout@v4"}, {"uses": "actions/setup-python@v5", "with": {"python-version": "3.11"}}]
    body = {
        name: {"runs-on": "ubuntu-latest", **job, "steps": [{"run": step} if isinstance(step, str) else dict(step) for step in [*first, *steps]]}
        for name, steps in jobs.items()
    }
    return yaml.safe_dump({"name": "nightly", "on": ["push"], **(top or {}), "jobs": body}, sort_keys=False)


def write(root: Path, files: Mapping[str, Union[str, bytes]]) -> Path:
    """Put *files* (path -> content) below *root*, which is returned."""
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return root


def project(
    root: Path, steps: Sequence[Step], files: Optional[Mapping[str, Union[str, bytes]]] = None, *, pyproject: str = PYPROJECT, **more: Any
) -> Path:
    """The sample project below *root*, with *files* laid over it and one job ``nightly`` of *steps*; *more* goes to :func:`workflow`."""
    return write(root, {**PACKAGE, "pyproject.toml": pyproject, WORKFLOW: workflow({"nightly": steps}, **more), **(files or {})})
