"""Scanner tests for redundant_test_fit, split verbatim out of the former tests/test_code_audit.py."""
from __future__ import annotations

import sys
from pathlib import Path
import pytest

from py_ci_shared.code_audit import (
    scan_redundant_test_fit_calls,
)

from ._helpers import _write

# ---- signature normalisation uses ast.unparse directly (no 3.8 fallback: requires-python >=3.9) ----

def test_call_signature_is_the_unparsed_call_text():
    import ast

    from py_ci_shared.code_audit.redundant_test_fit import _call_signature, _TestValues

    tree = ast.parse("def test_a(x):\n    return _helper(1, k=x + 1)")
    test = tree.body[0]
    assert _call_signature(test.body[0].value, _TestValues(test, list(ast.walk(test)), tree)) == "_helper(1, k=x + 1)"


HELPER = "import numpy as np\nimport pytest\n\n\ndef _fit(*args, **options):\n    return len(args) + compute(options)\n\n\n"


@pytest.mark.parametrize(
    "first, second, same",
    [
        # the names do not matter, what the test puts into them does
        ("    seed = 7\n    assert _fit(seed)\n", "    assert _fit(7)\n", True),
        ("    seed = 7\n    assert _fit(seed)\n", "    seed = 8\n    assert _fit(seed)\n", False),
        ("    X, y = make(7)\n    assert _fit(X, y)\n", "    data, target = make(7)\n    assert _fit(data, target)\n", True),
        ("    X, y = make(7)\n    assert _fit(X, y)\n", "    y, X = make(7)\n    assert _fit(X, y)\n", False),
        ("    X = make(7)\n    small = X[:5]\n    assert _fit(small)\n", "    X = make(8)\n    small = X[:5]\n    assert _fit(small)\n", False),
        # a value that is changed afterwards, or bound more than once
        ("    X = make(7)\n    X[0] = np.nan\n    assert _fit(X)\n", "    X = make(7)\n    X[1] = np.nan\n    assert _fit(X)\n", False),
        ("    rows = []\n    rows.append(1)\n    assert _fit(rows)\n", "    rows = []\n    rows.append(2)\n    assert _fit(rows)\n", False),
        ("    X = make(7)\n    X += 1\n    assert _fit(X)\n", "    X = make(7)\n    X += 2\n    assert _fit(X)\n", False),
        ("    for n in (1, 2):\n        X = make(n)\n        assert _fit(X)\n", "    for n in (3, 4):\n        X = make(n)\n        assert _fit(X)\n", False),
        ("    with opened(1) as f:\n        assert _fit(f)\n", "    with opened(2) as f:\n        assert _fit(f)\n", False),
        ("    def run():\n        return 1\n\n    assert _fit(run)\n", "    def run():\n        return 2\n\n    assert _fit(run)\n", False),
        # the draws of a generator
        (
            "    rng = np.random.default_rng(0)\n    X = rng.normal(size=5)\n    assert _fit(X)\n",
            "    rng = np.random.default_rng(0)\n    X = rng.normal(size=5)\n    assert _fit(X)\n",
            True,
        ),
        (
            "    rng = np.random.default_rng(0)\n    X = rng.normal(size=5)\n    assert _fit(X)\n",
            "    rng = np.random.default_rng(0)\n    noise = rng.normal(size=9)\n    X = rng.normal(size=5)\n    assert _fit(X), noise\n",
            False,
        ),
        # what nobody can share: no result, a new object, a fixture of one test
        ("    _fit(7)\n", "    _fit(7)\n", False),
        ("    assert _FakeConnection(7)\n", "    assert _FakeConnection(7)\n", False),
        ("    assert _fit(tmp_path / 'a')\n", "    assert _fit(tmp_path / 'a')\n", False),
        ("    path = tmp_path / 'a'\n    assert _fit(path)\n", "    path = tmp_path / 'a'\n    assert _fit(path)\n", False),
        ("    assert _fit(table)\n", "    assert _fit(table)\n", True),
    ],
)
def test_two_calls_are_the_same_when_their_arguments_are_made_the_same_way(tmp_path, first, second, same):
    """Local names of the same spelling stood for the same value: 3447 of 6199 findings in six consumer repositories were calls that differ."""
    _write(tmp_path, "test_mod.py", f"{HELPER}def test_a(tmp_path, table):\n{first}\n\ndef test_b(tmp_path, table):\n{second}")
    assert len(scan_redundant_test_fit_calls(tmp_path)) == same


def test_arguments_that_pytest_fills(tmp_path):
    """Two tests with the same parameters repeat each other; a fixture belongs to the class that defines it."""
    marked = "@pytest.mark.parametrize('seed, n', [(1, 5), (2, 5)])\ndef test_{0}(seed, n):\n    assert _fit({1})\n\n\n"
    _write(tmp_path, "test_marked.py", HELPER + marked.format("a", "seed, n") + marked.format("b", "seed, n"))
    _write(tmp_path, "test_other_values.py", HELPER + marked.format("a", "seed") + marked.format("b", "seed").replace("(1, 5)", "(3, 5)"))
    owned = "class Test{0}:\n    @pytest.fixture\n    def table(self):\n        return {1}\n\n    def test_it(self, table):\n        assert _fit(table)\n\n"
    again = "    def test_again(self, table):\n        assert _fit(table)\n\n\n"
    _write(tmp_path, "test_two_classes.py", HELPER + owned.format("A", 1) + "\n" + owned.format("B", 2).replace("test_it", "test_it_too"))
    _write(tmp_path, "test_one_class.py", HELPER + owned.format("A", 1) + again)
    assert sorted(f.file for f in scan_redundant_test_fit_calls(tmp_path)) == ["test_marked.py", "test_one_class.py"]


