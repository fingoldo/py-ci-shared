"""Tests for py_ci_shared.required_variables_are_called_required."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.required_variables_are_called_required import assert_required_variables_are_called_required, find_required_called_optional


def _corpus(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode())
    return tmp_path


DOCKERFILE = 'FROM scratch\nCOPY deploy/start.sh /start.sh\nCMD ["/start.sh"]\n'
START = """#!/bin/sh
: "${API_KEY:?is not set}"
if [ -n "$BASE" ]; then
  if [ -z "${API_ORIGIN:-}" ]; then
    echo "API_ORIGIN is unset" >&2
    exit 1
  fi
fi
[ -z "$PORT_NUMBER" ] && exit 2
if [ -z "$LOG_LEVEL" ]; then
  LOG_LEVEL=info
fi
[ -z "$DONE_ALREADY" ] && exit 0
"""


def _found(tmp_path: Path, name: str, text: str, start: str = START) -> list[tuple[int, str]]:
    root = _corpus(tmp_path, {"Dockerfile": DOCKERFILE, "deploy/start.sh": start, name: text})
    return [(f.line, f.message.split(" of ")[1].split(",")[0]) for f in find_required_called_optional(root, use_git=False)]


@pytest.mark.parametrize(
    ("name", "text", "line", "variable"),
    [
        ("railway.toml", "# API_ORIGIN is a RUNTIME variable, for the CSP.\n# It is read at the start.\n# Empty is valid.\n", 3, "API_ORIGIN"),
        (".env.example", "# optional\nAPI_KEY=\n", 1, "API_KEY"),
        (".env.example", "LOG_LEVEL=info\n# Optional: the key.\nAPI_KEY=\n", 2, "API_KEY"),
        ("README.md", "`PORT_NUMBER` defaults to 80.\n", 1, "PORT_NUMBER"),
        ("README.md", "`LOG_LEVEL` may be empty, `API_KEY` can be left empty.\n", 1, "API_KEY"),
    ],
)
def test_a_demanded_variable_that_is_called_optional(tmp_path, name, text, line, variable):
    assert _found(tmp_path, name, text) == [(line, variable)]
    with pytest.raises(BaseException, match=variable):
        assert_required_variables_are_called_required(tmp_path, use_git=False)


@pytest.mark.parametrize(
    "text",
    [
        "`LOG_LEVEL` is optional, and `DONE_ALREADY` may be empty.\n",
        "`API_KEY` is not optional.\n",
        "API_KEY=1\n# optional\nLOG_LEVEL=\n",
        "`API_KEY` is read at the start.\n\nThe port is optional.\n",
        "`API_KEY` is read.\nOne.\nTwo.\nThree.\nThe port is optional.\n",
        "`API_KEY` has to be set. `LOG_LEVEL` is optional.\n",
    ],
)
def test_the_words_belong_to_the_nearest_variable(tmp_path, text):
    assert _found(tmp_path, "README.md", text) == []
    assert_required_variables_are_called_required(tmp_path, use_git=False)


def test_a_script_that_the_start_script_calls_counts(tmp_path):
    _corpus(tmp_path, {"deploy/env.sh": ': "${DEEP_KEY:?}"\n', "tool/other.sh": ': "${LOCAL_KEY:?}"\n'})
    text = "`DEEP_KEY` is optional.\n\n`LOCAL_KEY` is optional.\n"
    assert _found(tmp_path, "README.md", text, start="#!/bin/sh\n. /env.sh\n") == [(1, "DEEP_KEY")]


def test_no_start_script_proves_nothing(tmp_path):
    with pytest.raises(BaseException, match="required_variables_are_called_required"):
        assert_required_variables_are_called_required(_corpus(tmp_path, {"README.md": "x\n"}), use_git=False)
