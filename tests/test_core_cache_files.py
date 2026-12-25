"""``_core.cache_files``: a cache file is written whole or not at all, by every cache of this package, and an entry that nobody asks for goes away."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from py_ci_shared import _repo_symbol_scan, api_floor, embedded_postgres
from py_ci_shared._core import cache_files, gate_cache
from py_ci_shared._core.cache_files import KEEP_DAYS, drop_old_entries, read_cache_json, user_cache_dir, write_cache_json
from py_ci_shared.code_audit import _scan_cache
from py_ci_shared.code_audit.registry import run_all_checked

HEX = "0123456789abcdef" * 4


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> "Any":
    """An empty home directory, and nothing remembered of the caches that this process has used."""
    home = tmp_path / "home"
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
    monkeypatch.delenv("PY_CI_SHARED_SYMBOL_CACHE_DIR", raising=False)
    monkeypatch.setattr(cache_files, "_swept", set())
    api_floor._result_dir_of.cache_clear()
    yield home
    api_floor._result_dir_of.cache_clear()


@pytest.fixture
def no_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process that was started without ``USERPROFILE``, or without ``HOME`` by a user id that the password database does not know."""

    def nobody(_cls: type) -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr("pathlib.Path.home", classmethod(nobody))
    for name in ("PY_CI_SHARED_SYMBOL_CACHE_DIR", "PY_CI_SHARED_CACHE", "PG_BIN"):
        monkeypatch.delenv(name, raising=False)


def _store_digests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_scan_cache, "_store_dir", _scan_cache._cache_dir())
    monkeypatch.setattr(_scan_cache, "_store", {"a.py": [1, 2, "digest"]})
    monkeypatch.setattr(_scan_cache, "_store_dirty", True)
    _scan_cache._save_store()


def _remember_a_pass(_: pytest.MonkeyPatch) -> None:
    folder = Path(__file__).parent / "canary" / "skip_as_pass"
    gate_cache.tree_digest(folder)
    gate_cache.record(folder, "key")


#: ``name: a write of that cache``. Each new cache on disk belongs here.
WRITES: "dict[str, Callable[[pytest.MonkeyPatch], None]]" = {
    "code audit result": lambda _: _scan_cache.store(HEX, ("signature",), [], {}),
    "code audit digests": _store_digests,
    "vermin result": lambda _: api_floor._store_result(HEX, ["C:/a.py:1:2:3.9:x"]),
    "repository symbols": lambda _: _repo_symbol_scan._save(_repo_symbol_scan.cache_dir(), {"a.py": [1, 2, ["name"]]}),
    "gate cache": _remember_a_pass,
}


def _files(home: Path) -> "dict[str, str]":
    return {path.relative_to(home).as_posix(): path.read_text(encoding="utf-8") for path in home.rglob("*") if path.is_file()}


@pytest.mark.parametrize("cache", WRITES)
def test_a_write_that_fails_leaves_the_old_file_and_nothing_else(cache, home, monkeypatch):
    """On a full disk each run left its temporary file behind: 14.8 MB for one digest table."""
    WRITES[cache](monkeypatch)
    before = _files(home)
    assert len(before) == 1

    def full(document: object, handle: Any, **_options: Any) -> None:
        handle.write('{"half')
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cache_files.json, "dump", full)
    WRITES[cache](monkeypatch)
    assert _files(home) == before


@pytest.mark.parametrize("cache", [name for name in WRITES if name not in ("code audit digests", "repository symbols")])
def test_without_a_home_directory_nothing_is_written_and_nothing_fails(cache, no_home, monkeypatch):
    """``Path.home()`` raises ``RuntimeError`` then, and every handler here waits for ``OSError``: each gate ended with exit code 2."""
    WRITES[cache](monkeypatch)


def test_without_a_home_directory_every_file_is_judged(no_home, tmp_path):
    source = tmp_path / "module.py"
    source.write_text("def same(x):\n    return x == float('nan')\n", encoding="utf-8")
    _aged(source, 1, source.read_text(encoding="utf-8"))
    for _ in range(2):
        findings, failed = run_all_checked(tmp_path, checks=["nan_equality"], parallel=False)
        assert [finding.line for finding in findings] == [2] and not failed
        assert _repo_symbol_scan.scan_symbols([source]) == (frozenset({"same", "nan"}), [])
        assert api_floor._load_result(HEX) is None


def test_without_a_home_directory_other_postgres_binaries_are_still_found(no_home, tmp_path, monkeypatch, capsys):
    for name in ("initdb", "pg_ctl"):
        (tmp_path / f"{name}{embedded_postgres._EXE}").touch()
    assert embedded_postgres.find_pg_bin(str(tmp_path)) == tmp_path
    with pytest.raises(SystemExit) as stopped:
        embedded_postgres.main(["fetch"])
    assert stopped.value.code == 2 and "PY_CI_SHARED_CACHE" in capsys.readouterr().err


