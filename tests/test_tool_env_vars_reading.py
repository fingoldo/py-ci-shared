"""``tool_config_env_vars_set_in_every_tool_job``: what counts as a test that starts the tool, and how a pytest command is read."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.tool_config_env_vars_set_in_every_tool_job import find_tool_config_env_vars_set_in_every_tool_job

WORKFLOW = "on: push\njobs:\n  tests:\n    runs-on: ubuntu-latest\n    steps:\n      - run: |\n          pytest {}\n"


def _count(tmp_path: Path, command: str, test_source: str) -> int:
    (tmp_path / "pyproject.toml").write_text('[tool.ruff]\nextend = "$SHARED/ruff.toml"\n', encoding="utf-8")
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "ci.yml").write_text(WORKFLOW.format(command), encoding="utf-8")
    for folder, source in (("tests/unit", "def test_a():\n    pass\n"), ("tests/meta", test_source)):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "test_x.py").write_text(source, encoding="utf-8")
    return len(find_tool_config_env_vars_set_in_every_tool_job(tmp_path))


RUNS_RUFF = "import subprocess\n\ndef test_a():\n    subprocess.run(['ruff', 'check'])\n"


def test_paths_on_a_continuation_line_narrow_the_tree(tmp_path: Path) -> None:
    assert _count(tmp_path, "-q \\\n            tests/unit/test_x.py", RUNS_RUFF) == 0


def test_an_isolated_run_needs_no_variable(tmp_path: Path) -> None:
    assert _count(tmp_path, "", RUNS_RUFF.replace("'check'", "'check', '--isolated'")) == 0


@pytest.mark.parametrize(
    "source", ["from py_ci_shared.timezone_honest import assert_timezone_honest\n", "from py_ci_shared import timezone_honest\n"], ids=["module", "package"]
)
def test_a_test_that_imports_a_gate_that_starts_the_tool_counts(tmp_path: Path, source: str) -> None:
    assert _count(tmp_path, "", source) == 1
