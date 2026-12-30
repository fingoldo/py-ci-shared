"""`_core.source`: decoding like the interpreter, typed errors, and a parse cache that notices edits."""

from __future__ import annotations

import ast
import os
import sys
import threading
import time
import warnings
from pathlib import Path

import pytest

from py_ci_shared._core import SourceParseError, SourceReadError, clear_parse_cache, parse_file, parse_source, read_source, scan_python
from py_ci_shared._core import source
from py_ci_shared._core.source import check_parses, parse_cache_size, parse_expression, parse_text, quiet_parse, read_bytes_cached


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_parse_cache()
    yield
    clear_parse_cache()


def _write(tmp_path: Path, data: bytes, name: str = "m.py") -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


class TestReadSource:
    def test_a_bom_is_stripped(self, tmp_path):
        p = _write(tmp_path, b"\xef\xbb\xbfx = 1\n")
        assert read_source(p) == "x = 1\n"
        assert read_source(_write(tmp_path, b"x = 1\n", "plain.py")) == "x = 1\n"  # control

    def test_a_bom_is_stripped_for_non_python_text_too(self, tmp_path):
        assert read_source(_write(tmp_path, b"\xef\xbb\xbf{}\n", "b.json")) == "{}\n"
        assert read_source(_write(tmp_path, b"{}\n", "c.json")) == "{}\n"

    def test_undecodable_bytes_raise_a_typed_error_with_the_line(self, tmp_path):
        p = _write(tmp_path, b"a = 1\nb = '\xff'\n")
        with pytest.raises(SourceReadError) as info:
            read_source(p)
        assert info.value.path == p and info.value.line == 2 and info.value.kind == "unreadable"
        assert read_source(_write(tmp_path, "b = '\u00ff'\n".encode(), "ok.py")) == "b = '\u00ff'\n"  # control: valid UTF-8

    def test_a_pep263_cookie_is_honoured(self, tmp_path):
        p = _write(tmp_path, b"# -*- coding: latin-1 -*-\ns = '\xe9'\n")
        assert "\u00e9" in read_source(p)
        # control: the same bytes without the cookie are not valid UTF-8
        with pytest.raises(SourceReadError):
            read_source(_write(tmp_path, b"s = '\xe9'\n", "nocookie.py"))

    def test_a_missing_file_is_a_read_error_not_an_oserror(self, tmp_path):
        with pytest.raises(SourceReadError, match="cannot read"):
            read_source(tmp_path / "missing.py")

    def test_the_empty_file(self, tmp_path):
        p = _write(tmp_path, b"")
        assert read_source(p) == ""
        assert isinstance(parse_file(p), ast.Module) and parse_file(p).body == []


