"""The judge of tests/test_pytest_config.py, started as a program of its own: runs pytest's collection over small projects and prints what it loaded.

``python _pytest_judge.py PROJECTS.json``, where the file holds a list of ``{"root", "cwd", "args", "addopts"}``. The answer is a JSON list of
``{"files", "conftests", "code", "output"}`` in the same order, on the last line."""

from __future__ import annotations

import io
import json
import os
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest


class _Recorder:
    """Notes every test file that is collected and every conftest that is loaded."""

    def __init__(self) -> None:
        self.files: "set[Path]" = set()
        self.conftests: "set[Path]" = set()

    def pytest_plugin_registered(self, plugin: Any) -> None:
        name = getattr(plugin, "__file__", None)
        if name and Path(name).name == "conftest.py":
            self.conftests.add(Path(name).resolve())

    def pytest_collectstart(self, collector: Any) -> None:
        if isinstance(collector, pytest.File) and not isinstance(collector, pytest.Package):
            self.files.add(Path(collector.path).resolve())


def _plugins(args: "list[str]") -> "list[str]":
    """No plugin is loaded by itself; the two whose options a sample uses are named."""
    named = {"-n0": "xdist.plugin", "--cov": "pytest_cov.plugin"}
    return [word for option, plugin in named.items() if any(arg.startswith(option) for arg in args) for word in ("-p", plugin)]


def judged(root: Path, cwd: Path, args: "list[str]", addopts: str) -> "dict[str, Any]":
    recorder = _Recorder()
    modules, path = set(sys.modules), list(sys.path)
    os.environ["PYTEST_ADDOPTS"] = addopts
    os.chdir(cwd)
    said = io.StringIO()
    before = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = said
    try:
        code = pytest.main([*_plugins(args), "-p", "no:cacheprovider", *args, "--collect-only"], plugins=[recorder])
    finally:
        if sys.stdout is said:  # restored only while it is still ours
            sys.stdout = before[0]
        if sys.stderr is said:
            sys.stderr = before[1]
        os.chdir(root.anchor)
        sys.path[:] = path
        for name in set(sys.modules) - modules:  # the next project has a conftest and tests of the same names
            if _is_below(sys.modules[name], root):
                del sys.modules[name]
    return {
        "files": _shown((file for file in recorder.files if file.name != "conftest.py"), root),
        "conftests": _shown(recorder.conftests, root),
        "code": int(code),
        "output": said.getvalue()[-2000:],
    }


def _is_below(module: Any, root: Path) -> bool:
    places = [getattr(module, "__file__", None) or "", *(str(place) for place in getattr(module, "__path__", []))]
    return any(place.startswith(str(root)) for place in places)


def _shown(found: "Iterable[Path]", root: Path) -> "list[str]":
    return sorted(path.relative_to(root).as_posix() for path in found if path.is_relative_to(root))


if __name__ == "__main__":
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    projects = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    sys.stdout.write(json.dumps([judged(Path(one["root"]).resolve(), Path(one["cwd"]).resolve(), one["args"], one["addopts"]) for one in projects]) + "\n")
