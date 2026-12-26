"""``module_dict_locking``: unlocked mutations are flagged in all three shapes; locked and constant dicts are not."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.module_dict_locking import (
    RULE_CROSS_MODULE,
    RULE_NO_LOCK,
    RULE_UNLOCKED,
    assert_module_dict_locking,
    find_module_dict_locking,
)


def _write(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _found(root: Path, **kwargs) -> list:
    return [(f.path, f.line, f.rule) for f in find_module_dict_locking(root, **kwargs)]


_BODY = "_CACHE = {}\n\ndef put(k, v):\n    _CACHE[k] = v\n"


def test_lockless_module_is_flagged_and_a_constant_table_is_not(tmp_path: Path) -> None:
    _write(tmp_path, "m.py", _BODY)
    _write(tmp_path, "t.py", "_TABLE = {'a': 1}\n\ndef get(k):\n    return _TABLE[k]\n")
    assert _found(tmp_path) == [("m.py", 1, RULE_NO_LOCK)]


def test_mutation_outside_with_in_a_lock_aware_module(tmp_path: Path) -> None:
    text = (
        "import threading\n_L = threading.Lock()\n_REG = {}\n\ndef reader(k):\n    return _REG.get(k)\n\ndef guarded(k, v):\n    with _L:\n        _REG[k] = v\n\n"
        "def unguarded(k):\n    _REG.pop(k, None)\n\ndef aliased(k, v):\n    c = _REG\n    c[k] = v\n"
    )
    _write(tmp_path, "m.py", text)
    assert _found(tmp_path) == [("m.py", 12, RULE_UNLOCKED), ("m.py", 15, RULE_UNLOCKED)]


def test_another_modules_dict_directly_and_through_a_reexport(tmp_path: Path) -> None:
    _write(tmp_path, "pkg/_owner.py", "_SHARED = {}\n")
    _write(tmp_path, "pkg/api.py", "from ._owner import _SHARED as PUBLIC\n")
    _write(tmp_path, "pkg/user.py", "from ._owner import _SHARED\n\ndef put(k, v):\n    _SHARED[k] = v\n\ndef safe(k, v, lock):\n    with lock:\n        _SHARED[k] = v\n")
    _write(tmp_path, "pkg/late.py", "def drop(k):\n    from .api import PUBLIC\n\n    PUBLIC.pop(k)\n")
    assert _found(tmp_path, rules=(RULE_CROSS_MODULE,)) == [("pkg/late.py", 1, RULE_CROSS_MODULE), ("pkg/user.py", 3, RULE_CROSS_MODULE)]


def test_assert_exclusions_and_unknown_rules(tmp_path: Path) -> None:
    _write(tmp_path, "legacy/m.py", _BODY)
    assert_module_dict_locking(tmp_path, exclude_parts=("legacy",), min_files=1)
    with pytest.raises(AssertionError, match=r"legacy/m\.py:1"):
        assert_module_dict_locking(tmp_path)
    with pytest.raises(ValueError, match="unknown rule"):
        find_module_dict_locking(tmp_path, rules=("nope",))