def test_values_built_from_values_do_not_grow_without_end(tmp_path):
    """Each step doubles the spelled-out text; 60 of them would not fit into memory."""
    steps = "    x0 = make(7)\n" + "".join(f"    x{n + 1} = add(x{n}, x{n})\n" for n in range(60)) + "    assert _fit(x60)\n"
    _write(tmp_path, "test_mod.py", f"{HELPER}def test_a():\n{steps}\n\ndef test_b():\n{steps}")
    assert len(scan_redundant_test_fit_calls(tmp_path)) == 1


# ---- subpackage facade sensor ------------------------------------------


# ---- redundant_test_fit_call ---------------------------------------------


@pytest.mark.skipif(sys.version_info < (3, 9), reason="scan_redundant_test_fit_calls needs ast.unparse (python>=3.9)")
def test_redundant_identical_fit_call_across_two_tests_flags(tmp_path: Path):
    """The exact confirmed-real-bug shape (mlframe MRMR biz_value suite): two sibling
    test functions each independently call the SAME deterministic helper with the SAME
    literal seed to check a different assertion on the identical fit result."""
    _write(tmp_path, "test_bad.py", """
def _build_data(seed):
    return seed

def _fit_model(X, seed):
    return X + seed

def test_a():
    X = _build_data(seed=101)
    sel = _fit_model(X, seed=101)
    assert sel

def test_b():
    X = _build_data(seed=101)
    sel = _fit_model(X, seed=101)
    assert sel
""")
    findings = scan_redundant_test_fit_calls(tmp_path)
    checks = {f.check for f in findings}
    assert "redundant_test_fit_call" in checks
    assert findings
    assert all(f.severity == "Low" for f in findings)


@pytest.mark.skipif(sys.version_info < (3, 9), reason="scan_redundant_test_fit_calls needs ast.unparse (python>=3.9)")
def test_a_loop_variable_argument_is_not_a_repeated_call(tmp_path: Path):
    """Two functions each looping over their own data unparse to the same signature - `_resolves(x)` -
    while sharing no call at all. The check is for a deterministic repeat of ONE call, and a loop variable
    takes a different value every iteration."""
    _write(tmp_path, "test_loop.py", """
def _resolves(x):
    return bool(x)

def test_a():
    assert all(_resolves(x) for x in [1, 2, 3])

def test_b():
    bad = [x for x in [4, 5] if not _resolves(x)]
    assert not bad
""")
    assert [f for f in scan_redundant_test_fit_calls(tmp_path) if f.check == "redundant_test_fit_call"] == []


@pytest.mark.skipif(sys.version_info < (3, 9), reason="scan_redundant_test_fit_calls needs ast.unparse (python>=3.9)")
def test_a_module_level_constant_argument_is_still_a_repeated_call(tmp_path: Path):
    """The exemption must key on ITERATION binding, not on "the argument is a name": a constant passed by
    name really is the same value in both callers, which is the genuine duplicate this check exists for."""
    _write(tmp_path, "test_const.py", """
SEED = 101

def _fit(seed):
    return seed

def test_a():
    assert _fit(SEED)

def test_b():
    assert _fit(SEED) == 101
""")
    assert "redundant_test_fit_call" in {f.check for f in scan_redundant_test_fit_calls(tmp_path)}


@pytest.mark.skipif(sys.version_info < (3, 9), reason="scan_redundant_test_fit_calls needs ast.unparse (python>=3.9)")
def test_a_literal_data_factory_is_not_flagged(tmp_path: Path):
    """A helper that fills in a dict literal is the opposite of the expensive fit this scanner hunts: it
    costs microseconds, and its result is a FRESH MUTABLE object each caller then edits. Acting on the
    finding here - caching it, or sharing one fixture - would hand every test the same dict and let one
    test's mutation reach another, so a flag on this shape recommends a bug."""
    _write(tmp_path, "test_factory.py", """
def _item(**over):
    base = {"name": "x", "hits": 13, "denominator": 142}
    base.update(over)
    return base

def test_a():
    assert _item()["hits"] == 13

def test_b():
    assert _item()["denominator"] == 142
""")
    assert [f for f in scan_redundant_test_fit_calls(tmp_path) if f.check == "redundant_test_fit_call"] == []


