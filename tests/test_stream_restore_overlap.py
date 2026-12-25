"""The identity check alone does not help two overlapping blocks that each close their own stream; the text of the gate is run here."""

from __future__ import annotations

import io
import sys

import pytest

from py_ci_shared.standard_stream_restore import find_unconditional_stream_restores

PER_BLOCK = """import os
import sys
from contextlib import contextmanager


@contextmanager
def silenced():
    old = sys.stdout
    devnull = open(os.devnull, "w")
    sys.stdout = devnull
    try:
        yield
    finally:
        if sys.stdout is devnull:
            sys.stdout = old
        devnull.close()
"""

SHARED = """import os
import sys
import threading
from contextlib import contextmanager

_lock = threading.Lock()
_depth = 0
_devnull = _old = None


@contextmanager
def silenced():
    global _depth, _devnull, _old
    with _lock:
        if _depth == 0:
            _devnull = open(os.devnull, "w")
            _old = sys.stdout
            sys.stdout = _devnull
        _depth += 1
    try:
        yield
    finally:
        with _lock:
            _depth -= 1
            if _depth == 0:
                if sys.stdout is _devnull:
                    sys.stdout = _old
                _devnull.close()
"""


def _overlap(source: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    """Run A enters, B enters, A leaves, B leaves; True if the stream is the original one and open afterwards."""
    original = sys.stdout
    stream = io.StringIO()
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", stream)
        namespace: dict = {}
        exec(compile(source, "silencer", "exec"), namespace)
        first, second = namespace["silenced"](), namespace["silenced"]()
        first.__enter__()
        second.__enter__()
        first.__exit__(None, None, None)
        second.__exit__(None, None, None)
        survived = sys.stdout is stream and not sys.stdout.closed
    assert sys.stdout is original
    return survived


def test_the_shape_that_is_reported_fails_the_overlap_and_the_shared_one_passes(tmp_path, monkeypatch):
    for name, source, survives in (("per_block", PER_BLOCK, False), ("shared", SHARED, True)):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "mod.py").write_text(source, encoding="utf-8")
        assert _overlap(source, monkeypatch) is survives, name
        assert bool(find_unconditional_stream_restores([folder])) is not survives, name
