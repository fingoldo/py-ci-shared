"""The code-audit result memo: its key follows the content of the scanned tree and of the scanner package, not modification times."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from py_ci_shared.code_audit import _scan_cache as sc
from py_ci_shared.code_audit._base import Finding


@pytest.fixture(autouse=True)
def _private_memo(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "_cache_dir", lambda: tmp_path / "memo")
    (tmp_path / "memo").mkdir()
    monkeypatch.setattr(sc, "_DIGESTS", {})
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "scanner.py").write_text("RULE = 1\n", encoding="utf-8")
    monkeypatch.setattr(sc, "_PACKAGE_DIR", package)
    return package


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "src"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    return root


def _key(root: Path, exclude=frozenset()):
    return sc.cache_key(root, ["default_via_or"], exclude, ())


def test_the_package_signed_is_the_whole_py_ci_shared_package(monkeypatch):
    monkeypatch.undo()  # the autouse fixture pointed it at a temp package; this reads the real constant
    assert sc._PACKAGE_DIR.name == "py_ci_shared"
    assert (sc._PACKAGE_DIR / "code_audit").is_dir() and (sc._PACKAGE_DIR / "_core").is_dir()


def test_a_touch_without_a_content_change_keeps_the_key(tmp_path):
    root = _tree(tmp_path)
    before = _key(root)
    later = time.time_ns() + 10_000_000_000
    os.utime(root / "pkg" / "mod.py", ns=(later, later))
    assert _key(root) == before


def test_a_rewrite_with_the_same_size_and_new_bytes_changes_the_key(tmp_path):
    root = _tree(tmp_path)
    before = _key(root)
    (root / "pkg" / "mod.py").write_text("x = 2\n", encoding="utf-8")
    later = time.time_ns() + 10_000_000_000
    os.utime(root / "pkg" / "mod.py", ns=(later, later))
    assert _key(root) != before


def test_a_file_that_is_not_python_counts(tmp_path):
    root = _tree(tmp_path)
    before = _key(root)
    (root / "pkg" / "schema.sql").write_text("SELECT 1;\n", encoding="utf-8")
    assert _key(root) != before


def test_an_excluded_directory_does_not_change_the_key(tmp_path):
    root = _tree(tmp_path)
    exclude = frozenset({"legacy"})
    before = _key(root, exclude)
    (root / "legacy").mkdir()
    (root / "legacy" / "old.py").write_text("y = 1\n", encoding="utf-8")
    assert _key(root, exclude) == before


def test_a_change_anywhere_in_the_scanner_package_changes_the_key(tmp_path, _private_memo):
    root = _tree(tmp_path)
    before = _key(root)
    (_private_memo / "scanner.py").write_text("RULE = 2\n", encoding="utf-8")
    later = time.time_ns() + 10_000_000_000
    os.utime(_private_memo / "scanner.py", ns=(later, later))
    assert _key(root) != before


def test_a_stored_result_is_loaded_for_the_same_signature_only(tmp_path):
    root = _tree(tmp_path)
    digest, signature = _key(root)
    finding = Finding(check="default_via_or", severity="P2", file="pkg/mod.py", line=1, snippet="x = 1", detail="why")
    sc.store(digest, signature, [finding], {"scanner": "ValueError: boom"})
    assert sc.load(digest, signature) == ([finding], {"scanner": "ValueError: boom"})
    (root / "pkg" / "mod.py").write_text("x = 3\n", encoding="utf-8")
    later = time.time_ns() + 10_000_000_000
    os.utime(root / "pkg" / "mod.py", ns=(later, later))
    assert sc.load(digest, _key(root)[1]) is None


def test_the_signature_reads_a_file_through_the_shared_bytes_cache(tmp_path):
    """The signature opened every file and the parse then opened it again: on NTFS with a scanner the open is the cost (13 s of mlframe's 25 s gate, py-spy)."""
    from py_ci_shared._core import source

    root = _tree(tmp_path)
    target = root / "pkg" / "mod.py"
    old = time.time() - 3600
    os.utime(target, (old, old))
    sc._file_digest(target, target.stat())
    assert str(target) in source._BYTES


def _age(root: Path) -> None:
    """Make every file under *root* old enough to count as settled."""
    old = time.time() - 3600
    for path in root.rglob("*"):
        if path.is_file():
            os.utime(path, (old, old))


def test_a_new_process_reuses_the_digests_of_settled_files_the_last_one_stored(tmp_path, monkeypatch, _private_memo):
    """Hashing the tree and the package took 13 s of mlframe's 25 s gate on every fresh process; their stat takes under a second."""
    root = _tree(tmp_path)
    _age(root)
    _age(_private_memo)
    first = _key(root)

    def must_not_read(path):
        raise AssertionError(f"hashed {path} again")

    monkeypatch.setattr(sc, "_DIGESTS", {})  # a new process: nothing in memory
    monkeypatch.setattr(sc, "_store_dir", None)
    monkeypatch.setattr(sc, "read_bytes_cached", must_not_read)
    assert _key(root) == first


def test_a_stored_digest_is_not_reused_once_the_file_changed(tmp_path, monkeypatch):
    root = _tree(tmp_path)
    _age(root)
    first = _key(root)
    target = root / "pkg" / "mod.py"
    target.write_text("x = 22\n", encoding="utf-8")  # a different size
    _age(root)
    monkeypatch.setattr(sc, "_DIGESTS", {})
    monkeypatch.setattr(sc, "_store_dir", None)
    assert _key(root) != first


def test_a_file_written_just_now_is_never_stored(tmp_path, monkeypatch):
    """A file inside the timestamp granularity of its own hashing could be rewritten with the same size and mtime."""
    root = _tree(tmp_path)  # fresh mtimes
    _key(root)
    stored = sc.read_cache_json(sc._cache_dir() / sc._STORE_FILE) if (sc._cache_dir() / sc._STORE_FILE).exists() else {}
    assert str(root / "pkg" / "mod.py") not in stored


def test_the_digests_on_disk_are_let_go_once_the_key_is_known(tmp_path, monkeypatch):
    """On mlframe they were 18 MB that stayed in every process to its end; the file on disk keeps them for the next one."""
    root = _tree(tmp_path)
    _age(root)
    first = _key(root)
    assert not sc._store
    assert str(root / "pkg" / "mod.py") in sc.read_cache_json(sc._cache_dir() / sc._STORE_FILE)
    monkeypatch.setattr(sc, "_DIGESTS", {})
    assert _key(root) == first


def test_the_scandir_signature_lists_what_the_os_walk_signature_listed(tmp_path):
    """Same entries, same order, same bytes hashed as the walk it replaced (nested directories, an excluded directory, a file with a non-ASCII name)."""
    import hashlib

    root = _tree(tmp_path)
    (root / "pkg" / "deep" / "deeper").mkdir(parents=True)
    (root / "pkg" / "deep" / "deeper" / "z.sql").write_text("SELECT 2;\n", encoding="utf-8")
    (root / "pkg" / "b\u00e9ta.py").write_text("y = 2\n", encoding="utf-8")
    (root / "legacy").mkdir()
    (root / "legacy" / "old.py").write_text("y = 1\n", encoding="utf-8")
    exclude = frozenset({"legacy"})
    entries = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in exclude]
        for name in filenames:
            full = Path(dirpath) / name
            entries.append((full.relative_to(root).as_posix(), hashlib.sha256(full.read_bytes()).hexdigest()))
    entries.sort()
    assert sc._signature(root, exclude) == hashlib.sha256(repr(entries).encode("utf-8")).hexdigest()
