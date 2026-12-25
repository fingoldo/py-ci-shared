"""Unit tests for the git-dependency-pin check (S-04 audit finding).

Real scratch pyproject.toml files, same no-mocking convention as this
package's other tests.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.git_dependency_pins import assert_all_git_dependencies_pinned, find_unpinned_git_dependencies

_FULL_SHA = "1fd408df105f2a7d22d36a239d94a39ef888305a"


def _write_pyproject(tmp_path: Path, deps_line: str) -> Path:
    p = tmp_path / "pyproject.toml"
    p.write_text(
        "[project]\n" 'name = "scratch"\n' "dependencies = [\n" '    "numpy>=1.0",\n' f"    {deps_line}\n" "]\n",
        encoding="utf-8",
    )
    return p


class TestFindUnpinnedGitDependencies:
    def test_full_sha_pin_is_clean(self, tmp_path):
        p = _write_pyproject(tmp_path, f'"mypkg @ git+https://github.com/org/mypkg.git@{_FULL_SHA}",')
        assert find_unpinned_git_dependencies(p) == []

    def test_branch_name_is_unpinned(self, tmp_path):
        p = _write_pyproject(tmp_path, '"mypkg @ git+https://github.com/org/mypkg.git@master",')
        assert find_unpinned_git_dependencies(p) == ["master"]

    def test_tag_is_unpinned(self, tmp_path):
        p = _write_pyproject(tmp_path, '"mypkg @ git+https://github.com/org/mypkg.git@v1.2.0",')
        assert find_unpinned_git_dependencies(p) == ["v1.2.0"]

    def test_short_sha_is_unpinned(self, tmp_path):
        p = _write_pyproject(tmp_path, '"mypkg @ git+https://github.com/org/mypkg.git@1fd408d",')
        assert find_unpinned_git_dependencies(p) == ["1fd408d"]

    def test_no_git_dependencies_is_clean(self, tmp_path):
        p = _write_pyproject(tmp_path, '"requests>=2.0",')
        assert find_unpinned_git_dependencies(p) == []

    def test_embedded_auth_at_sign_not_mistaken_for_ref_separator(self, tmp_path):
        """A URL like git+https://user@host/path@REF has two '@'s -- only
        the LAST one (before the ref) should be treated as the separator."""
        p = _write_pyproject(tmp_path, f'"mypkg @ git+https://token@github.com/org/mypkg.git@{_FULL_SHA}",')
        assert find_unpinned_git_dependencies(p) == []

    def test_no_ref_at_all_is_unpinned(self, tmp_path):
        """Regression: a bare `git+https://host/path` with NO `@ref` suffix at
        all floats on whatever the default branch's HEAD is at install time --
        the most unpinned case of all, and the original regex (which required
        an '@' to even attempt a match) silently missed it entirely."""
        p = _write_pyproject(tmp_path, '"mypkg @ git+https://github.com/org/mypkg.git",')
        assert find_unpinned_git_dependencies(p) == ["<no ref>"]

    def test_embedded_auth_with_no_ref_is_unpinned(self, tmp_path):
        """The auth '@' alone must not be mistaken for a ref separator when
        there's genuinely no ref after it."""
        p = _write_pyproject(tmp_path, '"mypkg @ git+https://token@github.com/org/mypkg.git",')
        assert find_unpinned_git_dependencies(p) == ["<no ref>"]

    def test_multiple_git_dependencies_each_checked(self, tmp_path):
        p = tmp_path / "pyproject.toml"
        p.write_text(
            "[project]\n"
            "dependencies = [\n"
            f'    "good @ git+https://github.com/org/good.git@{_FULL_SHA}",\n'
            '    "bad @ git+https://github.com/org/bad.git@main",\n'
            "]\n",
            encoding="utf-8",
        )
        assert find_unpinned_git_dependencies(p) == ["main"]


class TestFirstPartyAllowlist:
    """``allow_unpinned_url_prefixes`` exempts first-party URLs only -- a
    third-party dependency in the same file must still be flagged."""

    def test_allowlisted_prefix_exempts_a_ref_less_url(self, tmp_path):
        p = _write_pyproject(tmp_path, '"mypkg @ git+https://github.com/fingoldo/mypkg.git",')
        assert find_unpinned_git_dependencies(p) == ["<no ref>"]
        assert find_unpinned_git_dependencies(p, allow_unpinned_url_prefixes=("git+https://github.com/fingoldo/",)) == []

    def test_allowlisted_prefix_exempts_a_branch_ref(self, tmp_path):
        p = _write_pyproject(tmp_path, '"mypkg @ git+https://github.com/fingoldo/mypkg.git@master",')
        assert find_unpinned_git_dependencies(p, allow_unpinned_url_prefixes=("git+https://github.com/fingoldo/",)) == []

    def test_non_allowlisted_third_party_still_flagged(self, tmp_path):
        p = _write_pyproject(tmp_path, '"other @ git+https://github.com/someoneelse/other.git@master",')
        assert find_unpinned_git_dependencies(p, allow_unpinned_url_prefixes=("git+https://github.com/fingoldo/",)) == ["master"]

    def test_empty_allowlist_is_the_default_strict_behaviour(self, tmp_path):
        p = _write_pyproject(tmp_path, '"mypkg @ git+https://github.com/fingoldo/mypkg.git@master",')
        assert find_unpinned_git_dependencies(p) == ["master"]