class TestParseFile:
    def test_crlf_parses_with_correct_line_numbers(self, tmp_path):
        p = _write(tmp_path, b"x = 1\r\n\r\ny = 2\r\n")
        tree = parse_file(p)
        assert [n.lineno for n in tree.body] == [1, 3]
        source, _ = parse_source(p)
        assert source.splitlines()[2] == "y = 2"

    def test_bom_plus_crlf_parses(self, tmp_path):
        tree = parse_file(_write(tmp_path, b"\xef\xbb\xbfimport os\r\nx = os.sep\r\n"))
        assert isinstance(tree.body[0], ast.Import)

    def test_a_syntax_error_is_typed_with_path_line_and_message(self, tmp_path):
        p = _write(tmp_path, b"x = 1\ndef (:\n")
        with pytest.raises(SourceParseError) as info:
            parse_file(p)
        err = info.value
        assert (err.path, err.line, err.kind) == (p, 2, "unparsable") and err.message
        assert f"{p}:2" in str(err)

    def test_a_nul_byte_is_a_parse_error(self, tmp_path):
        with pytest.raises(SourceParseError):
            parse_file(_write(tmp_path, b"x = 1\x00\n"))

    def test_the_cache_returns_the_same_tree_until_the_file_changes(self, tmp_path):
        p = _write(tmp_path, b"x = 1\n")
        first = parse_file(p)
        assert parse_file(p) is first
        assert parse_cache_size() == 1
        p.write_bytes(b"x = 1\ny = 2\n")  # different size => new key even within one mtime tick
        second = parse_file(p)
        assert second is not first and len(second.body) == 2
        assert parse_cache_size() == 1, "a changed file replaces its entry, it does not accumulate"

    def test_same_size_edit_with_the_same_mtime_is_seen(self, tmp_path):
        p = _write(tmp_path, b"x = 1\n")
        st = p.stat()
        first = parse_file(p)
        p.write_bytes(b"y = 1\n")
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert p.stat().st_mtime_ns == st.st_mtime_ns and p.stat().st_size == st.st_size
        tree = parse_file(p)
        assert tree is not first
        assert isinstance(tree.body[0], ast.Assign) and tree.body[0].targets[0].id == "y"  # type: ignore[attr-defined]

    def test_an_unchanged_file_with_a_touched_mtime_keeps_its_tree(self, tmp_path):
        p = _write(tmp_path, b"x = 1\n")
        first = parse_file(p)
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        assert parse_file(p) is first

    def test_a_parse_error_is_not_cached_as_success(self, tmp_path):
        p = _write(tmp_path, b"def (:\n")
        with pytest.raises(SourceParseError):
            parse_file(p)
        assert parse_cache_size() == 0
        p.write_bytes(b"def f():\n    pass\n")
        assert len(parse_file(p).body) == 1


def test_read_bytes_cached_serves_a_stable_file_without_reopening(tmp_path, monkeypatch):
    """35-F3: an old, unchanged file is opened once per process; a file touched in the last seconds, or changed, is always read afresh."""
    import os
    import time
    from pathlib import Path

    from py_ci_shared._core import source

    source.clear_parse_cache()
    f = tmp_path / "a.txt"
    f.write_bytes(b"one")
    old = time.time() - 3600
    os.utime(f, (old, old))
    opened = []
    real = Path.read_bytes

    def counting(self):
        opened.append(str(self))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", counting)
    assert source.read_bytes_cached(f) == b"one"
    assert source.read_bytes_cached(f) == b"one"
    assert len(opened) == 1, "the second read of an unchanged old file must come from the cache"
    f.write_bytes(b"three")  # size changes, so the signature differs even with the same mtime
    os.utime(f, (old, old))
    assert source.read_bytes_cached(f) == b"three"
    fresh = tmp_path / "b.txt"
    fresh.write_bytes(b"x")
    opened.clear()
    source.read_bytes_cached(fresh)
    source.read_bytes_cached(fresh)
    assert len(opened) == 2, "a file modified moments ago is never trusted to the cache (racy timestamp)"
    source.clear_parse_cache()


def test_subtree_walk_is_memoised_and_keeps_ast_walk_order():
    """35-F1: walking a nested function twice reuses one node list, in exactly ``ast.walk`` order."""
    import ast

    from py_ci_shared._core.node_index import walk

    tree = ast.parse("def f():\n    def g():\n        return 1 + 2\n    return g\n")
    inner = tree.body[0]
    assert list(walk(inner)) == list(ast.walk(inner))
    assert list(walk(tree)) == list(ast.walk(tree))
    first = [n for n in walk(inner)]
    assert all(a is b for a, b in zip(first, walk(inner)))


@pytest.mark.skipif(sys.platform == "win32", reason="Windows st_ctime_ns is the creation time, which a rewrite does not change")
def test_a_same_size_rewrite_with_a_restored_mtime_is_not_served_stale(tmp_path):
    """Audit 42-F6: os.utime restores mtime but not ctime, so the cache signature must include ctime."""
    p = tmp_path / "m.py"
    p.write_text("x=11\n", encoding="utf-8")
    old = time.time() - 100
    os.utime(p, (old, old))
    assert read_bytes_cached(p) == b"x=11\n"
    p.write_text("x=22\n", encoding="utf-8")
    os.utime(p, (old, old))
    assert read_bytes_cached(p) == b"x=22\n"


