"""A file that git ignores exists on one machine only, so the code audit does not read it: neither a finding in it nor what it defines counts."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core.corpus import clear_listing_cache
from py_ci_shared._core.errors import CorpusError
from py_ci_shared.code_audit import _scan_cache
from py_ci_shared.code_audit._base import _iter_py_files
from py_ci_shared.code_audit.getattr_unknown_attribute import scan_getattr_unknown_attribute
from py_ci_shared.code_audit.mutable_defaults import scan_mutable_defaults
from py_ci_shared.code_audit.registry import run_all_checked
from py_ci_shared.code_audit.sql_migrations import scan_sql_migration_idempotency
from py_ci_shared.code_audit.stale_source_citations import scan_stale_source_citations
from py_ci_shared.code_audit.todo_hygiene import scan_todo_hygiene

from _git_repo_helper import make_repo

MUTABLE = "def f(items=[]):\n    items.append(1)\n    return items\n"
READS_GONE = "import dataclasses\n\n\n@dataclasses.dataclass\nclass State:\n    kept: int = 0\n\n\ndef read(s: State):\n    return getattr(s, 'gone', None)\n"


def _write(root: Path, name: str, text: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8")


def test_a_finding_in_an_ignored_file_is_none(tmp_path):
    root = make_repo(tmp_path, {".gitignore": "scratch.py\n", "src/a.py": "x = 1\n"})
    _write(root, "src/scratch.py", MUTABLE)
    assert scan_mutable_defaults(root / "src") == []
    _write(root, "src/new.py", MUTABLE)
    assert [f.file for f in scan_mutable_defaults(root / "src")] == ["new.py"], "a file that is only not added yet is read"


def test_a_name_in_an_ignored_file_excuses_nothing(tmp_path):
    root = make_repo(tmp_path, {".gitignore": "local.py\n", "ok.py": READS_GONE})
    in_ci = scan_getattr_unknown_attribute(root)
    assert len(in_ci) == 1
    _write(root, "local.py", "class Other:\n    gone: int = 0\n")
    assert scan_getattr_unknown_attribute(root) == in_ci


def test_the_scanners_with_a_walk_of_their_own_leave_it_out_too(tmp_path):
    files = {
        ".gitignore": "local*\nscratch/\n",
        "a.py": "# see notes/plan.py:3 and scratch/plan.py:1 and local_b.py:1\nx = 1\n",
        "notes/plan.py": "a = 1\n" * 5,
        "1.sql": "SELECT 1;\n",
    }
    root = make_repo(tmp_path, files)
    in_ci = [(f.file, f.detail) for f in scan_stale_source_citations(root)]
    _write(root, "local.sql", "ALTER TABLE t ADD COLUMN c int;\n")
    _write(root, "local_b.py", "x = 1  # TODO: tidy\n")
    _write(root, "scratch/plan.py", "x = 1\n")
    assert scan_sql_migration_idempotency(root) == []
    assert scan_todo_hygiene(root) == []
    assert [(f.file, f.detail) for f in scan_stale_source_citations(root)] == in_ci
    assert len(in_ci) == 1 and "local_b.py" in in_ci[0][1]


def test_a_remembered_result_ends_with_the_ignore_rules(tmp_path, monkeypatch):
    """The rules can stand above the scanned folder, whose content then stays the same."""
    monkeypatch.setattr(_scan_cache, "_cache_dir", lambda: tmp_path)
    root = make_repo(tmp_path / "repo", {".gitignore": "", "src/a.py": "x = 1\n"})
    _write(root, "src/bad.py", MUTABLE)
    for rules, wanted in (("", ["bad.py"]), ("bad.py\n", []), ("", ["bad.py"])):
        (root / ".gitignore").write_text(rules, encoding="utf-8")
        clear_listing_cache()  # another process
        findings, failed = run_all_checked(root / "src", checks=["mutable_default"])
        assert ([f.file for f in findings], failed) == (wanted, {})


@pytest.mark.parametrize("name", ["gone", "a.py"])
def test_a_root_that_is_no_folder_is_an_error(tmp_path, name):
    (tmp_path / "a.py").write_text(MUTABLE, encoding="utf-8")
    for scan in (scan_mutable_defaults, run_all_checked, lambda root: list(_iter_py_files(root, frozenset()))):
        with pytest.raises(CorpusError, match="no folder to read"):
            scan(tmp_path / name)
