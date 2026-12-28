"""Dogfood: every gate this repo enables in its own [tool.py_ci_shared] passes on this repo, under pytest too."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import pytest

from py_ci_shared._core.config import load_config, resolve_kwargs
from py_ci_shared._core.lockstep import SharedPass
from py_ci_shared._core.runner import resolve_gate

REPO = Path(__file__).resolve().parents[1]
CONFIG = load_config(REPO)
assert CONFIG is not None, "pyproject.toml lost its [tool.py_ci_shared] table"


def test_the_dogfood_set_covers_the_gates_this_repo_can_break():
    enabled = {run.module for run in CONFIG.gates}
    expected = {
        "repo_hygiene",
        "version_consistency",
        "entry_points_resolvable",
        "ci_workflow_timeout_gate",
        "ci_workflow_paths",
        "private_imports",
        "naive_utcnow",
        "identity_comparisons",
        "phantom_markdown_links",
        "unresolved_imports",
        "value_bearing_asserts",
        "loc_budget",
        "function_length",
        "complexity_ratchet",
        "fail_open_handlers",
        "fail_message_quality",
        "audit_round_format",
        "pytest_markers",
        "vacuous_loop_assertions",
        "unsafe_deserialization",
        "connect_error_echo",
        "connection_liveness_kwargs",
        "committed_line_endings",
        "ci_default_branch_never_cancelled",
        "workflow_runner_labels",
        "predictable_tmp_path",
        "reiterated_iterable_params",
        "swallowed_exceptions",
        "single_shot_timing_assertion",
        "wrapper_protocol_parity",
        "stub_signature_parity",
        "unread_function_params",
        "validation_errors_echo_input",
        "doc_identifier_parity",
        "wallclock_test_waits",
        "standard_stream_restore",
        "hash_fed_by_array_copy",
        "import_cycles",
        "systemexit_in_library",
    }
    assert expected <= enabled, f"dropped from [tool.py_ci_shared]: {sorted(expected - enabled)}"
    workflows = {p.name for p in (REPO / ".github" / "workflows").glob("*.yml")}
    timed = {Path(r.kwargs["workflow_path"]).name for r in CONFIG.gates if r.module == "ci_workflow_timeout_gate"}
    assert timed == workflows, f"workflows without a timeout gate entry: {sorted(workflows - timed)}"


def _checks() -> "dict[str, Callable[[], object]]":
    """Every enabled gate, called as the runner calls it, in one pass over the files: each gate by itself parsed the whole repository again."""
    checks = SharedPass()
    found = {}
    for run in CONFIG.gates:
        gate, _budget = resolve_gate(run)
        found[run.name] = checks.add(gate, **resolve_kwargs(gate, dict(run.kwargs), CONFIG.repo_root))
    return found


_CHECKS = _checks()


@pytest.mark.xdist_group("self_gates")
@pytest.mark.parametrize("name", list(_CHECKS))
def test_gate_passes_on_this_repo(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(REPO)
    try:
        _CHECKS[name]()
    except pytest.skip.Exception as skipped:
        pytest.fail(f"{name} checked nothing on this repo: {skipped}")
