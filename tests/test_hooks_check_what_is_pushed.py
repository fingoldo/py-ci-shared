"""Tests for py_ci_shared.hooks_check_what_is_pushed."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.hooks_check_what_is_pushed import assert_hooks_check_what_is_pushed, find_hooks_not_checking_what_is_pushed


def _found(tmp_path: Path, hooks: dict[str, str], scripts: "dict[str, str] | None" = None) -> list[tuple[str, int, str]]:
    folder = tmp_path / ".githooks"
    folder.mkdir(exist_ok=True)
    for name, text in hooks.items():
        (folder / name).write_bytes(("#!/bin/sh\n" + text).encode())
    paths = []
    for name, text in (scripts or {}).items():
        paths.append(tmp_path / name)
        paths[-1].write_bytes(text.encode())
    return [(f.path, f.line, f.rule) for f in find_hooks_not_checking_what_is_pushed(folder, scripts=paths)]


@pytest.mark.parametrize(
    "line",
    ["flutter analyze | grep 'error -'", "OUT=$(flutter test 2>&1 | tail -n 5)", "sh tool/check-dead.sh \\\n  | tee log.txt", "pytest -q | head"],
)
def test_an_exit_code_that_is_lost_in_a_pipe(tmp_path, line):
    assert _found(tmp_path, {}, {"a.sh": line + "\n"}) == [("a.sh", 1, "dropped-exit-code")]
    assert _found(tmp_path, {}, {"a.sh": "set -euo pipefail\n" + line + "\n"}) == []
    assert _found(tmp_path, {}, {"a.sh": "# hook accepts: the text is only shown\n" + line + "\n"}) == []


def test_a_pipe_that_feeds_a_check_loses_nothing(tmp_path):
    fine = "git ls-files -z | xargs -0 ruff check\nflutter analyze || exit 1\n# flutter test | grep x\n"
    assert _found(tmp_path, {"pre-commit": fine}) == []


def test_a_push_checked_on_the_working_tree(tmp_path):
    assert _found(tmp_path, {"pre-push": "echo go\nflutter test\n"}) == [(".githooks/pre-push", 3, "working-tree-checked")]
    for known in ["git diff --quiet HEAD", 'test -z "$(git status --porcelain)"', "python tool/check_pushed_state.py", "git worktree add x"]:
        assert _found(tmp_path, {"pre-push": known + "\nflutter test\n"}) == []
    assert _found(tmp_path, {"pre-push": "echo go\n"}) == []


def test_a_renamed_file_is_checked_too(tmp_path):
    line = "git diff --cached --name-only --diff-filter={} | xargs ruff check\n"
    assert _found(tmp_path, {"pre-commit": line.format("ACM")}) == [(".githooks/pre-commit", 2, "renames-left-out")]
    assert _found(tmp_path, {"pre-commit": line.format("ACMR")}) == []
    assert _found(tmp_path, {"pre-commit": line.format("D")}) == []


def test_a_release_with_the_shortcut_of_a_draft(tmp_path):
    text = 'git status --porcelain\nif [ -z "${SKIP_TESTS:-}" ]; then flutter test; fi\n[ "$SKIP_TESTS" ] && echo skipped\n'
    assert _found(tmp_path, {"pre-push": text}) == [(".githooks/pre-push", 3, "release-can-skip")]
    assert _found(tmp_path, {"pre-push": text + "grep refs/tags/ refs && unset SKIP_TESTS\n"}) == []


def test_only_shell_is_read_and_there_has_to_be_a_hook(tmp_path):
    folder = tmp_path / ".githooks"
    folder.mkdir()
    (folder / "pre-push").write_bytes(b"#!/usr/bin/env python\nflutter test | grep x\n")
    assert find_hooks_not_checking_what_is_pushed(folder) == []
    with pytest.raises(BaseException, match="0"):
        assert_hooks_check_what_is_pushed(folder)
