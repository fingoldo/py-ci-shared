"""Unit tests for the repo hygiene check. Real scratch repos (git init) and workflow files, same
no-mocking convention as this package's other tests.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from py_ci_shared import repo_hygiene
from py_ci_shared.repo_hygiene import (
    assert_repo_hygiene,
    find_missing_required_files,
    find_tracked_generated_files,
    find_unguarded_numeric_gates,
)
from py_ci_shared._core.git import git_env


def _git_repo(tmp_path: Path, *tracked: str) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, env=git_env())
    for rel in tracked:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    # -f: these fixtures deliberately track files a developer's global gitignore excludes
    # (__pycache__, *.pyc). Without it the test's own premise depends on whose machine it runs on.
    subprocess.run(["git", "add", "-A", "-f"], cwd=tmp_path, check=True, env=git_env())
    return tmp_path


def _workflows(tmp_path: Path, body: str) -> Path:
    d = tmp_path / ".github" / "workflows"
    d.mkdir(parents=True)
    (d / "ci.yml").write_text(body, encoding="utf-8")
    return d


class TestTrackedGeneratedFiles:
    def test_pycache_is_flagged(self, tmp_path):
        repo = _git_repo(tmp_path, "tool/__pycache__/x.cpython-314.pyc", "tool/x.py")
        hits = find_tracked_generated_files(repo)
        assert len(hits) == 1
        assert "__pycache__" in hits[0]

    def test_clean_repo_passes(self, tmp_path):
        repo = _git_repo(tmp_path, "lib/main.dart", "README.md")
        assert find_tracked_generated_files(repo) == []

    def test_untracked_pycache_is_not_flagged(self, tmp_path):
        repo = _git_repo(tmp_path, "lib/main.dart")
        (repo / "__pycache__").mkdir()
        (repo / "__pycache__" / "x.pyc").write_text("x", encoding="utf-8")
        assert find_tracked_generated_files(repo) == []


class TestRequiredFiles:
    def test_missing_file_is_named(self, tmp_path):
        assert find_missing_required_files(tmp_path, ["analysis_options.yaml"]) == ["analysis_options.yaml"]

    def test_present_file_passes(self, tmp_path):
        (tmp_path / "analysis_options.yaml").write_text("include: package:flutter_lints/flutter.yaml\n", encoding="utf-8")
        assert find_missing_required_files(tmp_path, ["analysis_options.yaml"]) == []


class TestNumericGates:
    def test_unguarded_bc_comparison_is_flagged(self, tmp_path):
        wf = _workflows(
            tmp_path,
            'jobs:\n  a:\n    steps:\n      - run: |\n          COV=$(grep -oP "\\d+" out.txt)\n          if (( $(echo "$COV < 80" | bc -l) )); then exit 1; fi\n',
        )
        problems = find_unguarded_numeric_gates(wf)
        assert len(problems) == 1
        assert "COV" in problems[0]

    def test_emptiness_guard_satisfies_it(self, tmp_path):
        wf = _workflows(
            tmp_path,
            'jobs:\n  a:\n    steps:\n      - run: |\n          COV=$(grep -oP "\\d+" out.txt)\n          [ -n "$COV" ] || exit 1\n          if (( $(echo "$COV < 80" | bc -l) )); then exit 1; fi\n',
        )
        assert find_unguarded_numeric_gates(wf) == []

    def test_test_style_comparison_is_flagged(self, tmp_path):
        wf = _workflows(
            tmp_path,
            'jobs:\n  a:\n    steps:\n      - run: |\n          N=$(wc -l < f)\n          [ "$N" -lt 5 ] && exit 1\n',
        )
        assert len(find_unguarded_numeric_gates(wf)) == 1

    def test_parameter_default_counts_as_a_guard(self, tmp_path):
        wf = _workflows(
            tmp_path,
            'jobs:\n  a:\n    steps:\n      - run: |\n          N=${N:-0}\n          [ "$N" -lt 5 ] && exit 1\n',
        )
        assert find_unguarded_numeric_gates(wf) == []


class TestAssert:
    def test_assert_passes_on_a_clean_repo(self, tmp_path):
        repo = _git_repo(tmp_path, "README.md", "analysis_options.yaml")
        _workflows(repo, "jobs:\n  a:\n    steps:\n      - run: echo hi\n")
        assert_repo_hygiene(repo, required_files=["analysis_options.yaml"], workflows_dir=repo / ".github" / "workflows")

    def test_assert_fails_on_tracked_pycache(self, tmp_path):
        repo = _git_repo(tmp_path, "tool/__pycache__/x.pyc")
        with pytest.raises(pytest.fail.Exception, match="__pycache__"):
            assert_repo_hygiene(repo)


class TestNulBytesInTextFiles:
    """Rule 4: a NUL makes a text file invisible to grep, silently.

    production_scrapers CQ-35 (2026-09-09): an audit file held one for eight days, so every text
    search over that tree reported nothing about seven findings of a closed round. The byte arrived
    inside a sentence ABOUT NUL stripping.
    """

    def test_a_nul_in_markdown_is_found(self, tmp_path):
        (tmp_path / "notes.md").write_bytes(b"literal `\x00` text")
        found = repo_hygiene.find_text_files_with_nul_bytes(tmp_path)
        assert found and found[0].startswith("notes.md")
        assert "first at byte" in found[0]

    def test_clean_text_is_not_flagged(self, tmp_path):
        # The ESCAPE, four characters, which is what the offending file should have said. Built
        # with chr(92) so no shell or heredoc between here and disk can turn it back into the byte
        # -- which is exactly what happened while writing this test.
        (tmp_path / "notes.md").write_text("literal `" + chr(92) + "x00` text -- the escape, written properly")
        assert repo_hygiene.find_text_files_with_nul_bytes(tmp_path) == []

    def test_a_binary_fixture_is_left_alone(self, tmp_path):
        """The suffix list is why: a `.png` full of NULs is not a defect."""
        (tmp_path / "logo.png").write_bytes(b"\x89PNG\x00\x00\x00")
        assert repo_hygiene.find_text_files_with_nul_bytes(tmp_path) == []

    def test_skipped_directories_are_skipped(self, tmp_path):
        cache = tmp_path / "__pycache__"
        cache.mkdir()
        (cache / "x.md").write_bytes(b"\x00")
        assert repo_hygiene.find_text_files_with_nul_bytes(tmp_path) == []

    def test_the_entry_point_reports_it(self, tmp_path):
        """`assert_repo_hygiene` shells out to `git ls-files` for rule 1, so the fixture needs to
        be a repository -- without it the entry point raises about git and the NUL goes unmentioned,
        which is how the first version of this test 'failed'."""
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, env=git_env())
        (tmp_path / "notes.md").write_bytes(bytes([0]))
        # BaseException, not Exception: `pytest.fail` raises `Failed`, which derives from
        # `BaseException` so that an `except Exception` in the code under test cannot swallow a
        # failed assertion. `pytest.raises(Exception)` therefore does not catch it.
        with pytest.raises(BaseException) as excinfo:
            repo_hygiene.assert_repo_hygiene(tmp_path)
        assert "NUL byte" in str(excinfo.value)


class TestUtf8BomsInTextFiles:
    """Rule 5: a BOM is a HARD parse failure in json/toml and a quiet one in Markdown.

    Measured, not assumed: `json.loads` raises `Unexpected UTF-8 BOM` and `tomllib.loads` raises
    `Invalid statement (at line 1, column 1)`. Python source tolerates it. Found 2026-09-09 as
    dashboard's `audits/2026-09-03/03_performance.md` -- one file in 1,700, three bytes, and
    `grep '^# '` went from finding one heading to two once they were gone.
    """

    BOM = b"\xef\xbb\xbf"

    def test_a_bom_in_markdown_is_found(self, tmp_path):
        (tmp_path / "notes.md").write_bytes(self.BOM + b"# Title")
        assert repo_hygiene.find_text_files_with_a_bom(tmp_path) == ["notes.md"]

    def test_a_file_without_one_is_not_flagged(self, tmp_path):
        (tmp_path / "notes.md").write_bytes(b"# Title")
        assert repo_hygiene.find_text_files_with_a_bom(tmp_path) == []

    def test_json_really_does_reject_it(self):
        """The measurement the rule rests on, kept as a test because 'a BOM is harmless' is the
        intuition it contradicts."""
        import json

        with pytest.raises(json.JSONDecodeError):
            json.loads(self.BOM.decode("utf-8") + '{"a": 1}')

    def test_python_source_really_does_tolerate_it(self):
        """The other half, and the reason the rule is not described as 'always fatal'."""
        compile(self.BOM + b"x = 1", "<test>", "exec")

    def test_the_two_rules_agree_on_what_a_text_file_is(self, tmp_path):
        """Both walk `_walk_text_files`; a `.png` is neither rule's business."""
        (tmp_path / "logo.png").write_bytes(self.BOM + b"\x00\x00")
        assert repo_hygiene.find_text_files_with_a_bom(tmp_path) == []
        assert repo_hygiene.find_text_files_with_nul_bytes(tmp_path) == []

    def test_the_entry_point_reports_it(self, tmp_path):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, env=git_env())
        (tmp_path / "notes.md").write_bytes(self.BOM + b"# Title")
        with pytest.raises(BaseException) as excinfo:
            repo_hygiene.assert_repo_hygiene(tmp_path)
        assert "BOM" in str(excinfo.value)


