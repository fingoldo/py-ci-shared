"""Canary of module_level_logging_disable (fragment)."""

from _gate_teeth_canaries import Canary, _gate

CANARY = Canary(
    "module_level_logging_disable",
    lambda d: _gate("module_level_logging_disable").assert_no_module_level_logging_disable(d),
    token="test_m.py",
    tokens=("module-level-logging-disable", "test_m.py:3"),
)