def test_two_writes_of_one_entry_use_two_temporary_files(tmp_path, monkeypatch):
    staged = []
    real = cache_files.replace_file
    monkeypatch.setattr(cache_files, "replace_file", lambda source, target: staged.append(str(source)) or real(source, target))
    for number in range(2):
        write_cache_json(tmp_path / "entry.json", {"number": number})
    assert len(set(staged)) == 2 and {os.path.dirname(path) for path in staged} == {str(tmp_path)}
    assert read_cache_json(tmp_path / "entry.json") == {"number": 1}


def _aged(path: Path, days: float, text: str = "{}") -> Path:
    path.write_text(text, encoding="utf-8")
    then = time.time() - days * 86_400
    os.utime(path, (then, then))
    return path


def test_old_entries_go_and_everything_else_stays(tmp_path, monkeypatch):
    monkeypatch.setattr(cache_files, "_swept", set())
    gone = [
        _aged(tmp_path / f"{HEX}.json", KEEP_DAYS + 1),
        _aged(tmp_path / f"{HEX}.4711.tmp", 2),
        _aged(tmp_path / f"{HEX}.tmp", 2),
        _aged(tmp_path / f".{HEX}.json.x_1y.tmp", 2),
        _aged(tmp_path / "file-digests.4711.tmp", 2),
    ]
    kept = [
        _aged(tmp_path / f"{HEX[::-1]}.json", KEEP_DAYS - 1),
        _aged(tmp_path / f"{HEX}.4712.tmp", 0.5),
        _aged(tmp_path / "file-digests.json", 400),
        _aged(tmp_path / "notes.json", 400),
        _aged(tmp_path / "notes.tmp", 400),
        _aged(tmp_path / f"{HEX}.json.bak", 400),
    ]
    (tmp_path / f"{HEX[1:]}0.json").mkdir()
    drop_old_entries(tmp_path)
    assert not [path.name for path in gone if path.exists()]
    assert not [path.name for path in kept if not path.exists()] and (tmp_path / f"{HEX[1:]}0.json").is_dir()


def test_a_directory_is_swept_once_and_a_missing_one_is_no_error(tmp_path, monkeypatch):
    monkeypatch.setattr(cache_files, "_swept", set())
    drop_old_entries(tmp_path / "missing")
    drop_old_entries(tmp_path)
    late = _aged(tmp_path / f"{HEX}.json", KEEP_DAYS + 1)
    drop_old_entries(tmp_path)
    assert late.exists()


@pytest.mark.parametrize(("days", "renewed"), [(1, False), (KEEP_DAYS / 2, True)])
def test_an_entry_that_is_read_stays(tmp_path, monkeypatch, days, renewed):
    monkeypatch.setattr(cache_files, "_swept", set())
    entry = _aged(tmp_path / f"{HEX}.json", days)
    before = entry.stat().st_mtime
    assert read_cache_json(entry) == {}
    assert (entry.stat().st_mtime > before) is renewed


@pytest.mark.parametrize("cache", ["code audit result", "vermin result"])
def test_the_caches_named_by_content_sweep_their_directory(cache, home, monkeypatch):
    WRITES[cache](monkeypatch)
    entry = next(home.rglob("*.json"))
    old = _aged(entry.with_name(f"{HEX[::-1]}.json"), KEEP_DAYS + 1)
    monkeypatch.setattr(cache_files, "_swept", set())
    api_floor._result_dir_of.cache_clear()
    WRITES[cache](monkeypatch)
    assert entry.exists() and not old.exists()


@pytest.mark.skipif(os.name != "posix", reason="file modes")
def test_the_cache_directory_is_private(home):
    assert user_cache_dir("a", "b").stat().st_mode & 0o777 == 0o700


def test_a_torn_file_reads_as_a_miss(tmp_path):
    (tmp_path / "entry.json").write_text('{"half', encoding="utf-8")
    with pytest.raises(ValueError):
        read_cache_json(tmp_path / "entry.json")
    with pytest.raises(OSError):
        read_cache_json(tmp_path / "missing.json")


def test_every_cache_writes_through_this_module():
    """A sixth cache with a writer of its own would bring the leftovers back. ``json.dump`` to a file is how each of them began."""
    source = Path(cache_files.__file__).resolve().parents[1]
    writers = [path.relative_to(source).as_posix() for path in sorted(source.rglob("*.py")) if "json.dump(" in path.read_text(encoding="utf-8")]
    assert writers == ["_core/cache_files.py"], json.dumps(writers)
