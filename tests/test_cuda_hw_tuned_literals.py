"""Tests for py_ci_shared.cuda_hw_tuned_literals."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.cuda_hw_tuned_literals import RULE_ASSUMED, RULE_NON_OPTIN, RULE_RATIO, RULE_SHARED, assert_cuda_hw_tuned_literals, find_cuda_hw_tuned_literals

BOM = b"\xef\xbb\xbf"


def _find(root, **kw):
    return find_cuda_hw_tuned_literals(root, use_git=False, **kw)


def _corpus(tmp_path: Path, files: dict) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


def _found(tmp_path: Path, body: str, head: str = "import cupy as cp\n") -> "list[tuple[int, str]]":
    src = head + "\n\ndef run(kernel, x, out, n, dev, props):\n" + "".join("    " + line + "\n" for line in body.splitlines())
    return [(f.line, f.rule) for f in _find(_corpus(tmp_path, {"m.py": src.encode()}))]


def test_a_shared_memory_byte_constant_is_reported(tmp_path):
    head = "import cupy as cp\n_HIST_SMEM_BYTES = 40 * 1024\n_SHARED_LIMIT = 0xC000\n_SHARED_CELLS = 64\n_SHARED_LEGS_MAX_BYTES = 192 * 1024 * 1024"
    found = [(f.line, f.rule, f.message.split(" ")[0]) for f in _find(_corpus(tmp_path, {"m.py": head.encode()}))]
    assert found == [(2, RULE_SHARED, "_HIST_SMEM_BYTES"), (3, RULE_SHARED, "_SHARED_LIMIT")]


def test_the_48k_static_limit_is_reported_anywhere(tmp_path):
    assert _found(tmp_path, "budget = 49152 - 2048\nif need > 48 * 1024:\n    pass") == [(5, RULE_SHARED), (6, RULE_SHARED)]


def test_the_48kb_product_inside_a_larger_size_is_not_the_limit(tmp_path):
    """``48 * 1024 * 1024`` is a 48 MB host batch: its ``48 * 1024`` factor is not the shared-memory limit, while a share of the limit still is."""
    assert _found(tmp_path / "a", "batch_bytes = 48 * 1024 * 1024") == []
    assert _found(tmp_path / "b", "cells = 48 * 1024 // 4") == [(5, RULE_SHARED)]


def test_a_non_optin_read_is_reported_and_the_optin_read_is_not(tmp_path):
    body = "a = dev.attributes['MaxSharedMemoryPerBlock']\nb = props.sharedMemPerBlock\nc = dev.attributes['MaxSharedMemoryPerBlockOptin']"
    assert _found(tmp_path, body) == [(5, RULE_NON_OPTIN), (6, RULE_NON_OPTIN)]


def test_an_assumed_device_value_is_reported(tmp_path):
    body = "\n".join(
        [
            "a = dev.attributes.get('MultiProcessorCount', 16)",
            "b = getattr(props, 'l2CacheSize', 1 << 20)",
            "c = dev.attributes.get('L2CacheSize') or 4194304",
            "sms = 8",
            "l2 = 1 << 20",
            "_SM_COUNT.append(16)",
            "d = dev.attributes.get('MultiProcessorCount', 0)",
            "e = dev.attributes.get('MultiProcessorCount', 1)",
            "fe_hermite_l2_penalty = 5",
        ]
    )
    assert _found(tmp_path, body) == [(5, RULE_ASSUMED), (6, RULE_ASSUMED), (7, RULE_ASSUMED), (8, RULE_ASSUMED), (9, RULE_ASSUMED), (10, RULE_ASSUMED)]


def test_a_literal_scaling_an_sm_count_or_l2_is_reported_once(tmp_path):
    body = "\n".join(
        [
            "g = sms * 8 * 2",
            "share = 0.2 * l2_bytes",
            "r = cp.cuda.Device().attributes['MultiProcessorCount'] * 4",
            "q = n_rows * 4",
            "s = sms * 1",
            "t = l2_penalty * 0.5",
        ]
    )
    assert _found(tmp_path, body) == [(5, RULE_RATIO), (6, RULE_RATIO), (7, RULE_RATIO)]


def test_a_ratio_constant_is_reported_only_when_it_scales_a_device_value(tmp_path):
    head = "import cupy as cp\n_BLOCKS_PER_SM = 8\n_WAVES = 4\n_L2_SHARE = 0.25"
    found = [(f.line, f.rule) for f in _find(_corpus(tmp_path, {"m.py": (head + "\n\ndef g(sms, l2, n):\n    return sms * _BLOCKS_PER_SM, n * _WAVES, l2 * _L2_SHARE\n").encode()}))]
    assert (2, RULE_RATIO) in found and (4, RULE_RATIO) in found and (3, RULE_RATIO) not in found


def test_a_ratio_constant_inside_the_ceiling_idiom_is_reported(tmp_path):
    head = "import cupy as cp\n_FILL_BLOCKS_PER_SM = 2"
    body = "\n\ndef g(sms, blocks):\n    return -(-_FILL_BLOCKS_PER_SM * max(1, int(sms)) // max(1, blocks))\n"
    found = [(f.line, f.rule) for f in _find(_corpus(tmp_path, {"m.py": (head + body).encode()}))]
    assert (2, RULE_RATIO) in found


def test_a_module_without_cuda_is_not_scanned(tmp_path):
    assert _found(tmp_path, "sms = 8\nshare = 0.2 * l2_bytes", head="import numpy as np\n") == []


def test_a_marker_needs_a_reason(tmp_path):
    assert _found(tmp_path / "a", "sms = 8  # hw-ok: unreadable device, logged above") == []
    assert _found(tmp_path / "b", "sms = 8  # hw-ok:") == [(5, RULE_ASSUMED)]
    assert _found(tmp_path / "c", "if need > 48 * 1024:  # hw-ok: static shared memory, 48 KB is the hardware cap\n    pass") == []
    head = "import cupy as cp\n_BLOCKS_PER_SM = 8  # hw-ok: KTC pre-sweep fallback of k\n"
    assert _found(tmp_path / "d", "g = sms * _BLOCKS_PER_SM  # hw-ok: KTC pre-sweep fallback of k", head=head) == []


def test_bom_unparsable_and_empty(tmp_path):
    body = b"import cupy\nsms = 8\n"
    assert [f.line for f in _find(_corpus(tmp_path / "a", {"m.py": BOM + body}))] == [2]
    root = _corpus(tmp_path / "b", {"broken.py": b"def broken(:\n", "ok.py": b"x = 1\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        _find(root)
    assert _find(root, allow_unparsed=True) == []
    (tmp_path / "e").mkdir()
    with pytest.raises(EmptyScanError):
        _find(tmp_path / "e", min_files=1)


def test_assert_names_the_fix(tmp_path):
    root = _corpus(tmp_path / "src", {"m.py": b"import cupy\nsms = 8\n"})
    with pytest.raises(AssertionError, match=r"MaxSharedMemoryPerBlockOptin.*hw-ok"):
        assert_cuda_hw_tuned_literals(root, use_git=False)
    assert_cuda_hw_tuned_literals(_corpus(tmp_path / "ok", {"m.py": b"import cupy\nsms = int(cupy.cuda.Device().attributes['MultiProcessorCount'])\n"}), use_git=False)
