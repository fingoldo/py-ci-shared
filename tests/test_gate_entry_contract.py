"""K-15 (audit 2026-10-03): a ratchet on the corpus-gate keyword contract, a ``min_*`` floor and ``allow_unparsed``.

Entries that lacked either on 2026-10-03 are listed in ``tests/baselines/gate_entry_contract.json``; the list may only
shrink. A NEW entry of a corpus-scanning module must take both, so a consumer's ``allow_unparsed = true`` stops
working for one gate and erroring for its neighbour one gate at a time, never in the other direction.
"""

from __future__ import annotations

import importlib
import inspect
import json
import re
from pathlib import Path

import pytest
from _gate_teeth_canaries_more import CANARIES

from py_ci_shared import registry
from py_ci_shared._core import EmptyScanError, UnparsedFilesError, scan_python
from py_ci_shared._core.config import resolve_kwargs
from py_ci_shared._core.gate_contract import check_scan, contract_gaps, scans_a_corpus

BASELINE = Path(__file__).resolve().parent / "baselines" / "gate_entry_contract.json"


def _current_gaps() -> dict[str, str]:
    gaps: dict[str, str] = {}
    for spec in registry.GATES:
        if spec.kind != "gate":
            continue
        module = importlib.import_module(spec.module)
        if not scans_a_corpus(inspect.getsource(module)):
            continue
        for entry in spec.entries:
            missing = contract_gaps(getattr(module, entry))
            if missing:
                gaps[f"{spec.name}.{entry}"] = ",".join(missing)
    return gaps


def test_no_new_corpus_gate_entry_lacks_the_floor_or_allow_unparsed():
    accepted = json.loads(BASELINE.read_text(encoding="utf-8"))["entries"]
    current = _current_gaps()
    new = {k: v for k, v in current.items() if k not in accepted or set(v.split(",")) - set(accepted[k].split(","))}
    assert not new, (
        "these gate entries scan a corpus but lack a min_* floor and/or allow_unparsed (use min_files and "
        "allow_unparsed, see py_ci_shared._core.gate_contract):\n  " + "\n  ".join(f"{k}: {v}" for k, v in sorted(new.items()))
    )
    fixed = {k: v for k, v in accepted.items() if current.get(k) != v}
    assert not fixed, "retrofitted or renamed: update or delete these lines in " + BASELINE.name + ":\n  " + "\n  ".join(sorted(fixed))


def test_every_argument_that_takes_a_set_can_be_written_in_toml(tmp_path):
    """``names - third_party_vars`` ended in a TypeError for the only thing a table can hold, a list."""
    a_set, takes_a_set = re.compile(r"(?:Optional\[)?(?:frozen)?set\b"), {}
    for spec in registry.GATES:
        if spec.kind == "gate":
            for entry in (getattr(importlib.import_module(spec.module), name) for name in spec.entries):
                sets = [p.name for p in inspect.signature(entry).parameters.values() if a_set.match(str(p.annotation).strip("'"))]
                takes_a_set.update({(entry, name): resolve_kwargs(entry, {name: ["x"]}, tmp_path)[name] for name in sets})
    assert len(takes_a_set) > 15, "the search for such arguments lost its subject"
    lists = sorted(f"{entry.__module__}.{entry.__name__}({name})" for (entry, name), value in takes_a_set.items() if not isinstance(value, (set, frozenset)))
    assert lists == []


def test_contract_gaps_reads_the_signature():
    def full(files, *, min_files: int = 1, allow_unparsed: bool = False) -> None: ...

    def other_floor(files, *, min_functions: int = 1) -> None: ...

    def bare(files) -> None: ...

    assert contract_gaps(full) == ()
    assert contract_gaps(other_floor) == ("allow_unparsed",)
    assert contract_gaps(bare) == ("floor", "allow_unparsed")


def test_scans_a_corpus_sees_calls_imports_and_attributes():
    assert scans_a_corpus("from py_ci_shared._core import scan_python\n")
    assert scans_a_corpus("import x\nx.iter_files('.')\n")
    assert not scans_a_corpus("from pathlib import Path\nPath('.').read_text()\n")


#: Gates that read a few named files (workflows, hooks, the settings of the project) ask git for its list or take texts from another module, so there is no walk to put the contract on.
NO_WALK = {
    "append_only_log_shrink",
    "ci_default_branch_never_cancelled",
    "ci_install_covers_conftest",
    "ci_pin_version_skew",
    "ci_test_dir_reachability",
    "ci_workflow_gate",
    "ci_workflow_paths",
    "ci_workflow_timeout_gate",
    "committed_line_endings",
    "cuda_wide_load_alignment",
    "dup_baseline_percent_key",
    "entry_points_resolvable",
    "gate_config_honesty",
    "gate_integrity",
    "git_dependency_pins",
    "hook_hygiene",
    "hook_setup_consistency",
    "hooks_check_what_is_pushed",
    "nginx_served_files",
    "pytest_defaults_declared",
    "sibling_floor_skew",
    "tool_config_dead_entries",
    "tracked_secret_shapes",
    "workflow_installs_pinned",
    "wrap_prepush_hooks",
}


def test_every_gate_that_walks_a_repository_is_seen():
    """The contract finds a gate by the helper that it walks with. 60 gates that moved to new helpers dropped out of it, and nothing said so."""
    unseen = {
        spec.name
        for spec in registry.GATES
        if spec.kind == "gate" and spec.name in CANARIES and not scans_a_corpus(inspect.getsource(importlib.import_module(spec.module)))
    }
    assert unseen == NO_WALK, "name the helper that they walk with in CORPUS_FUNCTIONS of _core/gate_contract.py"


def test_check_scan_applies_the_floor_then_the_unparsed_list(tmp_path):
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(UnparsedFilesError, match=r"bad.py"):
        check_scan(scan_python(tmp_path, use_git=False), min_files=1, allow_unparsed=False)
    check_scan(scan_python(tmp_path, use_git=False), min_files=1, allow_unparsed=True)
    with pytest.raises(EmptyScanError):
        check_scan(scan_python(tmp_path, use_git=False), min_files=2, allow_unparsed=True)


@pytest.mark.parametrize(
    "entry",
    [
        "check_scripts_do_not_write.assert_check_scripts_do_not_write",
        "cors_exposed_headers.assert_cors_headers_are_exposed",
        "missing_input_stops.assert_missing_inputs_stop",
        "predicate_reads_every_collection.assert_predicates_read_every_collection",
        "zero_is_not_unknown.assert_zero_is_not_unknown",
    ],
)
def test_an_unparsed_file_fails_unless_allowed(tmp_path, entry):
    (tmp_path / "tool").mkdir()
    (tmp_path / "tool" / "check_ok.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tool" / "check_bad.py").write_text("def broken(:\n", encoding="utf-8")
    module, name = entry.split(".")
    run = getattr(importlib.import_module(f"py_ci_shared.{module}"), name)
    with pytest.raises(BaseException, match=r"check_bad\.py"):
        run(tmp_path, use_git=False)
    run(tmp_path, use_git=False, allow_unparsed=True)
