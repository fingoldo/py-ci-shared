"""exists_exact_case and the reference gates that use it (audit 33-F4). On a case-sensitive filesystem the gates already
agreed; on Windows and macOS, Path.exists() said yes to a wrong-case spelling that 404s on a Linux runner."""

from __future__ import annotations

import os

import pytest

from py_ci_shared._core import exists_exact_case, shown_path
from py_ci_shared._core.folders import Listing
from py_ci_shared.comment_repo_paths import find_comment_repo_path_problems
from py_ci_shared.phantom_markdown_links import find_phantom_markdown_links


@pytest.mark.parametrize("there", [None, Listing()], ids=["one question", "one of many"])
def test_exists_exact_case_compares_the_last_component_and_every_parent(tmp_path, there):
    (tmp_path / "tool").mkdir()
    (tmp_path / "tool" / "exists.sh").write_text("x", encoding="utf-8")
    assert exists_exact_case(tmp_path / "tool" / "exists.sh", tmp_path, there=there)
    assert not exists_exact_case(tmp_path / "tool" / "EXISTS.sh", tmp_path, there=there)
    assert not exists_exact_case(tmp_path / "TOOL" / "exists.sh", tmp_path, there=there)
    assert not exists_exact_case(tmp_path / "tool" / "missing.sh", tmp_path, there=there)
    assert not exists_exact_case(tmp_path / "missing" / "exists.sh", tmp_path, there=there)
    assert exists_exact_case(tmp_path / "tool" / ".." / "tool" / "exists.sh", tmp_path, there=there)
    assert not exists_exact_case(tmp_path / "tool" / ".." / "TOOL" / "exists.sh", tmp_path, there=there)
    assert exists_exact_case(tmp_path / "tool", there=there)
    assert not exists_exact_case(tmp_path / "TOOL", there=there)


def test_a_path_is_shown_relative_to_the_repository_and_text_as_it_is_written(tmp_path):
    assert shown_path("src/a.py", tmp_path) == "src/a.py"
    assert shown_path("src/", tmp_path) == "src"
    assert shown_path(tmp_path / "src" / "a.py", tmp_path) == "src/a.py"
    assert shown_path(str(tmp_path / "src" / "a.py"), tmp_path) == "src/a.py"
    assert shown_path(tmp_path, tmp_path / "repo") == tmp_path.as_posix()


@pytest.mark.skipif(os.name != "nt", reason="a backslash is a letter of a name elsewhere")
def test_a_path_with_backslashes_is_shown_with_slashes(tmp_path):
    assert shown_path("src\\a.py", tmp_path) == "src/a.py"


def test_a_wrong_case_markdown_link_is_dead(tmp_path):
    (tmp_path / "real.md").write_text("x", encoding="utf-8")
    readme = tmp_path / "README.md"
    readme.write_text("[a](REAL.md) and [b](real.md)\n", encoding="utf-8")
    assert find_phantom_markdown_links([readme], tmp_path) == ["README.md:1: dead markdown-link target 'REAL.md'"]


def test_a_wrong_case_comment_path_is_reported(tmp_path):
    (tmp_path / "tool").mkdir()
    (tmp_path / "tool" / "exists.sh").write_text("x", encoding="utf-8")
    (tmp_path / "m.py").write_text("# see tool/EXISTS.sh\n# see tool/exists.sh\n", encoding="utf-8")
    problems = find_comment_repo_path_problems(tmp_path, roots=("tool",))
    assert [(p.line, p.message) for p in problems] == [(1, "names `tool/EXISTS.sh`, which does not exist under the repo root")]
