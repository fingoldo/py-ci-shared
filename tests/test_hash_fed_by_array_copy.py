"""The array-copy-for-hash check must catch the hashing shapes and leave the unfixable ones alone."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.hash_fed_by_array_copy import (
    assert_no_hash_fed_by_array_copy,
    find_hashes_fed_by_array_copy,
)

NEWLINE = chr(10)


def _module(tmp_path: Path, line: str, name: str = "m.py") -> Path:
    """Write a one-expression function and return the directory holding it."""
    body = ["def f():", "    " + line, "    return 0"]
    (tmp_path / name).write_bytes((NEWLINE.join(body) + NEWLINE).encode("utf-8"))
    return tmp_path


FLAGGED = [
    ("incremental_update", "h.update(X_train.tobytes())"),
    ("indexed_receiver", "h.update(arrT[j].tobytes())"),
    ("sliced_receiver", "h.update(arr[:head_n].tobytes())"),
    ("blake2b_constructor", "d = hashlib.blake2b(arr.tobytes(), digest_size=16)"),
    ("sha256_constructor", "d = hashlib.sha256(arr.tobytes())"),
    ("already_contiguous", "h.update(np.ascontiguousarray(x).tobytes())"),
    ("raw_buffer", "h.update(np.ascontiguousarray(a).data)"),
    ("raw_memoryview", "h.update(memoryview(np.ascontiguousarray(a)))"),
]


@pytest.mark.parametrize("label,line", FLAGGED, ids=[label for label, _ in FLAGGED])
def test_a_hash_fed_by_a_copy_is_reported(tmp_path: Path, label: str, line: str):
    """Every one of these shipped somewhere; `already_contiguous` pays the copy for no reason at all."""
    root = _module(tmp_path, line)
    found = find_hashes_fed_by_array_copy([root])
    assert len(found) == 1, f"{label}: expected one finding, got {[str(x) for x in found]}"
    assert found[0].lineno == 2


NOT_FLAGGED = [
    ("buffer_read_uint8_view", "h.update(np.ascontiguousarray(a).view(np.uint8).data)"),
    ("plain_bytes", "h.update(b'literal')"),
    ("encoded_string", "h.update(str(arr.dtype).encode())"),
    ("builtin_hash", "key = hash(arr.tobytes())"),
    ("dict_key", "key = inv.astype(np.int64).tobytes()"),
    ("tuple_member", "sig = (arr.shape, arr.dtype.str, hash(arr.tobytes()))"),
    ("concatenated", "payload = head.tobytes() + b'|' + tail.tobytes()"),
    ("tobytes_with_order", "h.update(arr.tobytes('F'))"),
]


@pytest.mark.parametrize("label,line", NOT_FLAGGED, ids=[label for label, _ in NOT_FLAGGED])
def test_a_site_the_rewrite_does_not_reach_is_not_reported(tmp_path: Path, label: str, line: str):
    """Reporting a site whose fix does not apply sends the reader to a change they cannot make.

    `builtin_hash`, `dict_key` and `tuple_member` all need a hashable object, and a memoryview is not one.
    `concatenated` cannot be joined with `+`; its fix is to feed the hash incrementally, which is a
    restructuring rather than a substitution. `tobytes_with_order` is not the C-order serialisation the
    buffer read reproduces.
    """
    root = _module(tmp_path, line)
    assert find_hashes_fed_by_array_copy([root]) == [], f"{label} should not be reported"


def test_the_assertion_names_every_site_and_carries_the_rewrite(tmp_path: Path):
    """A reader should not have to look up the replacement."""
    root = _module(tmp_path, "h.update(arr.tobytes())")
    with pytest.raises(AssertionError) as exc:
        assert_no_hash_fed_by_array_copy([root])
    message = str(exc.value)
    assert "m.py:2" in message
    assert "np.ascontiguousarray(a).view(np.uint8).data" in message


def test_an_allowed_site_is_not_reported(tmp_path: Path):
    """The escape hatch exists, though a site needing it is usually one this check should not have reported."""
    root = _module(tmp_path, "h.update(arr.tobytes())")
    assert_no_hash_fed_by_array_copy([root], allow=[f"{(root / 'm.py').as_posix()}:2"])


def test_excluded_paths_are_skipped(tmp_path: Path):
    """Benchmark trees compare implementations and are meant to keep the shape they were written with."""
    bench = tmp_path / "_benchmarks"
    bench.mkdir()
    _module(bench, "h.update(arr.tobytes())", name="b.py")
    assert find_hashes_fed_by_array_copy([tmp_path]) != []
    assert find_hashes_fed_by_array_copy([tmp_path], exclude=("_benchmarks",)) == []


def test_a_file_that_does_not_parse_is_skipped_rather_than_raising(tmp_path: Path):
    """A scanner that dies on one unparseable file takes the whole gate down with it."""
    (tmp_path / "broken.py").write_bytes(b"def f(:" + NEWLINE.encode("utf-8"))
    _module(tmp_path, "h.update(arr.tobytes())", name="good.py")
    found = find_hashes_fed_by_array_copy([tmp_path])
    assert [f.path.name for f in found] == ["good.py"]


def test_the_recommended_rewrite_works_on_every_dtype_including_datetime64():
    """The advice this module prints has to be advice that runs.

    It used to recommend `np.ascontiguousarray(a).data`, which raises `cannot include dtype 'M' in a
    buffer` on datetime64 and timedelta64 -- dtypes that are ordinary in exactly the time-series data
    these hashes are computed over. A reader following the message got a ValueError at the call site,
    not in review, and the natural conclusion is that the check was wrong rather than its wording.

    Asserted as behaviour, not as text: both halves run, so the message cannot drift back to a form
    that does not work while this file still passes.
    """
    import hashlib

    np = pytest.importorskip("numpy")

    for arr in (
        np.array([1, 2, 3], dtype="datetime64[ns]"),
        np.array([1, 2, 3], dtype="timedelta64[ns]"),
        np.arange(12, dtype=np.float64).reshape(3, 4),
        np.asfortranarray(np.arange(12, dtype=np.float64).reshape(3, 4)),
        np.array(3.5),
        np.array([], dtype=np.float64),
        np.zeros(3, dtype=[("a", "i4"), ("b", "f8")]),
        np.array(["ab", "cde"], dtype="U8"),
    ):
        contiguous = np.ascontiguousarray(arr)
        recommended = hashlib.blake2b(contiguous.view(np.uint8).data, digest_size=16).hexdigest()
        copied = contiguous.tobytes()  # the copy the rewrite avoids; equal bytes prove both spellings hash alike
        assert contiguous.view(np.uint8).data.tobytes() == copied, f"the rewrite changes the bytes for {arr.dtype}"
        assert recommended

    for arr in (np.array([1, 2, 3], dtype="datetime64[ns]"), np.array([1, 2, 3], dtype="timedelta64[ns]")):
        with pytest.raises(ValueError, match="buffer"):
            memoryview(np.ascontiguousarray(arr).data)


MORE_FLAGGED = [
    ("bare_imported_constructor", "from hashlib import sha256", "d = sha256(a.tobytes())"),
    ("aliased_constructor", "from hashlib import blake2b as b2", "d = b2(a.tobytes())"),
    ("aliased_module", "import hashlib as hl", "d = hl.md5(a.tobytes())"),
    ("hashlib_new_second_arg", "import hashlib", "d = hashlib.new('sha256', a.tobytes())"),
    ("data_keyword", "import hashlib", "d = hashlib.blake2b(data=a.tobytes(), digest_size=8)"),
    ("new_data_keyword", "import hashlib", "d = hashlib.new('md5', data=a.tobytes())"),
    ("explicit_c_order", "import hashlib", "h.update(a.tobytes(order='C'))"),
]


@pytest.mark.parametrize("label,imports,line", MORE_FLAGGED, ids=[label for label, _, _ in MORE_FLAGGED])
def test_every_way_of_reaching_a_hash_constructor_is_reported(tmp_path: Path, label: str, imports: str, line: str):
    (tmp_path / "m.py").write_text(f"{imports}\n\n\ndef f(a, h):\n    {line}\n", encoding="utf-8")
    assert [x.lineno for x in find_hashes_fed_by_array_copy([tmp_path])] == [5], label


@pytest.mark.parametrize(
    "line",
    ["h.update(a.tobytes(order='F'))", "h.update(a.tobytes(order='A'))", "d = hashlib.new(a.tobytes())", "d = new(a.tobytes())"],
)
def test_other_orders_and_non_data_positions_are_not_reported(tmp_path: Path, line: str):
    (tmp_path / "m.py").write_text(f"import hashlib\n\n\ndef f(a, h):\n    {line}\n", encoding="utf-8")
    assert find_hashes_fed_by_array_copy([tmp_path]) == []


def test_bom_unparsable_and_empty_corpora(tmp_path: Path):
    (tmp_path / "bom.py").write_bytes(b"\xef\xbb\xbfh.update(a.tobytes())\n")
    assert [x.lineno for x in find_hashes_fed_by_array_copy([tmp_path])] == [1]
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(AssertionError, match="parsed"):
        assert_no_hash_fed_by_array_copy([empty])
    (tmp_path / "bom.py").unlink()
    (tmp_path / "broken.py").write_text("def f(:\n", encoding="utf-8")
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(AssertionError, match=r"broken.py"):
        assert_no_hash_fed_by_array_copy([tmp_path])


def test_other_checksums_and_a_copy_held_in_a_variable_are_flagged(tmp_path):
    lines = [
        "def f(a, b):",
        "    x = zlib.crc32(a.tobytes())",
        "    y = xxhash.xxh64(a.tobytes())",
        "    raw = b.tobytes()",
        "    z = hashlib.sha256(raw)",
        "    return x, y, z",
    ]
    (tmp_path / "m.py").write_bytes((NEWLINE.join(lines) + NEWLINE).encode("utf-8"))
    assert [f.lineno for f in find_hashes_fed_by_array_copy([tmp_path])] == [2, 3, 5]


def test_a_variable_assigned_twice_is_not_assumed_to_be_the_copy(tmp_path):
    lines = ["def f(a, b):", "    raw = b.tobytes()", "    raw = b", "    return hashlib.sha256(raw)"]
    (tmp_path / "m.py").write_bytes((NEWLINE.join(lines) + NEWLINE).encode("utf-8"))
    assert find_hashes_fed_by_array_copy([tmp_path]) == []
