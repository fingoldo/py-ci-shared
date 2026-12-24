"""_workflow_reader: the YAML of a workflow with its line numbers, its expressions, the matrix and the runner of a job."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pytest
import yaml

from py_ci_shared._shell_words import unknown
from py_ci_shared._workflow_reader import (
    UNKNOWN,
    LineDict,
    condition,
    evaluate,
    flat_context,
    load_yaml,
    matrix_contexts,
    runner_system,
    substituted,
    truth,
    yaml_problem,
)

# --------------------------------------------------------------------------------------------------------------------
# YAML


def test_a_mapping_knows_its_line_and_those_of_its_keys(tmp_path: Path) -> None:
    path = tmp_path / "ci.yml"
    path.write_bytes(b"\xef\xbb\xbfname: x\njobs:\n  test:\n    needs: [a]\n    steps:\n      - name: y\n        run: |\n          pytest\n")
    text, data = load_yaml(path)
    assert text.startswith("name: x")
    job = data["jobs"]["test"]
    assert isinstance(job, LineDict) and job.line == 4 and job.key_lines == {"needs": 4, "steps": 5}
    assert job["steps"][0].key_lines == {"name": 6, "run": 7}


def test_a_broken_file_is_named_with_the_line(tmp_path: Path) -> None:
    path = tmp_path / "ci.yml"
    path.write_text("name: x\njobs: [unclosed\nmore: 1\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError) as raised:
        load_yaml(path)
    line, message = yaml_problem(raised.value)
    assert line == 3 and message.startswith("unparsable: ParserError: ")


# --------------------------------------------------------------------------------------------------------------------
# expressions

_CONTEXT = {
    **flat_context("matrix", {"os": "ubuntu-latest", "full": True, "none": None, "count": 3, "platform": {"target": "x64"}, "extras": ["dev", "signal"]}),
    "github.ref": "refs/heads/main",
    "github.event": {},
}


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("plain", "plain"),
        ("${{ matrix.os }}", "ubuntu-latest"),
        ("on ${{ matrix.os }}, ${{ matrix.count }} times", "on ubuntu-latest, 3 times"),
        ("${{ matrix.full }}", True),
        ("full=${{ matrix.full }}", "full=true"),
        ("${{ matrix.platform.target }}", "x64"),
        ("${{ matrix['os'] }}", "ubuntu-latest"),
        ("${{ matrix.extras[1] }}", "signal"),
        ("${{ MATRIX.OS }}", "ubuntu-latest"),
        ("${{ matrix.full && 'signal' || 'dev' }}", "signal"),
        ("${{ matrix.none && 'signal' || 'dev' }}", "dev"),
        ("${{ !matrix.full }}", False),
        ("${{ (matrix.count == 3) && matrix.os != 'windows-latest' }}", True),
        ("${{ 'A' == 'a' }}", True),
        ("${{ null == '' }}", True),
        ("${{ '10' > 9 }}", True),
        ("${{ matrix.count <= 2 }}", False),
        ("${{ 'it''s' }}", "it's"),
        ("${{ startsWith(github.ref, 'refs/heads/') }}", True),
        ("${{ endsWith(github.ref, '/main') }}", True),
        ("${{ contains(github.ref, 'HEADS') }}", True),
        ("${{ contains(matrix.extras, 'Signal') }}", True),
        ("${{ contains(fromJSON('[\"a\"]'), 'b') }}", False),
        ("${{ format('{1}-{0}', matrix.os, matrix.count) }}", "3-ubuntu-latest"),
        ("${{ join(matrix.extras) }}", "dev,signal"),
        ("${{ join(matrix.extras, '+') }}", "dev+signal"),
        ("${{ github.event.pull_request.number }}", None),  # a push has no pull request
        ("${{ secrets.TOKEN }}", UNKNOWN),
        ("with ${{ secrets.TOKEN }}", UNKNOWN),
        ("${{ secrets.TOKEN && false }}", False),
        ("${{ steps.a.outputs.b == 'x' || matrix.full }}", True),
        ("${{ hashFiles('uv.lock') }}", UNKNOWN),
        ("${{ matrix.os ? 1 }}", UNKNOWN),  # no expression
        ("${{ (matrix.os }}", UNKNOWN),
    ],
)
def test_a_value_is_what_github_makes_of_it(text: str, value: Any) -> None:
    found = evaluate(text, _CONTEXT)
    assert found is value if value is UNKNOWN or value is None or isinstance(value, bool) else found == value


def test_a_list_and_a_mapping_are_evaluated_by_element() -> None:
    assert evaluate({"a": ["${{ matrix.os }}", 1]}, _CONTEXT) == {"a": ["ubuntu-latest", 1]}


def test_the_text_of_a_script_keeps_a_marker_for_what_only_the_job_knows() -> None:
    assert substituted("pip install .[${{ matrix.extras[0] }}] ${{ matrix.none }}x", _CONTEXT) == "pip install .[dev] x"
    assert substituted("--key ${{ secrets.KEY }}", _CONTEXT) == f"--key {unknown('secrets.KEY')}"
    # the marker goes through a shell parser, so it holds nothing that a shell would act on
    assert substituted("${{ hashFiles('a') }}", _CONTEXT) == unknown("hashFiles_'a'_")
    assert substituted(3, _CONTEXT) == "3" and substituted(None, _CONTEXT) == ""


@pytest.mark.parametrize(
    ("value", "holds"),
    [
        ("matrix.full", True),
        ("${{ matrix.full }}", True),
        ("matrix.os == 'windows-latest'", False),
        ("always()", True),
        ("success() && matrix.count < 3", False),
        ("failure()", None),
        ("github.event_name == 'schedule'", None),
        ("false", False),
        (False, False),
        ("", False),
    ],
)
def test_the_condition_of_a_step(value: Any, holds: Optional[bool]) -> None:
    assert truth(condition(value, _CONTEXT)) is holds


# --------------------------------------------------------------------------------------------------------------------
# matrix and runner


def _rows(matrix: Any) -> list[dict[str, Any]]:
    """The jobs of a matrix, without the names that are empty."""
    contexts = matrix_contexts({"strategy": {"matrix": matrix}}, _CONTEXT)
    return [{name.partition(".")[2]: value for name, value in context.items() if value is not None} for context in contexts]


def test_the_include_example_of_githubs_documentation() -> None:
    matrix = """
