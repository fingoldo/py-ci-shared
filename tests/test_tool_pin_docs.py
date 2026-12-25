"""A tool version written out in CLAUDE.md or self-ci.yml is the one ``tool_versions.py`` pins.

CLAUDE.md once told contributors to lint with ``ruff@0.16.1`` while CI ran 0.16.10, so a local pass could fail in CI."""

from __future__ import annotations

import re
from pathlib import Path

from py_ci_shared.tool_versions import BLACK_VERSION, MYPY_VERSION, RUFF_VERSION

REPO = Path(__file__).resolve().parents[1]


def test_claude_md_names_the_pinned_ruff_and_black():
    text = (REPO / "CLAUDE.md").read_text(encoding="utf-8")
    ruff = set(re.findall(r"ruff@(\d[\w.]*)", text))
    black = set(re.findall(r"black==(\d[\w.]*)", text))
    assert black == {BLACK_VERSION}, f"CLAUDE.md names black {sorted(black)}, tool_versions.BLACK_VERSION is {BLACK_VERSION}"
    assert ruff <= {RUFF_VERSION}, f"CLAUDE.md names ruff {sorted(ruff)}, tool_versions.RUFF_VERSION is {RUFF_VERSION}"


def test_self_ci_installs_the_pinned_mypy():
    text = (REPO / ".github" / "workflows" / "self-ci.yml").read_text(encoding="utf-8")
    assert set(re.findall(r"mypy==([\d.]+)", text)) == {MYPY_VERSION}


def test_the_reusable_mypy_workflows_default_to_the_pinned_mypy():
    """46-F19: the mypy pin is written in three places; the two reusable workflows' ``mypy-version`` defaults must match too."""
    import yaml

    for name in ("mypy-beachhead.yml", "mypy-full.yml"):
        workflow = yaml.safe_load((REPO / ".github" / "workflows" / name).read_text(encoding="utf-8"))
        triggers = workflow.get("on") or workflow[True]
        default = str(triggers["workflow_call"]["inputs"]["mypy-version"]["default"])
        assert default == MYPY_VERSION, f"{name} defaults mypy-version to {default}, tool_versions.MYPY_VERSION is {MYPY_VERSION}"


def test_self_ci_never_runs_an_unpinned_black():
    """46-F20: a bare ``uvx black`` resolves whatever black is newest on PyPI at run time; every black run pins BLACK_VERSION."""
    text = (REPO / ".github" / "workflows" / "self-ci.yml").read_text(encoding="utf-8")
    assert not re.search(r"uvx black(?!==)", text), "self-ci.yml runs an unpinned black; use BLACK_CMD=uvx black==$BLACK_VERSION"


def _tool_files() -> "dict[str, str]":
    """The files besides the constraints that install or start a tool, with their text."""
    found = [REPO / "pyproject.toml", REPO / ".pre-commit-config.yaml", REPO / "src/py_ci_shared/tool_versions.py"]
    found += [*(REPO / ".github" / "workflows").glob("*.yml"), *(REPO / ".github" / "scripts").glob("*.py")]
    return {path.relative_to(REPO).as_posix(): path.read_text(encoding="utf-8") for path in found}


def test_the_update_bot_leaves_alone_what_is_pinned_in_a_second_place():
    """46-U4: the bot moved ruff in dev.txt alone, the ``[dev]`` extra kept the old version, and its pull request could not install."""
    import yaml

    config = yaml.safe_load((REPO / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    (channel,) = [update for update in config["updates"] if update["package-ecosystem"] == "pip"]
    assert channel["directory"] == "/.github/constraints"
    ignored = {entry["dependency-name"] for entry in channel["ignore"]}
    twice = {
        name
        for name in {*_pins("dev.txt"), *_pins("runtime.txt")}
        if any(re.search(rf"(?i:\b{name}==\d)|^{name.upper()}_VERSION = ", text, re.MULTILINE) for text in _tool_files().values())
    }
    assert twice == ignored, "pinned in a constraints file and elsewhere too, so only a person can move it: list it under `ignore` in dependabot.yml"


def test_a_pinned_tool_is_never_started_without_its_version():
    """46-U11: ``uvx black`` in the local release script ran whatever black was newest on PyPI."""
    pattern = re.compile(rf"uvx ({'|'.join(sorted(_pins('dev.txt')))})(?!==|@)\b")
    commands = {name: re.sub(r"(?m)^\s*#.*$", "", text) for name, text in _tool_files().items()}  # the comments say why it must not be done
    assert [f"{name}: {match.group()}" for name, text in commands.items() for match in pattern.finditer(text)] == []


def _pins(name: str) -> dict:
    """The exact ``name==version`` pins of a constraints file, for Python 3.10 and later (a ``python_version < "3.10"`` line is the older interpreter's pin)."""
    lines = (REPO / ".github" / "constraints" / name).read_text(encoding="utf-8").splitlines()
    return dict(line.split(";")[0].strip().split("==", 1) for line in lines if "==" in line and 'python_version < "3.10"' not in line)


def test_the_dev_constraints_pin_the_verdict_tools_to_the_pinned_versions():
    """51-F5: the verdict tools are exact in dev.txt, equal to tool_versions and to runtime.txt, and the two installs use the file."""
    from py_ci_shared.tool_versions import BLACK_VERSION, MYPY_VERSION, RUFF_VERSION

    dev = _pins("dev.txt")
    runtime = _pins("runtime.txt")
    assert dev == {"pytest": runtime["pytest"], "black": BLACK_VERSION, "ruff": RUFF_VERSION, "mypy": MYPY_VERSION}
    for name in ("self-ci.yml", "release.yml"):
        assert ".github/constraints/dev.txt" in (REPO / ".github" / "workflows" / name).read_text(encoding="utf-8")
