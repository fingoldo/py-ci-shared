"""41-T1: the gates must not die with RecursionError on one very long operator chain.

A generated module can hold an expression with 30000 operands (``1 + 1 + ... + 1``). Each gate below is run through its own
canary entry over its clean corpus plus two copies of that module; the chain holds no defect, so the correct result is a pass.
A recursive walker raised RecursionError on this input before the walkers were made iterative.
"""

from __future__ import annotations

import functools
import subprocess
import sys
from pathlib import Path

import pytest
from _gate_teeth_canaries_more import CANARIES
from test_gate_teeth import _materialize, _outcome

GATES_41_T1 = (
    "alembic_concurrently",
    "connection_liveness_kwargs",
    "connect_error_echo",
    "constant_fallback_cache_key",
    "env_write_restore",
    "hardcoded_seed_in_library",
    "hardcoded_token_ceilings",
    "identity_comparisons",
    "lf_file_writes",
    "machine_specific_paths",
    "numba_seed_range",
    "order_losing_filters",
    "printed_advice",
    "psycopg2_param_arity",
    "predictable_tmp_path",
    "reiterated_iterable_params",
    "rollback_then_continue",
    "runtime_registry_mutation",
    "secret_assertion_operands",
    "sql_verifier_coverage",
    "statement_columns_exist_in_ddl",
    "statement_real_engine_coverage",
    "unread_function_params",
)

CHAIN_OPERANDS = 30000
#: Longest first. The interpreter's own parser has a depth limit that differs by version (3.12 and 3.13 cannot build the tree for
#: even 3000 operands; 3.14 and 3.15 overflow their C stack at 30000, "Stack overflow ... during compilation", but parse 20000), so the
#: chain is the longest one this interpreter can parse. Every rung is still many times the default recursion limit (1000), which is
#: what a recursive walker dies on.
CHAIN_LADDER = (CHAIN_OPERANDS, 20000, 10000, 5000)
#: A gate parses the file from a deeper stack than this probe does, so the chain it gets is the probed length less this margin.
_PROBE_MARGIN = 1.1


def _chain(operands: int) -> str:
    return "x = " + " + ".join(["1"] * operands) + "\n"


_PROBE = "import ast, sys; ast.parse('x = ' + ' + '.join(['1'] * int(sys.argv[1])) + chr(10))"


def _parses_in_a_child(operands: int) -> bool:
    """``True`` when a fresh interpreter parses a chain of *operands* operands; a ``RecursionError`` and a fatal C-stack overflow both count as ``False``.

    The parse runs in a child because 3.9's parser can overflow the C stack outright (``Windows fatal exception: stack overflow``) instead of raising
    ``RecursionError``, and that would kill the pytest process, not just fail a probe.
    """
    return subprocess.run([sys.executable, "-c", _PROBE, str(operands)], capture_output=True, check=False).returncode == 0


@functools.cache
def _longest_parsable_chain() -> int:
    """The longest rung of :data:`CHAIN_LADDER` this interpreter's parser accepts (with the margin), ``0`` when it accepts none."""
    for operands in CHAIN_LADDER:
        if _parses_in_a_child(int(operands * _PROBE_MARGIN)):
            return operands
    return 0


def test_the_interpreter_parses_a_long_chain_wherever_its_parser_can() -> None:
    """The ladder must not quietly fall to nothing on an interpreter that can parse long chains (3.14 and later reach 20000)."""
    operands = _longest_parsable_chain()
    if sys.version_info >= (3, 14):
        assert operands >= 20000, f"this interpreter parsed no chain above {operands} operands"
    assert operands == 0 or operands >= CHAIN_LADDER[-1]


@pytest.mark.parametrize("gate", GATES_41_T1)
def test_a_30000_operand_chain_is_a_pass_not_a_recursion_error(gate: str, tmp_path: Path) -> None:
    operands = _longest_parsable_chain()
    if operands == 0:
        pytest.skip("this interpreter's parser hits its recursion limit on every chain of 5000 operands or more (41-T1)")
    chain = _chain(operands)
    d = _materialize(gate, "clean", tmp_path)
    (d / "deep_chain.py").write_text(chain, encoding="utf-8")
    (d / "test_deep_chain.py").write_text(chain, encoding="utf-8")
    failure = _outcome(lambda: CANARIES[gate].run(d))
    assert failure is None, f"{gate} on a {operands}-operand chain: {failure}"
