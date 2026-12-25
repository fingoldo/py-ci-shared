"""Tests for py_ci_shared.command_parity."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.command_parity import assert_command_parity, find_command_differences

DOCKERFILE = "FROM scratch\nRUN flutter build web --release --wasm \\\n    -O4 --dart-define=A=$A\n"


def _found(tmp_path: Path, name: str, text: str, **options) -> list[tuple[int, str]]:
    for rel, body in {"Dockerfile": DOCKERFILE, name: text}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(body, encoding="utf-8")
    return [(f.line, f.message) for f in find_command_differences(tmp_path, use_git=False, **options)]


@pytest.mark.parametrize(
    ("name", "text", "line", "words"),
    [
        ("e2e/package.json", '{"scripts": {\n"build": "cd .. && flutter build web --release"}}\n', 2, "without --wasm, without -O4"),
        ("README.md", "`flutter build web --wasm -O2`\n", 1, "without -O4, with -O2"),
        ("tool/a.sh", "echo\nflutter build web \\\n  --wasm --csp -O4\n", 2, "with --csp"),
    ],
)
def test_a_build_with_other_flags(tmp_path, name, text, line, words):
    assert _found(tmp_path, name, text) == [(line, f"flutter build web {words}, unlike Dockerfile")]
    with pytest.raises(BaseException, match="command-differs"):
        assert_command_parity(tmp_path, use_git=False)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("tool/a.sh", "flutter build web -O4 --wasm --output /tmp/x --dart-define=B=1\n"),
        ("README.md", "`flutter build web` writes the page.\n"),
        ("README.md", "flutter build apk --debug\n"),
        ("tool/a.sh", "# command differs: the browser of the test has no WebAssembly\nflutter build web --release\n"),
        ("CHANGELOG.md", "flutter build web --release\n"),
        ("test/a_test.dart", "const text = 'flutter build web --release';\n"),
    ],
)
def test_the_same_build_or_no_build(tmp_path, name, text):
    assert _found(tmp_path, name, text) == []


def test_a_family_the_project_declares(tmp_path):
    families = {r"uvicorn backend\.api": ["ENABLE_DOCS=1"]}
    text = "echo 'start it: uvicorn backend.api'\nENABLE_DOCS=1 \\\n  uvicorn backend.api\n"
    assert _found(tmp_path, "tool/a.sh", text, families=families) == [(1, r"a command that matches `uvicorn backend\.api` lacks ENABLE_DOCS=1")]


def test_an_empty_folder_proves_nothing(tmp_path):
    with pytest.raises(BaseException, match="command_parity"):
        assert_command_parity(tmp_path, use_git=False)
