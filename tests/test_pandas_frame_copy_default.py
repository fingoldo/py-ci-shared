"""Tests for py_ci_shared.pandas_frame_copy_default."""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.pandas_frame_copy_default import PandasFrameCopyWarning, assert_pandas_frame_copy_default, find_pandas_frame_copy_default

BOM = b"\xef\xbb\xbf"
VIOLATION = b"import numpy as np\nimport pandas as pd\n\nbig = np.zeros((10, 3))\nframe = pd.DataFrame(big, columns=['a', 'b', 'c'])\n"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


def test_reports_the_seeded_violation(tmp_path):
    found = find_pandas_frame_copy_default(_corpus(tmp_path, {"m.py": VIOLATION}), use_git=False)
    assert [(f.path, f.line, f.rule) for f in found] == [("m.py", 5, "pandas-frame-copy-default")]
    assert "without copy=" in found[0].message


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    clean = (
        b"import pandas as pd\nimport pandas as pd2\nbig = 1\n"
        b"a = pd.DataFrame(big, copy=False)\n"
        b"b = pd.DataFrame([[1, 2], [3, 4]])\n"
        b"c = pd.DataFrame({'x': [1, 2], 'y': (3, 4)})\n"
        b"d = pd.DataFrame(columns=['a'])\n"
        b"e = pd.DataFrame(index=[1])\n"
        b"f = pd.DataFrame(big, **kw)\n"
        b"g = pd.DataFrame(big)  # copy-ok: small\n"
        b"h = other.DataFrame(big)\n"
    )
    assert find_pandas_frame_copy_default(_corpus(tmp_path, {"m.py": clean}), use_git=False) == []


def test_aliased_import_and_data_keyword_are_reported(tmp_path):
    src = b"from pandas import DataFrame as DF\nx = DF(data=arr)\n"
    found = find_pandas_frame_copy_default(_corpus(tmp_path, {"m.py": src}), use_git=False)
    assert [f.line for f in found] == [2]


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    plain = find_pandas_frame_copy_default(_corpus(tmp_path / "a", {"m.py": VIOLATION}), use_git=False)
    bom = find_pandas_frame_copy_default(_corpus(tmp_path / "b", {"m.py": BOM + VIOLATION}), use_git=False)
    assert [(f.line, f.rule) for f in plain] == [(f.line, f.rule) for f in bom] != []


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"ok.py": VIOLATION, "broken.py": b"x = pd.DataFrame(big, columns=[\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken.py"):
        find_pandas_frame_copy_default(root, use_git=False)
    assert len(find_pandas_frame_copy_default(root, use_git=False, allow_unparsed=True)) == 1


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_pandas_frame_copy_default(tmp_path, use_git=False)


def test_record_lists_are_not_reported_but_arrays_are(tmp_path):
    """``pd.DataFrame(rows)`` / ``list(...)`` / ``sorted(...)`` hold records; a name outside *record_names* is still data."""
    src = (
        b"import pandas as pd\n"
        b"a = pd.DataFrame(rows)\n"
        b"b = pd.DataFrame(records, columns=['x'])\n"
        b"c = pd.DataFrame(list(items), columns=['x'])\n"
        b"d = pd.DataFrame(sorted(items))\n"
        b"e = pd.DataFrame(table)\n"
    )
    found = find_pandas_frame_copy_default(_corpus(tmp_path, {"m.py": src}), use_git=False)
    assert [f.line for f in found] == [6]
    custom = find_pandas_frame_copy_default(tmp_path, use_git=False, record_names=("table",))
    assert [f.line for f in custom] == [2, 3]


def test_advisory_warns_and_strict_mode_fails(tmp_path):
    root = _corpus(tmp_path, {"m.py": VIOLATION})
    with pytest.warns(PandasFrameCopyWarning, match="copy="):
        assert_pandas_frame_copy_default(root, use_git=False)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(AssertionError, match="1 pandas-frame-copy-default finding"):
            assert_pandas_frame_copy_default(root, advisory=False, use_git=False)


def _reported(tmp_path: Path, *lines: str) -> "list[int]":
    source = "\n".join(["import numpy as np, pandas as pd", *lines]) + "\n"
    return [f.line for f in find_pandas_frame_copy_default(_corpus(tmp_path, {"m.py": source.encode("utf-8")}), use_git=False)]


