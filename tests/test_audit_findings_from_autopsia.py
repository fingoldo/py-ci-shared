"""Two rules of the code audit that reported correct code of a repository whose gates run in a shared pass."""

from __future__ import annotations

import pytest

from py_ci_shared.code_audit import scan_getattr_literal_on_known_dataclass, scan_getattr_unknown_attribute, scan_redundant_test_fit_calls

_CALLS = "\n\ndef test_a():\n    assert _facts() == 1\n\n\ndef test_b():\n    assert _facts() != 2\n"


@pytest.mark.parametrize(
    "made, reported",
    [
        ("gates = SharedPass()\n_facts = gates.add(collect, ROOT)\n", 0),  # the handle keeps the answer of the one run
        ("_facts: Handle = pass_of_the_folder.gates.add(collect)\n", 0),
        ("def _facts():\n    return fit(1)\n", 1),
        ("_facts = make(collect, ROOT)\n", 1),
        ("def _facts():\n    return fit(1)\n\n\nseen = set()\nseen.add(_facts)\n", 1),  # adding to a set makes no handle
    ],
)
def test_a_handle_of_a_shared_pass_is_no_repeated_work(tmp_path, made, reported):
    (tmp_path / "test_x.py").write_text(made + _CALLS, encoding="utf-8")
    assert len(scan_redundant_test_fit_calls(tmp_path)) == reported


@pytest.mark.parametrize(
    "written, reported",
    [
        ("graph.__dict__[NAME] = 1", 0),
        ('graph.__dict__["ties"] = 1', 0),
        ('vars(graph)["ties"] = 1', 0),
        ('graph.__dict__.setdefault("ties", 1)', 0),
        ("graph.__dict__.update(ties=1)", 0),
        ('vars(graph).update({"ties": 1})', 0),
        ('graph.__dict__["other"] = 1', 1),
        ('print(graph.__dict__["ties"])', 1),  # a read binds nothing
        ('table["ties"] = 1', 1),
    ],
)
def test_an_attribute_written_through_the_dict_of_an_object_is_known(tmp_path, written, reported):
    text = "from dataclasses import dataclass\n\nNAME = 'ties'\n\n\n@dataclass\nclass Graph:\n    size: int\n\n\n"
    text += f"def mark(graph: Graph, table):\n    {written}\n\n\ndef read(graph: Graph):\n    return getattr(graph, NAME, None)\n"
    (tmp_path / "m.py").write_text(text, encoding="utf-8")
    assert len(scan_getattr_unknown_attribute(tmp_path)) == reported
    assert len(scan_getattr_literal_on_known_dataclass(tmp_path)) == reported
