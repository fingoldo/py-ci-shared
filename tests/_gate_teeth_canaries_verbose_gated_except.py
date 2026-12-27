"""Canary of verbose_gated_except (fragment)."""

from _gate_teeth_canaries import Canary, _gate

CANARY = Canary(
    "verbose_gated_except",
    lambda d: _gate("verbose_gated_except").assert_no_verbose_gated_except(d),
    token="m.py",
    tokens=("verbose-gated-except", "m.py:4"),
)
