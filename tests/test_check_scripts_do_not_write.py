"""Tests for py_ci_shared.check_scripts_do_not_write."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.check_scripts_do_not_write import assert_check_scripts_do_not_write, find_writing_checks


def _corpus(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode())
    return tmp_path


def _found(tmp_path: Path, name: str, text: str) -> list[int]:
    root = _corpus(tmp_path, {"test/fixtures/api.json": "{}\n", name: text})
    return [f.line for f in find_writing_checks(root, use_git=False)]


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("curl https://x.test > test/fixtures/api.json\n", 1),
        ('ROOT="$(cd "$(dirname "$0")/.." && pwd)"\nOUT="$ROOT/test/fixtures"\ncp /tmp/a "$OUT/api.json"\n', 3),
        ('cd "$(git rev-parse --show-toplevel)"\nmake_it | tee test/fixtures/api.json\n', 2),
        ("sed -i 's/a/b/' test/fixtures/api.json\n", 1),
        ("mv a test/fixtures\n", 1),
        ('if [ "$1" = --record ]; then\n  echo\nfi\necho > test/fixtures/api.json\n', 4),
    ],
)
def test_a_shell_check_that_writes(tmp_path, text, line):
    assert _found(tmp_path, "tool/check-api.sh", text) == [line]
    with pytest.raises(BaseException, match="check-writes-tracked-file"):
        assert_check_scripts_do_not_write(tmp_path, use_git=False)


@pytest.mark.parametrize(
    "text",
    [
        'WORK="$(mktemp -d)"\ncurl https://x.test > "$WORK/api.json"\ncmp "$WORK/api.json" test/fixtures/api.json\n',
        'if [ "$1" = --record ]; then\n  cp a test/fixtures/api.json\nfi\n',
        'case "$1" in\n  --update) cp a test/fixtures/api.json ;;\n  *) cmp a b ;;\nesac\n',
        '[ "$1" = --fix ] && cp a test/fixtures/api.json\n',
        "echo done > /dev/null 2>&1\necho note > build/new.txt\ncat < test/fixtures/api.json\n",
    ],
)
def test_a_shell_check_that_compares_or_was_asked_to_write(tmp_path, text):
    assert _found(tmp_path, "tool/check-api.sh", text) == []
    assert_check_scripts_do_not_write(tmp_path, use_git=False)


def test_a_python_check(tmp_path):
    head = 'import sys\nfrom pathlib import Path\nROOT = Path(__file__).resolve().parent.parent\nAPI = ROOT / "test" / "fixtures" / "api.json"\n'
    assert _found(tmp_path, "tool/check_api.py", head + 'API.write_text("x")\n') == [5]
    assert _found(tmp_path, "tool/check_api.py", head + 'with open(API, "w") as f:\n    f.write("x")\n') == [5]
    assert _found(tmp_path, "tool/check_api.py", head + 'if "--write" in sys.argv:\n    API.write_text("x")\n') == []
    assert _found(tmp_path, "tool/check_api.py", head + "print(API.read_text(), open(API))\n") == []


def test_only_scripts_called_check_are_read(tmp_path):
    write = "echo > test/fixtures/api.json\n"
    assert _found(tmp_path, "tool/record-api.sh", write) == []
    assert _found(tmp_path, "other/check-api.sh", write) == []
    with pytest.raises(BaseException, match="check_scripts_do_not_write"):
        assert_check_scripts_do_not_write(tmp_path, use_git=False)