class TestSizeCap:
    """A file over the scan cap is a typed read error, never read whole into memory (audit 51-T2)."""

    def test_a_file_over_the_cap_is_a_read_error_naming_the_cap(self, tmp_path, monkeypatch):
        from py_ci_shared._core import source as source_mod

        monkeypatch.setattr(source_mod, "MAX_SCANNED_BYTES", 16)
        p = _write(tmp_path, b"X = 1\n" * 10)
        with pytest.raises(SourceReadError, match="larger than 16 bytes, not scanned"):
            read_source(p)
        with pytest.raises(SourceReadError, match="larger than 16 bytes, not scanned"):
            parse_source(p)

    def test_a_file_at_the_cap_is_read(self, tmp_path, monkeypatch):
        from py_ci_shared._core import source as source_mod

        monkeypatch.setattr(source_mod, "MAX_SCANNED_BYTES", 6)
        p = _write(tmp_path, b"X = 1\n")
        assert read_source(p) == "X = 1\n"


@pytest.mark.parametrize("action", ["always", "error"])
@pytest.mark.parametrize("source", ['PATTERN = "\\d"\n', 'PATTERN = "\\d"\n' + "x = 1\n" * 400])
def test_what_python_says_about_a_scanned_file_is_neither_printed_nor_an_error(tmp_path, source, action):
    """With ``filterwarnings = error`` each gate called a file with an invalid escape unparsable; otherwise each run printed the warning."""
    path = tmp_path / "a.py"
    path.write_text(source, encoding="utf-8")
    with warnings.catch_warnings(record=True) as said:
        warnings.simplefilter(action)
        parse_source(path)
        parse_text(source)
        assert warnings.filters[0][0] == action, "the caller's own filters are back"
    assert said == []


#: Valid Python that a generator writes, and that is nested deeper than the parser of 3.11 goes.
NESTED_DEEPLY = {
    "a sum": "X = " + " + ".join(["1"] * 3000) + "\n",
    "a chain of calls": "X = a" + ".b()" * 1500 + "\n",
    "a chain of elif": "def w(a):\n    if a == 0:\n        return 0\n" + "".join(f"    elif a == {i}:\n        return {i}\n" for i in range(1, 3000)),
    "a row of not": "X = " + "not " * 3000 + "1\n",
}


@pytest.fixture
def usual_recursion_limit():
    """How deep the parser goes follows the recursion limit, which a plugin of the running pytest may have raised."""
    before = sys.getrecursionlimit()
    sys.setrecursionlimit(1000)
    yield
    sys.setrecursionlimit(before)


@pytest.mark.skipif(sys.version_info < (3, 11), reason="an older parser may end the process on such a text (41-T1)")
@pytest.mark.parametrize("text", list(NESTED_DEEPLY.values()), ids=list(NESTED_DEEPLY))
def test_a_file_nested_too_deeply_is_named_and_does_not_end_the_scan(tmp_path, text, usual_recursion_limit):
    _write(tmp_path, text.encode(), "deep.py")
    _write(tmp_path, b"x = 1\n", "ok.py")
    scan = scan_python(tmp_path, use_git=False)
    read, refused = {file.rel for file in scan.files}, {problem.rel: problem.message for problem in scan.unparsed}
    assert read | set(refused) == {"deep.py", "ok.py"} and "ok.py" in read  # a newer parser may go deep enough
    assert all(message.startswith("nested too deeply for the parser") for message in refused.values()), refused
    if sys.version_info[:2] == (3, 11):
        assert "deep.py" in refused, "the sample is not deep enough to show anything"


