"""A module looks a program up through ``_core.inputs.find_program``, which notes it as an input of the running gate.

``run-all`` replays a remembered PASS while the files are unchanged. A gate that called ``shutil.which`` itself would keep its verdict after the program was
installed, removed or moved on ``PATH``. The clock and git have the same rule (``test_clock_through_one_door.py``, ``test_core_git.py``).
"""

from __future__ import annotations

import ast
from pathlib import Path

from py_ci_shared._core import ImportAliases, parse_file
from py_ci_shared._core.inputs import collect_inputs, environment_state, find_program

SRC = Path(__file__).resolve().parents[1] / "src" / "py_ci_shared"
EXEMPT = {
    "_core/inputs.py": "the door itself",
    "host_gate_lock.py": "a tool copied to other places as one file, so it imports nothing of the package; not a gate",
}


def _lookups(tree: ast.Module) -> "list[int]":
    aliases = ImportAliases.from_tree(tree)
    return sorted(node.lineno for node in ast.walk(tree) if isinstance(node, (ast.Name, ast.Attribute)) and aliases.qualified_name(node) == "shutil.which")


def test_only_the_door_calls_shutil_which():
    found = {path.relative_to(SRC).as_posix(): _lookups(parse_file(path)) for path in sorted(SRC.rglob("*.py"))}
    assert {rel: lines for rel, lines in found.items() if lines and rel not in EXEMPT} == {}, "ask _core.inputs.find_program() instead"
    assert all(found[rel] for rel in EXEMPT), "an exemption that is no longer needed"


def test_the_check_sees_every_spelling():
    assert _lookups(ast.parse("import shutil as s\nfrom shutil import which as w\ns.which('a')\nw('b')\nf = s.which\n")) == [3, 4, 5]


def test_the_state_of_a_program_input_moves_when_the_program_appears_on_the_path(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with collect_inputs() as seen:
        assert find_program("zz_probe_tool") is None
    assert seen == {"program:zz_probe_tool"}
    before = environment_state("program:zz_probe_tool")
    for name in ("zz_probe_tool", "zz_probe_tool.bat"):
        (tmp_path / name).write_text("")
        (tmp_path / name).chmod(0o755)
    assert environment_state("program:zz_probe_tool") != before
