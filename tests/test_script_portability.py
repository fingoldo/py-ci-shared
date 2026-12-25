"""Tests for py_ci_shared.script_portability."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core.git import run_git
from py_ci_shared.script_portability import assert_script_portability, find_unportable_scripts


def _corpus(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode())
    return tmp_path


def _repo(tmp_path: Path, files: dict[str, str], *executable: str) -> Path:
    _corpus(tmp_path, files)
    for args in (("init", "-q"), ("config", "core.filemode", "false"), ("config", "core.safecrlf", "false"), ("add", "-A")):
        run_git(tmp_path, *args, check=True)
    for path in executable:
        run_git(tmp_path, "update-index", "--chmod=+x", path, check=True)
    return tmp_path


def _found(root: Path, **kwargs) -> list[tuple[str, str]]:
    return [(f.path, f.rule) for f in find_unportable_scripts(root, **kwargs)]


def test_both_faults_of_a_script_committed_from_windows(tmp_path):
    root = _repo(
        tmp_path,
        {
            ".gitattributes": "* text=auto\ntool/*.sh text eol=lf\n",
            "deploy/start.sh": "#!/bin/sh\n",
            "tool/a.sh": "#!/usr/bin/env bash\n",
            ".githooks/pre-push": "#!/bin/sh\n",
            "tool/a.py": "#!/usr/bin/env python\n",
            "lib.sh": "x=1\n",
        },
        ".githooks/pre-push",
    )
    assert _found(root) == [
        (".githooks/pre-push", "script-without-eol-lf"),
        ("deploy/start.sh", "script-without-eol-lf"),
        ("deploy/start.sh", "script-not-executable"),
        ("tool/a.py", "script-without-eol-lf"),
        ("tool/a.sh", "script-not-executable"),
    ]
    assert _found(root, skip=("deploy/", "tool/", ".githooks/")) == []
    with pytest.raises(BaseException, match="chmod"):
        assert_script_portability(root)


def test_a_repaired_repository_passes(tmp_path):
    files = {".gitattributes": "*.sh text eol=lf\n*.py text eol=lf\n", "a.sh": "#!/bin/sh\n", "a.py": "#!/usr/bin/env python\n", "b.py": "x = 1\n"}
    root = _repo(tmp_path, files, "a.sh")
    assert _found(root) == []
    assert_script_portability(root)


def test_a_repository_without_a_script_proves_nothing(tmp_path):
    with pytest.raises(BaseException, match="script_portability"):
        assert_script_portability(_repo(tmp_path, {"a.txt": "x\n"}))
