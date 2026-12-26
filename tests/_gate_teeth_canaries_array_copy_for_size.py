"""Canary of array_copy_for_size (fragment)."""

from _gate_teeth_canaries import Canary, _gate

CANARY = Canary(
    "array_copy_for_size",
    lambda d: _gate("array_copy_for_size").assert_no_array_copy_for_size(d),
    token="m.py",
    tokens=("array-copy-for-size", "m.py:2"),
)
