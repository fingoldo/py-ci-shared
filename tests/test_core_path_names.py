"""The paths of one listing block share the spelling of their folder names and still compare, sort and hash as before."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from py_ci_shared._core.corpus import listings_shared, one_path


def test_a_shared_path_equals_and_sorts_like_a_plain_one(tmp_path: Path) -> None:
    names = ["B/One.py", "a/two.py", "a/One.py", "b/three.py"]
    with listings_shared():
        shared = [one_path(tmp_path / name) for name in names]
    plain = [tmp_path / name for name in names]
    assert shared == plain and set(shared) == set(plain) and sorted(shared) == sorted(plain)
    assert [hash(path) for path in shared] == [hash(path) for path in plain]


@pytest.mark.skipif(os.name != "nt" or sys.version_info >= (3, 12), reason="only a Windows path of Python before 3.12 keeps a lower-cased copy of its parts")
def test_two_files_of_a_folder_keep_one_copy_of_its_name(tmp_path: Path) -> None:
    with listings_shared():
        one, other = one_path(tmp_path / "Folder" / "a.py"), one_path(tmp_path / "Folder" / "b.py")
    assert one._cparts[-2] == "folder" and one._cparts[-2] is other._cparts[-2]  # type: ignore[attr-defined]
