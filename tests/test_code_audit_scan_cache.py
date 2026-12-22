"""The code audit's memo of a whole run: one entry per interpreter, and workers that write it at the same time do not collide."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from py_ci_shared.code_audit import _scan_cache
from py_ci_shared.code_audit._base import Finding

FINDING = Finding(check="unparsable", severity="P2", file="new_syntax.py", line=1, snippet="", detail="invalid syntax")


@pytest.fixture
def cache(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path / "home"))
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "new_syntax.py").write_text("type X = int\n", encoding="utf-8")
    return tmp_path / "pkg"


def test_the_result_of_one_interpreter_is_not_served_to_another(cache, monkeypatch):
    """``type X = int`` parses on 3.12 and not on 3.11: a clean result from the one hid the finding of the other, and the other way round."""
    monkeypatch.setattr(_scan_cache, "interpreter_identity", lambda: "CPython 3.14.0")
    new = _scan_cache.cache_key(cache, ["unparsable"], frozenset())
    _scan_cache.store(*new, [], {})
    assert _scan_cache.load(*new) == ([], {})

    monkeypatch.setattr(_scan_cache, "interpreter_identity", lambda: "CPython 3.11.5")
    old = _scan_cache.cache_key(cache, ["unparsable"], frozenset())
    assert _scan_cache.load(*old) is None
    _scan_cache.store(*old, [FINDING], {})
    assert _scan_cache.load(*old) == ([FINDING], {})
    assert _scan_cache.load(*new) == ([], {})  # both stay: switching interpreters does not throw the other one's entry away


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to replace a file that is open")
def test_a_worker_that_is_writing_the_same_entry_does_not_lose_ours(cache):
    digest, signature = _scan_cache.cache_key(cache, ["unparsable"], frozenset())
    shared_name = _scan_cache._cache_dir() / f"{digest}.tmp"
    with open(shared_name, "w", encoding="utf-8"):  # the name every worker used to write to
        _scan_cache.store(digest, signature, [FINDING], {})
    assert _scan_cache.load(digest, signature) == ([FINDING], {})


def test_the_temporary_name_belongs_to_the_process(cache, monkeypatch):
    seen: list[str] = []
    real = _scan_cache.replace_file
    monkeypatch.setattr(_scan_cache, "replace_file", lambda source, target: seen.append(Path(source).name) or real(source, target))
    digest, signature = _scan_cache.cache_key(cache, ["unparsable"], frozenset())
    seen.clear()
    monkeypatch.setattr(_scan_cache.os, "getpid", lambda: 4711)
    _scan_cache.store(digest, signature, [], {})
    assert seen == [f"{digest}.4711.tmp"]