class TestTextFileScope:
    """In a checkout the text rules read git's view: tracked plus untracked-not-ignored, never ignored files."""

    def test_an_ignored_file_is_not_read_but_a_new_unignored_one_is(self, tmp_path):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, env=git_env())
        (tmp_path / ".gitignore").write_text("data/\n", encoding="utf-8")
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "dump.txt").write_bytes(b"a\x00b")
        (tmp_path / "new.md").write_bytes(b"x\x00y")
        found = repo_hygiene.find_text_files_with_nul_bytes(tmp_path)
        assert [f.split(" ")[0] for f in found] == ["new.md"]

    def test_outside_a_checkout_skipped_dirs_are_not_entered(self, tmp_path):
        (tmp_path / "node_modules").mkdir()
        (tmp_path / "node_modules" / "x.json").write_bytes(b"\xef\xbb\xbf{}")
        (tmp_path / "a.json").write_bytes(b"\xef\xbb\xbf{}")
        assert repo_hygiene.find_text_files_with_a_bom(tmp_path) == ["a.json"]


class TestGeneratedPatternsMatchComponents:
    def test_coveragerc_is_not_coverage_output(self, tmp_path):
        repo = _git_repo(tmp_path, ".coveragerc", "pkg/.coverage", ".coverage.host.123", "a/coverage/lcov.info")
        hits = find_tracked_generated_files(repo)
        assert sorted(h.split(" ")[0] for h in hits) == [".coverage.host.123", "a/coverage/lcov.info", "pkg/.coverage"]

    def test_a_package_named_build_below_the_root_is_not_build_output(self, tmp_path):
        repo = _git_repo(tmp_path, "src/pkg/build/__init__.py", "build/out.js", "tool/x.pyc", "tool/pyc_notes.md")
        hits = sorted(h.split(" ")[0] for h in find_tracked_generated_files(repo))
        assert hits == ["build/out.js", "tool/x.pyc"]

    @pytest.mark.parametrize(
        "rel, pattern, expected",
        [
            ("a/__pycache__/x.pyc", "__pycache__/", True),
            ("a/my__pycache__/x", "__pycache__/", False),
            ("build/x", "/build/", True),
            ("src/build/x", "/build/", False),
            ("coverage/lcov.info", "coverage/lcov.info", True),
            ("mycoverage/lcov.info", "coverage/lcov.info", False),
            (".coverage", ".coverage", True),
            (".coveragerc", ".coverage", False),
        ],
    )
    def test_matches_generated_pattern(self, rel, pattern, expected):
        assert repo_hygiene.matches_generated_pattern(rel, pattern) is expected

    @pytest.mark.parametrize("pattern", ["*.pyc", "x.*", "x.p[!z]c", "[]x]*.pyc", "x.py?", "__pycache__/", "/tool/", "/tool/__pycache__/x.pyc", "yc"])
    def test_the_quick_search_loses_no_match(self, tmp_path, pattern):
        """Each path is looked through for one piece of the pattern before the pattern itself is asked."""
        repo = _git_repo(tmp_path, "tool/__pycache__/x.pyc", "docs/plain.md")
        assert repo_hygiene.matches_generated_pattern("tool/__pycache__/x.pyc", pattern)
        assert find_tracked_generated_files(repo, ["never/seen", pattern]) == [f"tool/__pycache__/x.pyc (matches {pattern!r})"]

    def test_no_pattern_matches_nothing(self, tmp_path):
        assert find_tracked_generated_files(_git_repo(tmp_path, "x.pyc"), []) == []

    def test_a_non_ascii_path_is_matched_and_reported_verbatim(self, tmp_path):
        repo = _git_repo(tmp_path, "audits/проба.py", "tool/кэш/__pycache__/x.pyc")
        assert repo_hygiene.find_scripts_in_audit_folders(repo) == ["audits/проба.py"]
        hits = find_tracked_generated_files(repo)
        assert len(hits) == 1 and hits[0].startswith("tool/кэш/__pycache__/x.pyc")


