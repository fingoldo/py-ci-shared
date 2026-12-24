"""Tests for py_ci_shared.blind_decorator. Each one fails until it is written: an unfinished gate must not pass CI."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.blind_decorator import assert_blind_decorator, find_blind_decorator

BOM = b"\xef\xbb\xbf"


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


BAD = b"""from functools import wraps


def retry(times):
    def decorate(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            print(func.__name__)
            return func(*args, **kwargs)

        return wrapper

    return decorate
"""

GOOD = b"""import inspect
from functools import wraps


def asks(func):
    if inspect.isgeneratorfunction(func):
        raise TypeError

    @wraps(func)
    def wrapper(*args):
        print(getattr(func, "__name__", func))
        return func(*args)

    return wrapper


def _private(func):
    @wraps(func)
    def wrapper():
        return func()

    return wrapper


def marked(func):  # sync-only: wraps the one kernel launcher
    @wraps(func)
    def wrapper():
        return func()

    return wrapper


def only_async(func):
    @wraps(func)
    async def wrapper():
        return await func()

    return wrapper
"""


def test_reports_the_seeded_violation(tmp_path):
    found = find_blind_decorator(_corpus(tmp_path, {"m.py": BAD}), use_git=False)
    assert [f.line for f in found] == [7, 8]
    with pytest.raises(AssertionError, match="sync-only"):
        assert_blind_decorator(tmp_path, use_git=False)


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    assert find_blind_decorator(_corpus(tmp_path, {"m.py": GOOD}), use_git=False) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    found = find_blind_decorator(_corpus(tmp_path, {"m.py": BOM + BAD}), use_git=False)
    assert [f.line for f in found] == [7, 8]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    _corpus(tmp_path, {"m.py": b"x = 1\n", "broken.py": b"def broken(:\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        find_blind_decorator(tmp_path, use_git=False)
    assert find_blind_decorator(tmp_path, use_git=False, allow_unparsed=True) == []


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_blind_decorator(tmp_path, use_git=False)
