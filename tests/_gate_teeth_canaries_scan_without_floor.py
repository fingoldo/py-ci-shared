"""Canary of scan_without_floor (loaded by tests/_gate_teeth_canaries_more.py: the glob covers this name)."""

from __future__ import annotations

from _gate_teeth_canaries import Canary, _gate

CANARY = Canary(
    "scan_without_floor",
    lambda d: _gate("scan_without_floor").assert_scan_without_floor(d, use_git=False),
    tokens=("test_seed_floor()", "test_seed_moved()"),
)
