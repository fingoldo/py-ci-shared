"""Canary of module_dict_locking (fragment)."""

from _gate_teeth_canaries import Canary, _gate

CANARY = Canary(
    "module_dict_locking",
    lambda d: _gate("module_dict_locking").assert_module_dict_locking(d),
    token="m.py",
    tokens=("dict-module-without-lock", "m.py:1"),
)