class TestNumericGuardForms:
    def _one(self, tmp_path, body: str) -> list:
        return find_unguarded_numeric_gates(_workflows(tmp_path, "jobs:\n  a:\n    steps:\n      - run: |\n" + body))

    def test_an_empty_default_is_not_a_guard(self, tmp_path):
        problems = self._one(tmp_path, '          X="${COV:-}"\n          [ "${X:-}" -lt 80 ] && exit 1\n')
        assert len(problems) == 1 and "$X" in problems[0]

    def test_a_colon_question_or_non_empty_default_is_a_guard(self, tmp_path):
        assert self._one(tmp_path, '          : "${COV:?coverage did not parse}"\n          [ "$COV" -lt 80 ] && exit 1\n') == []

    def test_test_dash_n_is_a_guard(self, tmp_path):
        assert self._one(tmp_path, '          test -n "$COV" || exit 1\n          [ "$COV" -lt 80 ] && exit 1\n') == []
        assert self._one(tmp_path / "b", "          [[ -z $COV ]] && exit 1\n          [[ $COV -lt 80 ]] && exit 1\n") == []

    def test_modified_expansions_and_reversed_operands_are_compared(self, tmp_path):
        problems = self._one(tmp_path, r'          if (( $(echo "${COV%\%} < 80" | bc) )); then exit 1; fi' + "\n")
        assert len(problems) == 1 and "$COV" in problems[0]
        assert len(self._one(tmp_path / "b", '          [ 80 -gt "$COV" ] && exit 1\n')) == 1
        assert len(self._one(tmp_path / "c", '          test "$COV" -lt 80 && exit 1\n')) == 1
        assert self._one(tmp_path / "d", '          [ -n "$COV" ] || exit 1\n          [ 80 -gt "$COV" ] && exit 1\n') == []


def test_the_text_files_are_read_once_and_not_kept(tmp_path, monkeypatch):
    """All of them were held in memory until the gate ended: hundreds of megabytes for a large repository."""
    from py_ci_shared import repo_hygiene

    alive: list[int] = []

    class Content(bytes):
        def __del__(self):
            alive.pop()

    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_bytes(b"\xef\xbb\xbfx\0" if name == "b.txt" else b"x")
    most: list[int] = []

    def read(path):
        content = Content(path.read_bytes())
        alive.append(1)
        most.append(len(alive))
        return content

    monkeypatch.setattr(repo_hygiene, "_read_bytes_or_none", read)
    found = repo_hygiene._read_text_files(tmp_path, (".txt",), ())
    assert found == (3, ["b.txt (x1, first at byte 4)"], ["b.txt"])
    assert len(most) == 3 and max(most) <= 2  # the one in hand and the one before it