@pytest.mark.parametrize(
    "lines",
    [
        ["pd.DataFrame({'a': ['p'] * 98 + ['q'] * 2})"],
        ["pd.DataFrame({'a': list(q), 'b': sorted(q), 'c': tuple(q), 'd': 5})"],
        ["pd.DataFrame({k: [1, 2] for k in 'ab'})"],
        ["pd.DataFrame(dict(a=[1, 2], b=None))"],
        ["pd.DataFrame({'a': pd.Series([1, 2], dtype=object)})"],
        ["pd.DataFrame({'a': [1, 2] if q else None})"],
        ["found = [{'a': 1}]", "found.append({'a': 2})", "found += more", "pd.DataFrame(found)"],
        ["def f(q):", "    found = []", "    for x in q:", "        found.append((x, 1))", "    return pd.DataFrame(found, columns=['a', 'b'])"],
        ["data = {'a': ['p'] * 9}", "len(data), data['a'], [k for k in data]", "pd.DataFrame(data)", "pd.DataFrame(data=data)"],
        ["DATA = {'a': [1, 2]}", "def f():", "    return pd.DataFrame(DATA)"],
        ["frame = pd.DataFrame({'a': [1]})", "column = pd.Series(np.zeros(3))", "pd.DataFrame(frame)", "pd.DataFrame(column)", "pd.DataFrame(pd.Series(x))"],
        ["a, b = [1, 2], {'x': [3]}", "pd.DataFrame(a), pd.DataFrame(b)"],
    ],
)
def test_data_that_copy_false_makes_no_cheaper_is_not_reported(tmp_path, lines):
    assert _reported(tmp_path, *lines) == []


@pytest.mark.parametrize(
    "lines",
    [
        ["pd.DataFrame({'a': np.arange(9)})"],
        ["pd.DataFrame({k: np.zeros(3) for k in 'ab'})"],
        ["pd.DataFrame({k: v for k, v in n.items()})"],
        ["pd.DataFrame({'a': range(9)})"],
        ["pd.DataFrame({'a': column, 'b': [1]})"],
        ["pd.DataFrame({**more, 'b': [1]})"],
        ["pd.DataFrame(2 * arr)"],
        ["pd.DataFrame([1, 2] + arr)"],
        ["pd.DataFrame({'a': pd.Series(arr)})"],
        ["pd.DataFrame({'a': [1, 2] if q else arr})"],
        ["pd.DataFrame(dict(more, a=[1]))"],
        ["make = lambda x: pd.DataFrame(x)"],
        ["frames = [pd.DataFrame(x) for x in lists]"],
    ],
)
def test_data_with_an_array_in_it_is_reported(tmp_path, lines):
    assert _reported(tmp_path, *lines) == [2]


@pytest.mark.parametrize(
    "lines",
    [
        ["x = [1, 2]", "x = np.asarray(x)", "pd.DataFrame(x)"],
        ["def f(x):", "    x = x or [1]", "    return pd.DataFrame(x)"],
        ["def f(x=[1]):", "    y = x", "    return pd.DataFrame(y)"],
        ["d = {}", "d['a'] = arr", "pd.DataFrame(d)"],
        ["d = {'a': [1]}", "d.update(a=arr)", "pd.DataFrame(d)"],
        ["d = {'a': [1]}", "fill(d)", "pd.DataFrame(d)"],
        ["x = [1]", "for x in arrays: pass", "pd.DataFrame(x)"],
        ["d = {'a': [1]}", "def f(): d['b'] = arr", "pd.DataFrame(d)"],
    ],
)
def test_a_name_that_may_hold_an_array_is_reported(tmp_path, lines):
    assert _reported(tmp_path, *lines) == [4]


@pytest.mark.parametrize(
    ("lines", "is_reported"),
    [
        (["pd.DataFrame(" + " + ".join(["[1]"] * 3000) + ")"], False),
        (["pd.DataFrame(" + " + ".join(["a"] * 3000) + ")"], True),
        (["a0 = [1]", *(f"a{i} = a{i - 1}" for i in range(1, 20)), "pd.DataFrame(a19)"], False),
        (["a0 = [1]", *(f"a{i} = a{i - 1}" for i in range(1, 900)), "pd.DataFrame(a899)"], True),  # behind so many names nothing is known
    ],
    ids=["long-sum-of-lists", "long-sum-of-names", "chain-of-names", "endless-chain-of-names"],
)
def test_long_generated_code_is_judged_without_a_crash(tmp_path, lines, is_reported):
    assert bool(_reported(tmp_path, *lines)) is is_reported
