"""The setup that the documents describe installs every tool that a git hook of this repository starts.

After the setup in CLAUDE.md every pre-push hook stopped with `No module named host_gate_lock`, and mypy was in no extra at all.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from py_ci_shared._toml_compat import tomllib
from py_ci_shared.tool_versions import MYPY_VERSION

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = ("CLAUDE.md", "README.md", ".pre-commit-config.yaml")
#: The distribution of a module that is not called like it.
DISTRIBUTIONS = {"xdist": "pytest-xdist"}


def _project(folder: Path) -> dict:
    return tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def _hook_tools() -> "dict[str, list[str]]":
    """Each distribution whose module a hook starts, also behind the ``--`` of the lock, and the ids of those hooks."""
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    tools: "dict[str, list[str]]" = {}
    for hook in (hook for repo in config["repos"] if repo["repo"] == "local" for hook in repo["hooks"]):
        modules = [m.split(".")[0] for m in re.findall(r"python -m ([\w.]+)", hook["entry"])]
        for module in [*modules, *(["xdist"] if " -n " in hook["entry"] else [])]:
            tools.setdefault(DISTRIBUTIONS.get(module, module.replace("_", "-")), []).append(hook["id"])
    return tools


def _installed_by(text: str) -> "set[str]":
    """The distributions that the ``pip install -e`` commands of *text* bring for a checkout of this repository."""
    found: "set[str]" = set()
    for target, extra in re.findall(r"pip install -e \"?([\w./]+)(?:\[(\w+)\])?", text):
        project = _project(ROOT / target)
        wanted = [*project.get("dependencies", []), *(project["optional-dependencies"][extra] if extra else [])]
        found |= {project["name"], *(re.split(r"[^\w.-]", requirement, maxsplit=1)[0] for requirement in wanted)}
    return {name.lower().replace("_", "-") for name in found}


@pytest.mark.parametrize("document", DOCUMENTS)
def test_the_documented_setup_installs_what_the_hooks_start(document: str):
    tools = _hook_tools()
    assert {"host-gate-lock", "mypy", "pytest", "pytest-xdist", "ruff", "py-ci-shared"} <= set(tools), "the search for the tools lost its subject"
    installed = _installed_by((ROOT / document).read_text(encoding="utf-8"))
    missing = {tool: hooks for tool, hooks in tools.items() if tool not in installed}
    assert missing == {}, f"the `pip install -e` lines in {document} leave these hooks without their tool"


def test_the_mypy_of_the_dev_extra_is_the_one_that_ci_runs():
    pins = [r for r in _project(ROOT)["optional-dependencies"]["dev"] if r.startswith("mypy")]
    assert pins == [f"mypy=={MYPY_VERSION}; python_version >= '3.10'"]
