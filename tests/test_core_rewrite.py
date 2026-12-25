"""``_core.rewrite``: a file of the user gets the whole new content or keeps the old one, and a file is moved without writing over another."""

from __future__ import annotations

import errno
import os
import sys

import pytest

from py_ci_shared._core import rewrite
from py_ci_shared._core.rewrite import FileChangedError, place_file, rewrite_file, take_file


def test_the_new_content_replaces_the_old(tmp_path):
    path = tmp_path / "profile"
    path.write_bytes(b"old\n")
    rewrite_file(path, b"old\n", b"new\n")
    assert path.read_bytes() == b"new\n" and os.listdir(tmp_path) == ["profile"]


def test_a_file_that_changed_meanwhile_is_left_alone(tmp_path):
    path = tmp_path / "profile"
    path.write_bytes(b"saved by an editor\n")
    with pytest.raises(FileChangedError, match="another program changed the file"):
        rewrite_file(path, b"old\n", b"new\n")
    assert path.read_bytes() == b"saved by an editor\n" and os.listdir(tmp_path) == ["profile"]


@pytest.mark.parametrize("step", ["fsync", "replace_file"])
def test_a_write_that_fails_leaves_the_old_content_and_no_second_file(tmp_path, monkeypatch, step):
    """A full disk, in the one case while the new content is written, in the other at the rename."""
    path = tmp_path / "profile"
    path.write_bytes(b"old\n")

    def full(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(rewrite.os if step == "fsync" else rewrite, step, full)
    with pytest.raises(OSError, match="No space left"):
        rewrite_file(path, b"old\n", b"new\n")
    assert path.read_bytes() == b"old\n" and os.listdir(tmp_path) == ["profile"]


def test_a_read_only_file_is_refused(tmp_path):
    path = tmp_path / "profile"
    path.write_bytes(b"old\n")
    path.chmod(0o444)
    try:
        if os.access(path, os.W_OK):
            pytest.skip("this account may write to a read-only file")
        with pytest.raises(PermissionError, match="read-only"):
            rewrite_file(path, b"old\n", b"new\n")
        assert path.read_bytes() == b"old\n"
    finally:
        path.chmod(0o644)


def test_a_link_stays_a_link(tmp_path):
    path = tmp_path / "dotfiles" / "profile"
    path.parent.mkdir()
    path.write_bytes(b"old\n")
    link = tmp_path / "profile"
    try:
        link.symlink_to(path)
    except OSError:
        pytest.skip("this account cannot make symbolic links")
    rewrite_file(link, b"old\n", b"new\n")
    assert link.is_symlink() and path.read_bytes() == b"new\n"


@pytest.mark.skipif(sys.platform == "win32", reason="file modes")
def test_the_mode_of_the_file_stays(tmp_path):
    path = tmp_path / "hook"
    path.write_bytes(b"old\n")
    path.chmod(0o750)
    rewrite_file(path, b"old\n", b"new\n")
    assert path.stat().st_mode & 0o777 == 0o750


def _refuse(code: int, *functions: str):
    """The functions of ``os`` answer with the error *code*, as they do on another drive or on a file system without links."""

    def patched(monkeypatch: pytest.MonkeyPatch) -> None:
        def refuse(*_args, **_kwargs):
            raise OSError(code, os.strerror(code))

        for name in functions:
            monkeypatch.setattr(rewrite.os, name, refuse)

    return patched


#: Every way in which a file gets from one place to another: a rename or a link, and the copy for places where neither works.
WAYS = {
    "same drive": lambda monkeypatch: None,
    "another drive": lambda monkeypatch: (
        _refuse(errno.EXDEV, "rename", "link")(monkeypatch),
        monkeypatch.setattr(rewrite, "replace_file", lambda *_args: _refuse_now(errno.EXDEV)),
    ),
    "no links": _refuse(errno.EPERM, "link"),
}


def _refuse_now(code: int) -> None:
    raise OSError(code, os.strerror(code))


@pytest.mark.parametrize("way", WAYS)
def test_a_file_is_taken_away_and_put_in_place(tmp_path, monkeypatch, way):
    WAYS[way](monkeypatch)
    here, there = tmp_path / "file.txt", tmp_path / "kept" / "deep" / "file.txt"
    here.write_bytes(b"text\r\n")
    here.chmod(0o444)
    os.utime(here, (1_600_000_000, 1_600_000_000))
    assert take_file(here, there) and there.read_bytes() == b"text\r\n" and not here.exists()
    assert not take_file(here, there) and there.exists(), "nothing stands there any more, and what was taken before stays"
    assert place_file(there, here) and here.read_bytes() == b"text\r\n" and not there.exists()
    assert not os.access(here, os.W_OK) or os.name != "nt", "still read-only"
    assert here.stat().st_mtime == 1_600_000_000, "make and other tools go by the time of the last change"
    here.chmod(0o644)


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("kind", ["file", "folder"])
def test_nothing_is_put_over_what_stands_there(tmp_path, monkeypatch, way, kind):
    """What another program saved in the meantime is the only copy of it."""
    WAYS[way](monkeypatch)
    source, target = tmp_path / "mine", tmp_path / "theirs"
    source.write_bytes(b"mine")
    if kind == "file":
        target.write_bytes(b"theirs")
    else:
        target.mkdir()
    assert not place_file(source, target)
    assert source.read_bytes() == b"mine" and (target.is_dir() if kind == "folder" else target.read_bytes() == b"theirs")


def test_a_file_that_is_saved_while_it_is_copied_is_copied_again(tmp_path, monkeypatch):
    WAYS["another drive"](monkeypatch)
    source, target = tmp_path / "file.txt", tmp_path / "kept.txt"
    source.write_bytes(b"first")
    copy, copies = rewrite.shutil.copy2, []

    def saved_meanwhile(old, new, **options):
        copy(old, new, **options)
        copies.append(new)
        if len(copies) == 1:
            source.write_bytes(b"second version")

    monkeypatch.setattr(rewrite.shutil, "copy2", saved_meanwhile)
    assert take_file(source, target) and target.read_bytes() == b"second version" and len(copies) == 2 and not source.exists()


def test_a_file_that_is_deleted_while_it_is_copied_is_not_there(tmp_path, monkeypatch):
    WAYS["another drive"](monkeypatch)
    source, target = tmp_path / "file.txt", tmp_path / "kept.txt"
    source.write_bytes(b"text")
    copy = rewrite.shutil.copy2

    def deleted_meanwhile(old, new, **options):
        copy(old, new, **options)
        source.unlink()

    monkeypatch.setattr(rewrite.shutil, "copy2", deleted_meanwhile)
    assert not take_file(source, target) and not target.exists()


def test_a_file_that_a_program_holds_open_stays_in_one_place(tmp_path, monkeypatch):
    WAYS["another drive"](monkeypatch)
    source, target = tmp_path / "file.txt", tmp_path / "kept.txt"
    source.write_bytes(b"text")
    unlink = rewrite.os.unlink

    def held_open(path):
        if path.endswith("file.txt"):
            raise PermissionError(errno.EACCES, "another program uses this file")
        unlink(path)

    monkeypatch.setattr(rewrite.os, "unlink", held_open)
    with pytest.raises(PermissionError, match="another program uses"):
        take_file(source, target)
    assert source.read_bytes() == b"text" and not target.exists()


def test_a_copy_that_fails_leaves_no_half_file(tmp_path, monkeypatch):
    WAYS["another drive"](monkeypatch)
    source, target = tmp_path / "mine", tmp_path / "there"
    source.write_bytes(b"mine")

    def full(_old, new):
        new.write(b"mi")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(rewrite.shutil, "copyfileobj", full)
    with pytest.raises(OSError, match="No space left"):
        place_file(source, target)
    assert source.read_bytes() == b"mine" and not target.exists()


@pytest.mark.parametrize("way", WAYS)
def test_a_link_is_moved_as_a_link(tmp_path, monkeypatch, way):
    here, there = tmp_path / "link", tmp_path / "kept" / "link"
    try:
        here.symlink_to("nowhere")
    except OSError:
        pytest.skip("this account cannot make symbolic links")
    WAYS[way](monkeypatch)
    assert take_file(here, there) and os.readlink(there) == "nowhere" and not here.is_symlink()
    assert place_file(there, here) and os.readlink(here) == "nowhere" and not there.is_symlink()


def test_a_folder_in_the_place_of_the_file_is_no_missing_file(tmp_path):
    """``src/a.py/x`` when ``src/a.py`` is a file: nothing can stand there, so there is nothing to take."""
    (tmp_path / "a.py").write_bytes(b"text")
    assert not take_file(tmp_path / "a.py" / "x", tmp_path / "kept")


def test_a_name_longer_than_260_characters_works(tmp_path):
    folder = rewrite.full_path(tmp_path)
    for number in range(6):
        folder = os.path.join(folder, f"{number}" * 60)
    os.makedirs(folder)
    with open(os.path.join(folder, "file"), "wb") as handle:
        handle.write(b"text")
    long_name = folder.removeprefix("\\\\?\\")
    assert take_file(os.path.join(long_name, "file"), tmp_path / "taken") and (tmp_path / "taken").read_bytes() == b"text"
    assert place_file(tmp_path / "taken", os.path.join(long_name, "file")) and os.listdir(folder) == ["file"]
    rewrite.shutil.rmtree(os.path.join(rewrite.full_path(tmp_path), "0" * 60))
