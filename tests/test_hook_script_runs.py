"""Tests for py_ci_shared.hook_script_runs."""

from __future__ import annotations

import pytest

from _working_bash import working_bash
from py_ci_shared.hook_script_runs import Command, assert_release_covers_push, commands_run_twice, recorded_commands, uncovered_commands

ANALYZE = Command("flutter", ("--fatal-infos",), ("analyze",))
META = Command("flutter", (), ("test", "test/meta"))
FILES = ["test/a_test.dart", "test/meta/b_test.dart"]


def test_what_a_script_starts(tmp_path):
    working_bash()
    repo = tmp_path / "it"
    (repo / "tool").mkdir(parents=True)
    (repo / "tool" / "check.sh").write_bytes(b'flutter analyze --fatal-infos\nif [ "${1:-}" = "--all" ]; then ruff check -q "a b.py"; fi\n')
    (repo / "pre-push").write_bytes(
        b"#!/bin/bash\nread -r ref\n[ \"$ref\" = main ] || exit 3\nbash tool/check.sh --all\nenv -u GIT_DIR flutter test -r expanded test/meta/\ndart --version | grep -q 'Dart 3'\n"
    )
    found = recorded_commands(repo, "pre-push", tmp_path / "run", paths=["tool"], stdin="main\n", stand_ins={"dart": "echo 'Dart 3'"})
    assert found == [ANALYZE, Command("ruff", (), ("check", "a b.py")), META, Command("dart", ("--version",), ())]
    with pytest.raises(AssertionError, match="ended with 3"):
        recorded_commands(repo, "pre-push", tmp_path / "second", paths=["tool"], stdin="other\n")
    with pytest.raises(AssertionError, match="docs is not in"):
        recorded_commands(repo, "pre-push", tmp_path / "third", paths=["docs"])


@pytest.mark.parametrize(
    ("release", "covered"),
    [
        (ANALYZE, True),
        (ANALYZE._replace(options=("--fatal-infos", "--fatal-warnings")), True),
        (ANALYZE._replace(options=()), False),
        (ANALYZE._replace(options=("--fatal-infos", "--no-fatal-warnings")), False),
        (ANALYZE._replace(arguments=("test",)), False),
    ],
)
def test_the_release_is_not_weaker(release, covered):
    assert (uncovered_commands([ANALYZE], [release]) == []) is covered


def test_paths():
    assert uncovered_commands([META], [Command("flutter", (), ("test",))]) == []
    assert uncovered_commands([META], [Command("flutter", (), ("test", "test"))]) == []
    assert uncovered_commands([META], [Command("flutter", (), ("test", "test/a_test.dart"))]) == [META]
    assert uncovered_commands([META], [Command("flutter", ("--exclude-tags=live",), ("test",))]) == [META]
    assert uncovered_commands([META], [ANALYZE], not_checks=["test/meta"]) == []


def test_nothing_twice():
    everything = Command("flutter", (), ("test",))
    assert commands_run_twice([META, everything], FILES) == ["test/meta/b_test.dart is run again by `flutter test`"]
    assert commands_run_twice([META, everything._replace(options=("--platform=chrome",))], FILES) == []
    assert commands_run_twice([Command("pytest", (), ()), Command("python", ("-m=pytest",), ("test",))], FILES) == []


def test_both_together():
    assert_release_covers_push([ANALYZE, META], [ANALYZE, META], test_files=FILES)
    with pytest.raises(AssertionError, match=r"does not run `flutter analyze[\s\S]*push: test/meta/b_test.dart is run again"):
        assert_release_covers_push([ANALYZE, META, META], [META], test_files=FILES)
    with pytest.raises(AssertionError, match="nothing was compared"):
        assert_release_covers_push([], [META])
