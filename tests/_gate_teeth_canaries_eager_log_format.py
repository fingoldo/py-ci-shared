"""Canary of eager_log_format (fragment)."""

from _gate_teeth_canaries import Canary, _gate

CANARY = Canary(
    "eager_log_format",
    lambda d: _gate("eager_log_format").assert_no_eager_log_format(d),
    token="m.py",
    tokens=("eager-log-format", "m.py:2"),
)