class TestAssertAllGitDependenciesPinned:
    def test_passes_silently_when_all_pinned(self, tmp_path):
        p = _write_pyproject(tmp_path, f'"mypkg @ git+https://github.com/org/mypkg.git@{_FULL_SHA}",')
        assert_all_git_dependencies_pinned(p)  # must not raise

    def test_fails_with_actionable_message_when_unpinned(self, tmp_path):
        p = _write_pyproject(tmp_path, '"mypkg @ git+https://github.com/org/mypkg.git@master",')
        with pytest.raises(pytest.fail.Exception, match="not pinned to a full commit SHA"):
            assert_all_git_dependencies_pinned(p)

    def test_allowlist_reaches_the_assert_wrapper(self, tmp_path):
        p = _write_pyproject(tmp_path, '"mypkg @ git+https://github.com/fingoldo/mypkg.git",')
        with pytest.raises(pytest.fail.Exception):
            assert_all_git_dependencies_pinned(p)
        assert_all_git_dependencies_pinned(p, allow_unpinned_url_prefixes=("git+https://github.com/fingoldo/",))  # must not raise


def test_this_repos_own_pyproject_toml_is_clean():
    """py-ci-shared's own pyproject.toml, dogfooding the check."""
    own_pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    assert find_unpinned_git_dependencies(own_pyproject) == []


class TestAuditRegressions:
    def test_a_dependency_with_extras_is_scanned(self, tmp_path):
        p = _write_pyproject(tmp_path, '"foo[extra] @ git+https://github.com/o/foo.git@main",')
        assert find_unpinned_git_dependencies(p) == ["main"]
        p = _write_pyproject(tmp_path, f'"foo[extra,cli] @ git+https://github.com/o/foo.git@{_FULL_SHA}",')
        assert find_unpinned_git_dependencies(p) == []

    def test_an_uppercase_sha_is_a_full_pin(self, tmp_path):
        p = _write_pyproject(tmp_path, f'"foo @ git+https://github.com/o/foo.git@{_FULL_SHA.upper()}",')
        assert find_unpinned_git_dependencies(p) == []

    def test_uv_and_poetry_source_tables_are_scanned(self, tmp_path):
        p = tmp_path / "pyproject.toml"
        p.write_text(
            '[project]\nname = "x"\n\n'
            "[tool.uv.sources]\n"
            'a = { git = "https://github.com/o/a", branch = "main" }\n'
            f'b = {{ git = "https://github.com/o/b", rev = "{_FULL_SHA}" }}\n'
            'c = { git = "https://github.com/o/c" }\n'
            'd = { path = "../d" }\n\n'
            "[tool.poetry.dependencies]\n"
            'e = { git = "https://github.com/o/e.git", tag = "v1.0" }\n\n'
            "[tool.poetry.group.dev.dependencies]\n"
            'f = { git = "https://github.com/o/f.git", rev = "abc123" }\n',
            encoding="utf-8",
        )
        assert find_unpinned_git_dependencies(p) == ["a: branch=main", "c: <no ref>", "e: tag=v1.0", "f: rev=abc123"]
        assert find_unpinned_git_dependencies(p, allow_unpinned_url_prefixes=["https://github.com/o/"]) == []


class TestOtherToolsTables:
    """A table with a ``git`` key is a dependency wherever a tool keeps its dependencies, and an array element may be an option line."""

    def _unpinned(self, tmp_path, text):
        path = tmp_path / "pyproject.toml"
        path.write_text(text, encoding="utf-8")
        return find_unpinned_git_dependencies(path)

    @pytest.mark.parametrize(
        "table",
        [
            "tool.pixi.pypi-dependencies",
            "tool.pixi.feature.gpu.pypi-dependencies",
            "tool.pixi.target.linux-64.dependencies",
            "tool.poetry.dev-dependencies",
            "tool.poetry.group.docs.dependencies",
        ],
    )
    def test_the_table_of_any_tool_group_or_target_is_read(self, tmp_path, table):
        assert self._unpinned(tmp_path, f'[{table}]\nm = {{ git = "https://github.com/o/m.git", branch = "main" }}\n') == ["m: branch=main"]
        assert self._unpinned(tmp_path, f'[{table}]\nm = {{ git = "https://github.com/o/m.git", rev = "{_FULL_SHA}" }}\n') == []

    def test_a_list_of_sources_with_markers(self, tmp_path):
        text = '[tool.uv.sources]\nm = [{ git = "https://github.com/o/m", tag = "v1", marker = "x" }, { index = "own" }]\n'
        assert self._unpinned(tmp_path, text) == ["m: tag=v1"]

    @pytest.mark.parametrize("line", ["-e git+https://github.com/o/m.git@main#egg=m", "git+https://github.com/o/m.git@main"])
    def test_an_option_line_or_a_bare_url_in_an_array(self, tmp_path, line):
        assert self._unpinned(tmp_path, f'[tool.pdm.dev-dependencies]\ndev = ["{line}"]\n') == ["main"]

    def test_what_installs_nothing_is_not_read(self, tmp_path):
        text = (
            '[project.urls]\nsource = "https://github.com/o/m"\ngit = "https://github.com/o/m.git"\n'
            '[tool.py_ci_shared.gates.git_dependency_pins]\nallow_unpinned_url_prefixes = ["git+https://github.com/o/"]\n'
        )
        assert self._unpinned(tmp_path, text) == []