@pytest.mark.parametrize("error", [RecursionError, MemoryError])
@pytest.mark.parametrize("parse", [quiet_parse, parse_text, parse_expression])
def test_what_the_parser_gives_up_on_is_a_syntax_error(monkeypatch, parse, error):
    def give_up(*args, **kwargs):
        raise error

    monkeypatch.setattr(ast, "parse", give_up)
    with pytest.raises(SyntaxError, match=rf"^nested too deeply for the parser \({error.__name__}\)"):
        parse("1 + 1")


@pytest.mark.parametrize("read", [parse_file, parse_source, check_parses])
def test_a_file_that_the_parser_gives_up_on_is_named(tmp_path, monkeypatch, read):
    def give_up(*args, **kwargs):
        raise RecursionError

    path = _write(tmp_path, b"x = 1\n", "deep.py")
    monkeypatch.setattr(ast, "parse", give_up)
    with pytest.raises(SourceParseError, match=r"deep\.py.*nested too deeply"):
        read(path)


def test_read_ahead_reads_every_file_once_and_never_further_than_asked(tmp_path, monkeypatch):
    files = [tmp_path / f"m{n}.py" for n in range(20)]
    for file in files[1:]:
        file.write_text("x = 1\n", encoding="utf-8")  # the first one is missing: the reader goes on, the walk is the one to report it
    read, arrived = [], threading.Semaphore(0)

    def noted(path):
        read.append(path)
        arrived.release()
        return real(path)

    real = source._read_scanned
    monkeypatch.setattr(source, "_read_scanned", noted)
    with source.read_ahead(files, ahead=3) as done_with:
        for _ in range(3):
            assert arrived.acquire(timeout=10)
        assert not arrived.acquire(timeout=0.1) and sorted(read) == sorted(files[:3])
        done_with(files[0])
        assert arrived.acquire(timeout=10)
        assert not arrived.acquire(timeout=0.1) and sorted(read) == sorted(files[:4])
    assert not [thread for thread in threading.enumerate() if thread.name.startswith("py-ci-shared-read-ahead")]
    assert sorted(read) == sorted(files[:4])


def test_read_ahead_has_several_files_open_at_once(tmp_path, monkeypatch):
    """One reader waits for each seek of a slow disk; several let the disk order them, which took a quarter of the time and less."""
    together = threading.Barrier(8)
    monkeypatch.setattr(source, "_read_scanned", lambda path: together.wait(timeout=10))
    with source.read_ahead([tmp_path / f"m{n}.py" for n in range(16)]):
        while any(thread.name.startswith("py-ci-shared-read-ahead") for thread in threading.enumerate()):
            pass
    assert not together.broken


def test_read_ahead_leaves_out_a_file_whose_tree_is_in_memory(tmp_path, monkeypatch):
    files = [tmp_path / name for name in ("parsed.py", *(f"new{n}.py" for n in range(10)))]
    for file in files:
        file.write_text("x = 1\n", encoding="utf-8")
        os.utime(file, (1_000_000_000, 1_000_000_000))
    source.clear_parse_cache()
    source.parse_source(files[0])
    read: list = []
    monkeypatch.setattr(source, "_read_scanned", read.append)
    with source.read_ahead(files):
        while any(thread.name.startswith("py-ci-shared-read-ahead") for thread in threading.enumerate()):
            pass
    assert sorted(read) == sorted(files[1:])


def test_the_walks_of_a_shared_pass_read_a_file_ahead_once(tmp_path, monkeypatch):
    from py_ci_shared._core.lockstep import run_in_step

    files = [tmp_path / f"m{n}.py" for n in range(30)]
    read: list = []
    monkeypatch.setattr(source, "_read_scanned", read.append)

    def walk():
        with source.read_ahead(files) as done_with:
            for path in files:
                done_with(path)
            while any(thread.name.startswith("py-ci-shared-read-ahead") for thread in threading.enumerate()) and len(read) < len(files):
                pass

    for outcome in run_in_step({"a": walk, "b": walk, "c": walk}).values():
        outcome.result()
    assert sorted(read) == sorted(files)
