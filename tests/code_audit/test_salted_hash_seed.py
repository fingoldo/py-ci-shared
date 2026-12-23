"""Scanner tests for salted_hash_seed: the builtin hash() feeding a random seed."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.code_audit import scan_salted_hash_seeds

from ._helpers import _write


def test_hash_passed_to_default_rng_is_flagged(tmp_path: Path):
    _write(
        tmp_path,
        "bench.py",
        """
import numpy as np

def run(name):
    rng = np.random.default_rng(hash(name) % 2**32)
    return rng.random()
""",
    )
    findings = scan_salted_hash_seeds(tmp_path)
    assert [f.check for f in findings] == ["salted_hash_seed"]
    assert findings[0].line == 4


def test_hash_assigned_to_seed_name_is_flagged_once(tmp_path: Path):
    _write(
        tmp_path,
        "b.py",
        """
seed = hash("fold-a") & 0xFFFF
""",
    )
    assert len(scan_salted_hash_seeds(tmp_path)) == 1


def test_hash_as_seed_keyword_is_flagged(tmp_path: Path):
    _write(
        tmp_path,
        "b.py",
        """
def make(model_cls, key):
    return model_cls(random_state=hash(key))
""",
    )
    assert len(scan_salted_hash_seeds(tmp_path)) == 1


def test_crc32_seed_and_unrelated_hash_are_clean(tmp_path: Path):
    _write(
        tmp_path,
        "ok.py",
        """
import zlib
import numpy as np

def run(name):
    rng = np.random.default_rng(zlib.crc32(name.encode()))
    bucket = hash(name) % 7
    return rng, bucket
""",
    )
    assert scan_salted_hash_seeds(tmp_path) == []


def test_audit_exempt_marker_suppresses_the_line(tmp_path: Path):
    _write(
        tmp_path,
        "ok.py",
        """
import numpy as np

def run(i):
    return np.random.default_rng(hash(i) % 99)  # audit-exempt: salted_hash_seed -- integer-only input, hash(int) is stable
""",
    )
    assert scan_salted_hash_seeds(tmp_path) == []


@pytest.mark.parametrize(
    ("body", "line"),
    [
        ("from random import seed as sd\nsd(hash(name))\n", 2),
        ("from numpy.random import default_rng as rng\nrng(hash(name) % 7)\n", 2),
        ("from numpy.random import PCG64\nbits = PCG64(hash(name))\n", 2),
        ("model = CatBoost(random_seed=hash(name))\n", 1),
        ("import random\ndef f(name):\n    key = hash(name) % 2**32\n    random.seed(key)\n", 4),
        ("def f(name):\n    key: int = hash(name)\n    return Model(random_state=key + 1)\n", 3),
        ("def f(name):\n    key, n = hash(name), 3\n    fold_seed = key ^ n\n", 3),
        ("import random\nmake = lambda name: random.Random(hash(name))\n", 2),
        ("import random\nclass C:\n    rng = random.Random(hash('C'))\n", 3),
    ],
)
def test_a_renamed_callee_or_one_name_between_does_not_hide_the_hash(tmp_path: Path, body: str, line: int):
    _write(tmp_path, "b.py", body)
    assert [f.line for f in scan_salted_hash_seeds(tmp_path)] == [line]


@pytest.mark.parametrize(
    "body",
    [
        "import random\ndef f(name, key):\n    if key is None:\n        key = hash(name)\n    random.seed(key)\n",
        "import random\ndef f(name):\n    key = hash(name)\n    key = 5\n    random.seed(key)\n",
        "import random\ndef f(name):\n    key = hash(name)\n    return key\ndef g(key):\n    random.seed(key)\n",
        "import random\ndef f(name):\n    bucket = hash(name) % 7\n    random.seed(5)\n    return bucket\n",
    ],
)
def test_a_name_that_may_hold_something_else_is_not_followed(tmp_path: Path, body: str):
    _write(tmp_path, "b.py", body)
    assert scan_salted_hash_seeds(tmp_path) == []


def test_a_seed_named_target_is_reported_where_the_hash_is(tmp_path: Path):
    _write(tmp_path, "b.py", "import random\ndef f(name):\n    seed = hash(name)\n    random.seed(seed)\n")
    assert [f.line for f in scan_salted_hash_seeds(tmp_path)] == [3]
