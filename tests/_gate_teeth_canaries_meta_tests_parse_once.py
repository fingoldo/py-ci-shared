"""Canary of meta_tests_parse_once (fragment)."""

from _gate_teeth_canaries import Canary, _gate

CANARY = Canary(
    "meta_tests_parse_once",
    lambda d: _gate("meta_tests_parse_once").assert_meta_tests_parse_once(d),
    token="test_seed.py",
    tokens=("meta-test-parses-by-itself", "test_seed.py:5"),
)
