"""Tests for py_ci_shared.cuda_block_slack_declared. Each one fails until it is written: an unfinished gate must not pass CI."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.cuda_block_slack_declared import assert_cuda_block_slack_declared, find_cuda_block_slack_declared

BOM = b"\xef\xbb\xbf"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


SEED = b"import cupy as cp\n\n\ndef run(x, room, n):\n" b"    block = fit_items(room, n * 36, x.shape[1])\n" b"    return cp.sort(x[:, :block])\n"


def test_reports_the_seeded_violation(tmp_path):
    root = _corpus(tmp_path, {"seed.py": SEED})
    found = find_cuda_block_slack_declared(root, use_git=False)
    assert [(f.path, f.line, f.rule) for f in found] == [("seed.py", 5, "cuda-block-without-slack")]
    assert "fit_items" in found[0].message
    with pytest.raises(AssertionError, match=r"seed.py:5"):
        assert_cuda_block_slack_declared(root, use_git=False)


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    with_slack = SEED.replace(b"x.shape[1])", b"x.shape[1], slack=2.0)")
    marked = SEED.replace(b"x.shape[1])\n", b"x.shape[1])  # slack-ok: per-item bytes count the sort scratch\n")
    no_sort = SEED.replace(b"cp.sort(", b"cp.asarray(")
    empty_reason = SEED.replace(b"x.shape[1])\n", b"x.shape[1])  # slack-ok:\n")
    root = _corpus(tmp_path, {"a.py": with_slack, "b.py": marked, "c.py": no_sort, "d.py": empty_reason})
    assert [f.path for f in find_cuda_block_slack_declared(root, min_files=4, use_git=False)] == ["d.py"]


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    plain = find_cuda_block_slack_declared(_corpus(tmp_path / "p", {"seed.py": SEED}), use_git=False)
    bom = find_cuda_block_slack_declared(_corpus(tmp_path / "b", {"seed.py": BOM + SEED}), use_git=False)
    assert plain and [(f.line, f.rule) for f in bom] == [(f.line, f.rule) for f in plain]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"seed.py": SEED, "broken.py": b"def broken(:\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken.py"):
        find_cuda_block_slack_declared(root, use_git=False)
    assert len(find_cuda_block_slack_declared(root, allow_unparsed=True, use_git=False)) == 1


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_cuda_block_slack_declared(tmp_path, min_files=1, use_git=False)