@pytest.mark.skipif(sys.version_info < (3, 9), reason="scan_redundant_test_fit_calls needs ast.unparse (python>=3.9)")
def test_a_helper_with_no_calls_is_still_flagged(tmp_path: Path):
    """The exemption must key on BUILDING a literal, not merely on containing no expensive-looking call:
    `def _build_data(seed): return seed` is what an expensive builder is reduced to in a scanner test."""
    _write(tmp_path, "test_stub.py", """
def _build_data(seed):
    return seed

def test_a():
    assert _build_data(seed=101) == 101

def test_b():
    assert _build_data(seed=101) is not None
""")
    assert "redundant_test_fit_call" in {f.check for f in scan_redundant_test_fit_calls(tmp_path)}


@pytest.mark.skipif(sys.version_info < (3, 9), reason="scan_redundant_test_fit_calls needs ast.unparse (python>=3.9)")
def test_redundant_call_different_seeds_not_flagged(tmp_path: Path):
    """Different literal args -> genuinely different computations, not a duplicate."""
    _write(tmp_path, "test_ok.py", """
def _build_data(seed):
    return seed

def test_a():
    X = _build_data(seed=101)
    assert X

def test_b():
    X = _build_data(seed=202)
    assert X
""")
    assert scan_redundant_test_fit_calls(tmp_path) == []


@pytest.mark.skipif(sys.version_info < (3, 9), reason="scan_redundant_test_fit_calls needs ast.unparse (python>=3.9)")
def test_redundant_call_same_test_not_flagged(tmp_path: Path):
    """The SAME call appearing twice within one test function (e.g. a sanity re-check)
    is not a cross-test duplication -- only 2+ DIFFERENT test functions count."""
    _write(tmp_path, "test_ok.py", """
def _build_data(seed):
    return seed

def test_a():
    X1 = _build_data(seed=101)
    X2 = _build_data(seed=101)
    assert X1 == X2
""")
    assert scan_redundant_test_fit_calls(tmp_path) == []


@pytest.mark.skipif(sys.version_info < (3, 9), reason="scan_redundant_test_fit_calls needs ast.unparse (python>=3.9)")
def test_redundant_call_already_cached_not_flagged(tmp_path: Path):
    """A helper already decorated with @cache/@lru_cache has already been fixed."""
    _write(tmp_path, "test_ok.py", """
from functools import cache

@cache
def _build_data(seed):
    return seed

def test_a():
    X = _build_data(seed=101)
    assert X

def test_b():
    X = _build_data(seed=101)
    assert X
""")
    assert scan_redundant_test_fit_calls(tmp_path) == []


def test_redundant_call_non_test_file_not_scanned(tmp_path: Path):
    """This scanner only applies to test_*.py / *_test.py files."""
    _write(tmp_path, "helpers.py", """
def _build_data(seed):
    return seed

def test_a():
    X = _build_data(seed=101)
    assert X

def test_b():
    X = _build_data(seed=101)
    assert X
""")
    assert scan_redundant_test_fit_calls(tmp_path) == []


def test_redundant_call_public_function_not_flagged(tmp_path: Path):
    """Only underscore-prefixed local helpers are tracked -- repeated identical calls to a
    public/third-party-style function (no leading underscore) are a normal, cheap pattern."""
    _write(tmp_path, "test_ok.py", """
def build_data(seed):
    return seed

def test_a():
    X = build_data(seed=101)
    assert X

def test_b():
    X = build_data(seed=101)
    assert X
""")
    assert scan_redundant_test_fit_calls(tmp_path) == []


# ---- F63: redundant test fit, on the 3.8 floor --------------------------------------


def test_redundant_test_fit_calls_ignores_different_arguments(tmp_path: Path):
    _write(tmp_path, "test_a.py", """
def _build_data(n):
    return compute(n)


def test_a():
    assert _build_data(1)


def test_b():
    assert _build_data(2)
""")
    assert scan_redundant_test_fit_calls(tmp_path) == []


def test_helper_bodies_are_judged_only_for_names_a_test_calls_and_a_file_with_one_test_is_skipped(tmp_path, monkeypatch):
    """Every function of every test file was walked for the data-factory test; only the helpers that tests call matter, and a finding needs two tests."""
    from py_ci_shared.code_audit import redundant_test_fit as module

    _write(
        tmp_path,
        "test_a.py",
        "def _build(n):\n    return [n, n + 1]\n\n\ndef _unrelated():\n    return {'k': 1}\n\n\ndef _heavy(n):\n    return sum(range(n))\n\n\n"
        "def test_one():\n    assert _heavy(1000) == 499500\n\n\ndef test_two():\n    assert _heavy(1000) == 499500\n    assert _build(2)\n",
    )
    _write(tmp_path, "test_b.py", "def _only(n):\n    return sum(range(n))\n\n\ndef test_alone():\n    assert _only(5) == 10\n    assert _only(5) == 10\n")
    judged: list[str] = []
    real = module._is_literal_data_factory
    monkeypatch.setattr(module, "_is_literal_data_factory", lambda fn: judged.append(fn.name) or real(fn))
    found = module.scan_redundant_test_fit_calls(tmp_path)
    assert [f.file for f in found] == ["test_a.py"]
    assert set(judged) == {"_heavy"}  # `_unrelated` is never called, `_build` by one test only; test_b.py has a single test
