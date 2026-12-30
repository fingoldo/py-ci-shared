"""``files_there`` answers as ``Path.is_file`` does, from one listing for each folder."""

import os
import sys
from pathlib import Path

import pytest

from py_ci_shared._core import folders


def test_the_answer_is_that_of_is_file(tmp_path, monkeypatch):
    (tmp_path / "a" / "b.py").mkdir(parents=True)
    for name in ("one.py", "two.py", "three.txt"):
        (tmp_path / "a" / name).write_text("", encoding="utf-8")
    asked = [tmp_path / "a" / name for name in ("two.py", "gone.py", "one.py", "b.py", "three.txt", "ONE.py")] + [tmp_path / "nowhere" / "x.py", tmp_path]
    assert folders.files_there(iter(asked)) == [path for path in asked if path.is_file()]
    monkeypatch.chdir(tmp_path / "a")
    assert folders.files_there([Path("one.py"), Path("gone.py")]) == [Path("one.py")]


def test_a_file_that_the_listing_shows_is_not_asked_about_again(tmp_path, monkeypatch):
    files = [tmp_path / f"m{i}.py" for i in range(10)]
    for file in files:
        file.write_text("", encoding="utf-8")
    monkeypatch.setattr(Path, "is_file", lambda self: (_ for _ in ()).throw(AssertionError(f"asked about {self}")))
    assert folders.files_there(files) == files


def test_a_listing_says_what_the_disk_says_about_each_path(tmp_path, monkeypatch):
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    old, young = tmp_path / "pkg" / "old.py", tmp_path / "pkg" / "young.py"
    for file in (old, young):
        file.write_text("x = 1\n", encoding="utf-8")
    os.utime(old, (1_000_000_000, 1_000_000_000))
    names = ("old.py", "OLD.PY", "gone.py", "sub", "sub/gone.py", "nowhere", "nowhere/x/y.py", "old.py/x.py", "old.py.", "..", ".")
    paths = [os.path.join(str(tmp_path), "pkg", *name.split("/")) for name in names] + [str(tmp_path), os.path.splitdrive(str(tmp_path))[0] + os.sep]
    listing = folders.Listing()
    assert {p: listing.kind(p) for p in paths} == {p: "file" if os.path.isfile(p) else "folder" if os.path.isdir(p) else "" for p in paths}
    for file in (old, young):
        assert listing.signature(str(file)) == (file.stat().st_mtime_ns, file.stat().st_size)
    assert listing.signature(str(tmp_path / "gone.py")) is None


@pytest.mark.skipif(sys.platform != "win32", reason="a listing carries time and size on Windows only")
def test_a_listing_asks_the_disk_once_for_a_folder_and_not_for_its_files(tmp_path, monkeypatch):
    files = [tmp_path / f"m{i}.py" for i in range(10)]
    for file in files:
        file.write_text("", encoding="utf-8")
        os.utime(file, (1_000_000_000, 1_000_000_000))
    listed = []
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda folder: listed.append(folder) or real(folder))
    monkeypatch.setattr(os, "stat", lambda path, **_: (_ for _ in ()).throw(AssertionError(f"asked about {path}")))
    listing = folders.Listing()
    answers = [(listing.kind(str(file)), listing.signature(str(file))) for file in files] + [listing.kind(str(tmp_path / f"gone{i}.py")) for i in range(10)]
    monkeypatch.undo()
    assert answers == [("file", (1_000_000_000 * 10**9, 0))] * 10 + [""] * 10
    assert listed == [str(tmp_path)]
