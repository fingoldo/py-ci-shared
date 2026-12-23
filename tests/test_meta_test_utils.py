"""Behaviour of the meta-test helpers in ``py_ci_shared.meta_test_utils`` that are not covered by the round-trip
file: the class-name heuristics the model_dump splat detector relies on, the debt-marker scanner (excluded
fragments and unreadable files), and the findings ratchet, which reports new and drained findings against a
committed baseline and treats a missing baseline as empty."""

from __future__ import annotations

import json

from py_ci_shared import meta_test_utils as mtu
from py_ci_shared.code_audit.todo_hygiene import scan_todo_hygiene


class TestSnakeCaseVariants:
    def test_a_config_suffix_yields_the_full_name_the_stripped_name_and_the_last_word_form(self):
        assert mtu.snake_case_variants_of("TrainingBehaviorConfig") == {
            "training_behavior_config",
            "training_behavior",
            "behavior_config",
        }

    def test_a_config_suffix_inside_the_name_is_kept(self):
        assert "my_config_manager" in mtu.snake_case_variants_of("MyConfigManagerConfig")

    def test_a_name_without_a_config_suffix_is_its_own_snake_form(self):
        assert mtu.snake_case_variants_of("Plain") == {"plain", "plain_config"}


class TestScanTodoMarkers:
    def test_a_marker_comment_is_reported_with_its_location_and_keyword(self, tmp_path):
        (tmp_path / "mod.py").write_text("x = 1\n# TODO: revisit the cache\ny = 2\n", encoding="utf-8")
        hits = mtu.scan_todo_markers(tmp_path)
        assert [(path.name, lineno, kw) for path, lineno, kw, _ in hits] == [("mod.py", 2, "TODO")]

    def test_a_file_under_an_excluded_fragment_is_skipped(self, tmp_path):
        vendored = tmp_path / "vendored"
        vendored.mkdir()
        (vendored / "lib.py").write_text("# FIXME: upstream bug\n", encoding="utf-8")
        assert mtu.scan_todo_markers(tmp_path, extra_excludes=("vendored",)) == []

    def test_where_the_package_itself_lies_does_not_matter(self, tmp_path):
        """In a checkout below a folder called ``tests`` nothing was read, without a word."""
        root = tmp_path / "tests" / "checkout"
        (root / "pkg" / "tests").mkdir(parents=True)
        (root / "pkg" / "mod.py").write_text("NAME = 1  # TODO: tidy\n", encoding="utf-8")
        (root / "pkg" / "tests" / "test_mod.py").write_text("OTHER = 1  # TODO: tidy\n", encoding="utf-8")
        assert [path.name for path, *_ in mtu.scan_todo_markers(root)] == ["mod.py"]
        assert [finding.file for finding in scan_todo_hygiene(root)] == ["pkg/mod.py"]
        corpus = mtu.consumer_corpus(root)
        assert "NAME" in corpus and "OTHER" not in corpus

    def test_a_file_can_be_left_out_by_its_name(self, tmp_path):
        (tmp_path / "vendored.py").write_text("x = 1  # FIXME: upstream bug\n", encoding="utf-8")
        assert mtu.scan_todo_markers(tmp_path, extra_excludes=("vendored.py",)) == []
        assert mtu.consumer_corpus(tmp_path, extra_excludes=("vendored.py",)) == ""

    def test_a_clean_tree_yields_nothing(self, tmp_path):
        (tmp_path / "mod.py").write_text("x = 1\n", encoding="utf-8")
        assert mtu.scan_todo_markers(tmp_path) == []

    def test_an_unreadable_file_is_skipped_without_aborting_the_scan(self, tmp_path):
        (tmp_path / "bad.py").write_bytes(b"\xff\xfe\x00# TODO\n")
        (tmp_path / "good.py").write_text("# HACK: works around the parser\n", encoding="utf-8")
        hits = mtu.scan_todo_markers(tmp_path)
        assert [path.name for path, *_ in hits] == ["good.py"]


class TestFindingsRatchet:
    def test_a_missing_baseline_reports_every_finding_as_new(self, tmp_path):
        new, drained = mtu.findings_ratchet(["a", "b"], tmp_path / "absent.json")
        assert new == ["a", "b"]
        assert drained == []

    def test_new_and_drained_findings_are_split_against_the_baseline(self, tmp_path):
        baseline = tmp_path / "baseline.json"
        baseline.write_text(json.dumps(["keep", "fixed"]), encoding="utf-8")
        new, drained = mtu.findings_ratchet(["keep", "added"], baseline)
        assert new == ["added"]
        assert drained == ["fixed"]

    def test_an_unchanged_set_yields_no_drift(self, tmp_path):
        baseline = tmp_path / "baseline.json"
        baseline.write_text(json.dumps(["x"]), encoding="utf-8")
        assert mtu.findings_ratchet(["x"], baseline) == ([], [])


def test_repository_scans_do_not_enter_agent_worktrees(tmp_path):
    """`.claude` holds complete copies of the repository; a scan that entered them parsed every file once per copy."""
    (tmp_path / "real.py").write_text("def real_function():\n    return 1\n", encoding="utf-8")
    nested = tmp_path / ".claude" / "worktrees" / "agent-1"
    nested.mkdir(parents=True)
    (nested / "copied_only.py").write_text("def copied_function():\n    return 2\n", encoding="utf-8")
    mtu.clear_repo_scan_caches()
    try:
        assert "real.py" in mtu._repo_filenames(tmp_path)
        assert "copied_only.py" not in mtu._repo_filenames(tmp_path)
        assert "real_function" in mtu._repo_symbols(tmp_path)
        assert "copied_function" not in mtu._repo_symbols(tmp_path)
    finally:
        mtu.clear_repo_scan_caches()


def test_filenames_and_symbols_share_one_walk_of_the_repository(tmp_path, monkeypatch):
    """The two scans used to list the whole repository each (the second walk was ~1-3 s on a 37,000-file tree)."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("def shared_walk_name():\n    return 1\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("x\n", encoding="utf-8")
    walks: "list[object]" = []
    real = mtu.iter_files_pruned
    monkeypatch.setattr(mtu, "iter_files_pruned", lambda *a, **k: walks.append(a) or real(*a, **k))
    mtu.clear_repo_scan_caches()
    try:
        assert mtu._repo_filenames(tmp_path) == {"mod.py", "notes.md"}
        assert "shared_walk_name" in mtu._repo_symbols(tmp_path)
        assert len(walks) == 1
    finally:
        mtu.clear_repo_scan_caches()
