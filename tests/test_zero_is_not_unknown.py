"""Tests for py_ci_shared.zero_is_not_unknown."""

from __future__ import annotations

import pytest

from py_ci_shared.zero_is_not_unknown import assert_zero_is_not_unknown, find_zeros_for_unknown


@pytest.mark.parametrize(
    "line",
    [
        'x = str(row.get("price", 0))',
        'x = escape(str(row.get("price", 0.0)))',
        'x = f"{row.get("price") or 0} EUR"'.replace('"price"', "'price'"),
        "x = f\"{round(float(row.get('price', 0)), 2)}\"",
        'x = "{}".format(row.get("price", 0))',
        "price = row.get('price', 0); x = str(price)",
        "key = 'price'; unknown = 0; x = str(row.get(key, unknown))",
        "price = 0.0  # 0.0 means UNPRICED rather than free",
        "price = 0  # 0 reads as not measured",
    ],
)
def test_found(tmp_path, line):
    (tmp_path / "a.py").write_text(line + "\n", encoding="utf-8")
    assert len(find_zeros_for_unknown(tmp_path, use_git=False)) == 1
    with pytest.raises(pytest.fail.Exception, match="keep a missing number as None"):
        assert_zero_is_not_unknown(tmp_path, use_git=False)
    (tmp_path / "a.py").write_text("# zero is meant: every row has one\n" + line + "\n", encoding="utf-8")
    assert_zero_is_not_unknown(tmp_path, use_git=False)


@pytest.mark.parametrize(
    "line",
    [
        'total = row.get("price", 0) + 1',
        'if row.get("price", 0) > 3: pass',
        'x = str(row.get("price"))',
        'x = str(row.get("price", 1))',
        'x = str(row.get("n_rows", 0))',
        'x = str(row.get("row_count", 0))',
        "x = f'{seen.get(name, 0)} times'",
        "price = row.get('price', 0)\nif price: x = str(price)",
        "n_rows = row.get('rows', 0); x = str(n_rows)",
        "x = 10  # 10.0 means unknown",
        "x = 0  # 0 is the first row; unknown rows come later",
    ],
)
def test_left_alone(tmp_path, line):
    (tmp_path / "a.py").write_text(line + "\n", encoding="utf-8")
    assert find_zeros_for_unknown(tmp_path, use_git=False) == []
