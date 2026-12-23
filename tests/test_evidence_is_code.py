"""A word in a comment or a docstring is no evidence that the code does something.

Several rules let a function off when it mentions what the correct code would use: a tie rule for ranks, a coverage check for an out-of-fold buffer,
``GIT_*`` for a cleaned environment. That word has to stand in the code. A note such as ``# ties are not handled here`` switched the rule off for the
whole function, and it is the honest author who writes it.
"""

from __future__ import annotations

import ast

import pytest
from test_gate_teeth import CANARIES, _materialize, _outcome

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


def _annotated(text: str, note: str) -> str:
    """*text* with *note* as the docstring of every function that has none, above its first statement and behind every statement of one line."""
    lines = text.split("\n")
    tree = ast.parse(text)
    for statement in (node for node in ast.walk(tree) if isinstance(node, ast.stmt) and node.lineno == node.end_lineno):
        if not isinstance(statement, (ast.FunctionDef, ast.ClassDef)) and "#" not in lines[statement.lineno - 1]:
            lines[statement.lineno - 1] += f"  # {note}"
    functions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.body[0].lineno > node.lineno]
    for function in sorted(functions, key=lambda node: -node.lineno):
        first = function.body[0]
        margin = " " * first.col_offset
        documented = isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
        lines[first.lineno - 1 : first.lineno - 1] = [f"{margin}# {note}"] if documented else [f'{margin}"""{note}"""', f"{margin}# {note}"]
    return "\n".join(lines)


@pytest.mark.parametrize("gate", sorted(NOTES))
def test_a_note_about_the_correct_code_accepts_nothing(gate, tmp_path):
    plain = _materialize(gate, "violation", tmp_path / "plain")
    noted = _materialize(gate, "violation", tmp_path / "noted")
    for path in sorted(noted.rglob("*.py")):
        path.write_bytes(_annotated(path.read_text(encoding="utf-8-sig"), NOTES[gate]).encode("utf-8"))
    before, after = (_outcome(lambda root=root: CANARIES[gate].run(root)) for root in (plain, noted))
    assert before is not None and after is not None, f"{gate}: a note switched the rule off"
    assert after.count(".py:") == before.count(".py:"), f"{gate}: a note hid a finding\nwithout notes:\n{before}\nwith notes:\n{after}"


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
