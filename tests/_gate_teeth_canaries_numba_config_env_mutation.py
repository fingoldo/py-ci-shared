"""Canary of numba_config_env_mutation (fragment)."""

from _gate_teeth_canaries import Canary, _gate

CANARY = Canary(
    "numba_config_env_mutation",
    lambda d: _gate("numba_config_env_mutation").assert_no_numba_config_env_mutation(d),
    token="test_m.py",
    tokens=("numba-config-env-mutation", "test_m.py:3"),
)