fruit: [apple, pear]
animal: [cat, dog]
include:
  - color: green
  - color: pink
    animal: cat
  - fruit: apple
    shape: circle
  - fruit: banana
  - fruit: banana
    animal: cat
"""
    assert _rows(yaml.safe_load(matrix)) == [
        {"fruit": "apple", "animal": "cat", "color": "pink", "shape": "circle"},
        {"fruit": "apple", "animal": "dog", "color": "green", "shape": "circle"},
        {"fruit": "pear", "animal": "cat", "color": "pink"},
        {"fruit": "pear", "animal": "dog", "color": "green"},
        {"fruit": "banana"},
        {"fruit": "banana", "animal": "cat"},
    ]


def test_what_an_exclude_entry_names_in_part_goes() -> None:
    matrix = {"os": ["linux", "windows"], "python": ["3.11", "3.12"], "exclude": [{"os": "windows", "python": "3.11"}]}
    assert _rows(matrix) == [{"os": "linux", "python": "3.11"}, {"os": "linux", "python": "3.12"}, {"os": "windows", "python": "3.12"}]
    assert _rows({**matrix, "exclude": [{"os": "windows"}]}) == [{"os": "linux", "python": "3.11"}, {"os": "linux", "python": "3.12"}]


def test_a_key_of_some_rows_is_empty_for_the_others_and_a_key_of_none_is_unknown() -> None:
    first, second = matrix_contexts({"strategy": {"matrix": {"include": [{"extra": "dev"}, {"python": "3.12"}]}}}, {})
    assert evaluate("${{ matrix.python }}", first) is None and evaluate("${{ matrix.extra }}", second) is None
    assert evaluate("${{ matrix.gone }}", first) is UNKNOWN


def test_a_matrix_can_come_from_an_expression() -> None:
    assert _rows("${{ fromJSON('{\"os\": [\"a\", \"b\"]}') }}") == [{"os": "a"}, {"os": "b"}]
    assert _rows({"extra": "${{ matrix.extras }}"}) == [{"extra": "dev"}, {"extra": "signal"}]
    assert _rows({"platform": [{"target": "x64"}]}) == [{"platform": {"target": "x64"}, "platform.target": "x64"}]
    assert _rows("${{ fromJSON(needs.plan.outputs.matrix) }}") == [{}] == matrix_contexts({}, {})


def test_no_matrix_makes_more_jobs_than_github_would() -> None:
    assert len(_rows({"a": list(range(20)), "b": list(range(20)), "c": list(range(20))})) == 256


@pytest.mark.parametrize(
    ("job", "system"),
    [
        ({"runs-on": "ubuntu-latest"}, "linux"),
        ({"runs-on": "windows-2022"}, "win32"),
        ({"runs-on": "macos-14"}, "darwin"),
        ({"runs-on": ["self-hosted", "Linux", "X64"]}, "linux"),
        ({"runs-on": {"group": "big", "labels": ["windows-latest"]}}, "win32"),
        ({"runs-on": "${{ matrix.os }}"}, "linux"),
        ({"runs-on": "${{ inputs.runner }}"}, None),
        ({"runs-on": "self-hosted"}, None),
        ({"runs-on": "self-hosted", "container": "python:3.12"}, "linux"),
        ({}, None),
    ],
)
def test_the_system_that_a_job_runs_on(job: dict[str, Any], system: Optional[str]) -> None:
    assert runner_system(job, _CONTEXT) == system