class TestRequirementsFiles:
    """A requirements file is read as pip reads it, not as TOML."""

    def test_a_pinned_requirements_file_with_comments_markers_and_includes_is_clean(self, tmp_path):
        (tmp_path / "base.txt").write_text(f"lib @ git+https://github.com/org/lib@{_FULL_SHA}  # v1\n", encoding="utf-8")
        req = tmp_path / "requirements-dev.txt"
        req.write_text(
            "# a comment with name @ git+https://x/y in it\n-r base.txt\npytest>=8\n"
            f"py-ci-shared @ git+https://github.com/o/py-ci-shared@{_FULL_SHA} ; python_version >= '3.9'  # v1.17.0\n"
            f"-e git+https://github.com/o/tool.git@{_FULL_SHA}#egg=tool\n",
            encoding="utf-8",
        )
        assert find_unpinned_git_dependencies(req) == []
        assert_all_git_dependencies_pinned(req)

    def test_an_unpinned_line_in_a_requirements_file_or_its_include_is_reported(self, tmp_path):
        (tmp_path / "base.txt").write_text("lib @ git+https://github.com/org/lib@main\n", encoding="utf-8")
        req = tmp_path / "requirements.txt"
        req.write_text(
            "-r base.txt\ntool @ git+https://github.com/org/tool@v1.2 \\\n    ; python_version >= '3.9'\ngit+https://github.com/o/x.git#egg=x\n",
            encoding="utf-8",
        )
        assert find_unpinned_git_dependencies(req) == ["main", "v1.2", "<no ref>"]
        with pytest.raises(pytest.fail.Exception, match="not pinned"):
            assert_all_git_dependencies_pinned(req)

    @pytest.mark.parametrize(
        "line",
        [
            "-e URL",
            "-eURL",
            "-e\tURL",
            '-e "URL"',
            "--editable URL",
            "--editable=URL",
            "GIT+https://github.com/o/m.git@main",
            "m @ GIT+https://github.com/o/m.git@main",
        ],
    )
    def test_every_spelling_that_pip_installs_is_read(self, tmp_path, line):
        req = tmp_path / "requirements.txt"
        req.write_text(line.replace("URL", "git+https://github.com/o/m.git@main#egg=m") + "\n", encoding="utf-8")
        assert find_unpinned_git_dependencies(req) == ["main"]
        with pytest.raises(pytest.fail.Exception, match=r"\n  m: "):
            assert_all_git_dependencies_pinned(req)

    @pytest.mark.parametrize(
        "line",
        [
            "-r base.txt",
            "-rbase.txt",
            '-r "base.txt"',
            "-r\tbase.txt",
            "--requirement=base.txt",
            "-cbase.txt",
            "--constraint base.txt",
            "-r ${SEED_NAME}.txt",
        ],
    )
    def test_every_spelling_of_an_include_is_followed(self, tmp_path, monkeypatch, line):
        monkeypatch.setenv("SEED_NAME", "base")
        (tmp_path / "base.txt").write_text("lib @ git+https://github.com/org/lib@main\n", encoding="utf-8")
        req = tmp_path / "requirements.txt"
        req.write_text(line + "\n", encoding="utf-8")
        assert find_unpinned_git_dependencies(req) == ["main"]

    def test_an_include_whose_variable_is_not_set_is_an_error(self, tmp_path, monkeypatch):
        """pip leaves the text as it is and then finds no such file."""
        monkeypatch.delenv("SEED_NAME", raising=False)
        req = tmp_path / "requirements.txt"
        req.write_text("-r ${SEED_NAME}.txt\n", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match="SEED_NAME"):
            assert_all_git_dependencies_pinned(req)

    def test_other_options_are_left_alone(self, tmp_path):
        req = tmp_path / "requirements.txt"
        req.write_text("--index-url https://pypi.org/simple\n-i https://pypi.org/simple\n--no-binary :all:\n-f wheels\n", encoding="utf-8")
        assert find_unpinned_git_dependencies(req) == []

    def test_an_include_cycle_is_read_once(self, tmp_path):
        (tmp_path / "a.txt").write_text("-r b.txt\nlib @ git+https://h/o/lib@main\n", encoding="utf-8")
        (tmp_path / "b.txt").write_text("-r a.txt\n", encoding="utf-8")
        assert find_unpinned_git_dependencies(tmp_path / "a.txt") == ["main"]

    def test_pyproject_is_still_parsed_as_toml(self, tmp_path):
        bad = tmp_path / "pyproject.toml"
        bad.write_text("[project\n", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match="not valid TOML"):
            assert_all_git_dependencies_pinned(bad)
