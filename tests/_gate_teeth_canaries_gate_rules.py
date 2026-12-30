"""Canary of gate_rules (loaded by tests/_gate_teeth_canaries_more.py: the glob covers this name)."""

from __future__ import annotations

from _gate_teeth_canaries import Canary, _gate

CANARY = Canary(
    "gate_rules",
    lambda d: _gate("gate_rules").assert_gate_rules(d),
    token="test_seed_gate.py",
    tokens=("own-walk", "own-parse", "whole-repository", "reads-in-a-loop", "no-example", "needless-marker"),
)
