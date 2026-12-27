"""37-F1: a binary file under a text corpus (a PNG, a zip, a profile) is skipped, not read as text and reported unreadable.

The fixture bytes are not valid UTF-8 (a PNG signature with a 0xFF), so the old reader fails on them exactly as it did
on the real polyvocab_app and glossum files.
"""

from __future__ import annotations

import codecs
from pathlib import Path

import pytest

from py_ci_shared._core import read_text_if_not_binary
from py_ci_shared._gate_report import read_text_corpus
from py_ci_shared.comment_repo_paths import find_comment_repo_path_problems
from py_ci_shared.skip_as_pass import find_skip_as_pass

_BINARY = b"\x89PNG\r\n\x1a\n\x00\xff\xfe\x00binary"


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_binary_file_is_not_text(tmp_path: Path):
    f = tmp_path / "icon.png"
    _write(f, _BINARY)
    assert read_text_if_not_binary(f) is None


def test_text_file_is_still_read(tmp_path: Path):
    f = tmp_path / "run.sh"
    _write(f, b"#!/bin/sh\necho hi\n")
    assert read_text_if_not_binary(f) == "#!/bin/sh\necho hi\n"


def test_undecodable_text_is_still_a_read_error(tmp_path: Path):
    # No NUL in the probe window, so it is text, and invalid UTF-8: it must stay an unreadable finding.
    f = tmp_path / "latin.sh"
    _write(f, b"# caf\xe9\necho hi\n")
    corpus = read_text_corpus(tmp_path, patterns=("*",), skip=())
    assert [p.rel for p in corpus.unreadable] == ["latin.sh"]


def test_text_corpus_skips_binary_without_reporting_it(tmp_path: Path):
    _write(tmp_path / "assets" / "logo.png", _BINARY)
    _write(tmp_path / "ok.txt", b"plain\n")
    corpus = read_text_corpus(tmp_path, patterns=("*",), skip=())
    assert [f.rel for f in corpus.files] == ["ok.txt"]
    assert corpus.unreadable == []


def test_skip_as_pass_reports_no_unreadable_for_a_binary_under_tool(tmp_path: Path):
    _write(tmp_path / "tool" / "profile.prof", _BINARY)
    _write(tmp_path / "tool" / "guard.sh", b'echo "SKIPPED: no docker"\nexit 0\n')
    found = find_skip_as_pass(tmp_path)
    assert not any("unreadable" in key for key in found)
    assert any(key.startswith("tool/guard.sh:") for key in found)


def test_comment_repo_paths_ignores_a_binary_under_tools(tmp_path: Path):
    _write(tmp_path / "tools" / "dump.zip", _BINARY)
    _write(tmp_path / "scripts" / "run.sh", b"# see tools/missing.sh\n")
    problems = find_comment_repo_path_problems(tmp_path, use_git=False)
    assert [(p.path, p.rule) for p in problems] == [("scripts/run.sh", "comment-repo-path")]


@pytest.mark.parametrize("encoding, mark", [("utf-16-le", codecs.BOM_UTF16_LE), ("utf-16-be", codecs.BOM_UTF16_BE), ("utf-32-le", codecs.BOM_UTF32_LE)])
def test_utf_16_and_utf_32_text_with_a_mark_is_text(tmp_path, encoding, mark):
    """What ``>`` writes in Windows PowerShell 5.1. It holds NUL bytes, so it was skipped as a binary file."""
    f = tmp_path / "run.ps1"
    f.write_bytes(mark + "$home = 'C:/Users/alice'\n".encode(encoding))
    assert read_text_if_not_binary(f) == "$home = 'C:/Users/alice'\n"
    assert [t.rel for t in read_text_corpus(tmp_path, patterns=("*",), skip=()).files] == ["run.ps1"]


@pytest.mark.parametrize("content", [b"\xff\xfe\x00\xd8", b"\xff\xfea\x00\x00\x00"])
def test_bytes_that_only_start_like_utf_16_stay_binary(tmp_path, content):
    f = tmp_path / "blob.bin"
    f.write_bytes(content)
    assert read_text_if_not_binary(f) is None


@pytest.mark.parametrize("content", [b"x = 1\n\x00\n", codecs.BOM_UTF16_LE + "x = 1\n".encode("utf-16-le")])
def test_a_python_file_with_nul_bytes_is_reported_not_skipped(tmp_path, content):
    """The interpreter refuses such a file, so a gate that could not judge it must say so."""
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "test_broken.py").write_bytes(content)
    (tmp_path / "image.png").write_bytes(b"\x89PNG\x00")
    corpus = read_text_corpus(tmp_path, patterns=("*",), skip=())
    assert [f.rel for f in corpus.files] == ["ok.py"]
    assert [p.rel for p in corpus.unreadable] == ["test_broken.py"]


def test_the_text_of_files_the_caller_does_not_need_is_not_kept(tmp_path):
    """They are still read, so an undecodable one is reported and the count of files is the same."""
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b.dart").write_bytes(b"var x = 1;\n")
    (tmp_path / "c.py").write_bytes("# caf\u00e9\n".encode("latin-1"))
    corpus = read_text_corpus(tmp_path, patterns=("*",), skip=(), keep_text=lambda rel: rel.endswith(".dart"))
    assert {f.rel: f.text for f in corpus.files} == {"a.py": "", "b.dart": "var x = 1;\n"}
    assert [p.rel for p in corpus.unreadable] == ["c.py"]
