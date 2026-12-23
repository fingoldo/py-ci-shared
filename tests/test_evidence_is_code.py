"""A word in a comment or a docstring is no evidence that the code does something.

Several rules let a function off when it mentions what the correct code would use: a tie rule for ranks, a coverage check for an out-of-fold buffer,
``GIT_*`` for a cleaned environment. That word has to stand in the code. A note such as ``# ties are not handled here`` switched the rule off for the
whole function, and it is the honest author who writes it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _canary_spellings import noted, own_words
from test_gate_teeth import CANARIES, _materialize, _outcome

import py_ci_shared
from py_ci_shared.code_audit.partial_fix import scan_inconsistent_filter, scan_partial_guard_across_siblings
from py_ci_shared.repo_hygiene import find_unguarded_numeric_gates

#: gate -> a note that holds the words the gate takes for the correct code.
NOTES = {
    "clock_day_boundary": "x.date() and .replace(hour=12) would be stable",
    "git_child_env": "GIT_DIR is not scrubbed here, see git_env()",
    "ml_api_contracts": "no classes_, no searchsorted, no label mapping",
    "oof_buffer_zero_init": "coverage is not checked with isnan",
    "ordinal_rank_scatter": "ties are not averaged, see rankdata",
    "predictable_tmp_path": "mkdtemp or a getuid() directory would be safe",
    "unpruned_tree_walk": "worktrees are not pruned with iter_files_pruned",
}


def _said(gate: str, variant: str, note: str, tmp_path: Path) -> "tuple[str, str]":
    """What the gate says about the canary as it is, and with *note* in comments and docstrings; "" when it finds nothing."""
    roots = [_materialize(gate, variant, tmp_path / f"{variant}-{name}") for name in ("plain", "noted")]
    for path in sorted(roots[1].rglob("*.py")):
        path.write_bytes(noted(path.read_text(encoding="utf-8-sig"), note).encode("utf-8"))
    before, after = (_outcome(lambda root=root: CANARIES[gate].run(root)) or "" for root in roots)
    return before, after


@pytest.mark.parametrize("gate", sorted(NOTES))
def test_a_note_about_the_correct_code_accepts_nothing(gate, tmp_path):
    before, after = _said(gate, "violation", NOTES[gate], tmp_path)
    assert before and after, f"{gate}: a note switched the rule off"
    assert after.count(".py:") == before.count(".py:"), f"{gate}: a note hid a finding\nwithout notes:\n{before}\nwith notes:\n{after}"


#: Gates whose verdict their own words in comments may change, with the reason.
READS_PROSE = {
    "caller_frame_mutation": "documented: a function says in its docstring that it changes the caller's frame",
    "cuda_kernel_pointer_types": "documented: the advisory rule leaves out a module that says float32 anywhere",
    "unexecuted_function_bodies": "compares with the line numbers of a coverage report, which the notes move",
}


@pytest.mark.parametrize("gate", sorted(CANARIES))
def test_the_words_a_gate_looks_for_are_no_evidence_in_a_comment(gate, tmp_path):
    """The words are read from the gate itself, so a new gate is asked the question without a line in ``NOTES``."""
    note = own_words(Path(py_ci_shared.__file__).with_name(f"{gate}.py"))
    said = {variant: _said(gate, variant, note, tmp_path) for variant in ("violation", "clean")}
    changed = {variant: texts for variant, texts in said.items() if len({(bool(text), text.count(".py:")) for text in texts}) > 1}
    assert bool(changed) == (gate in READS_PROSE), f"{gate} with the note {note!r}: {changed or 'no longer minds it, remove it from READS_PROSE'}"


def test_a_note_is_no_guard_in_a_family_of_functions(tmp_path):
    guarded = "".join(f"def score_{name}(rows):\n    if not rows:\n        return 0\n    return {name}(rows)\n\n\n" for name in "abc")
    (tmp_path / "m.py").write_text(guarded + "def score_d(rows):\n    # if not rows: the caller has checked\n    return d(rows)\n", encoding="utf-8")
    assert [f.snippet for f in scan_partial_guard_across_siblings(tmp_path)] == ["def score_d(rows):"]


def test_a_docstring_neither_reads_a_collection_nor_filters_it(tmp_path):
    source = 'def rank():\n    """Does not call postmortem_events()."""\n    return causes()\n\n\ndef explain():\n    """See causes()."""\n    return 1\n'
    (tmp_path / "m.py").write_text(source, encoding="utf-8")
    assert [f.line for f in scan_inconsistent_filter(tmp_path, filter_pairs=(("causes", "postmortem_events"),))] == [1]


def test_a_commented_out_guard_guards_no_numeric_gate(tmp_path):
    step = '      - run: |\n          {guard}\n          if [ "$PCT" -lt 80 ]; then exit 1; fi\n'
    for name, guard in {"good.yml": '[ -n "$PCT" ] || exit 1', "bad.yml": '# [ -n "$PCT" ] || exit 1'}.items():
        (tmp_path / name).write_text("jobs:\n  a:\n    steps:\n" + step.format(guard=guard), encoding="utf-8")
    assert [problem.split(":")[0] for problem in find_unguarded_numeric_gates(tmp_path)] == ["bad.yml"]


def test_a_commented_out_comparison_is_no_gate(tmp_path):
    (tmp_path / "a.yml").write_text('jobs:\n  a:\n    steps:\n      - run: |\n          # if [ "$PCT" -lt 80 ]; then exit 1; fi\n          true\n', encoding="utf-8")
    assert find_unguarded_numeric_gates(tmp_path) == []
