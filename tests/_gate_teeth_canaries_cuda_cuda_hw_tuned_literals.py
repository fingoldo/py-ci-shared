"""Canary for cuda_hw_tuned_literals (fragment loaded by _gate_teeth_canaries_more)."""

from _gate_teeth_canaries import Canary, _gate

CANARY = Canary(
    "cuda_hw_tuned_literals",
    lambda d: _gate("cuda_hw_tuned_literals").assert_cuda_hw_tuned_literals(d, use_git=False),
    tokens=("_HIST_SMEM_BYTES = 40960 sizes shared memory", "MultiProcessorCount gets another card", "_BLOCKS_PER_SM = 8", "MaxSharedMemoryPerBlock is 48 KB"),
)
