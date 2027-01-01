"""A TOML or YAML document is parsed once for all gates and for the next run, and every gate goes through the one door that does that."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
import yaml

from py_ci_shared import _workflow_reader
from py_ci_shared._core import ImportAliases, documents, parse_file, visit_cache
from py_ci_shared._core.lockstep import SharedPass
from py_ci_shared.toml_compat import tomllib

SRC = Path(__file__).resolve().parents[1] / "src" / "py_ci_shared"
_PARSERS = frozenset({"tomllib.loads", "tomllib.load", "toml_compat.tomllib.loads", "yaml.safe_load", "yaml.load", "yaml.compose"})
EXEMPT = {
    "_core/config.py": "the settings of the plugin, read once in a process before there is a pass",
    "_core/documents.py": "the door itself",
    "_workflow_reader.py": "a loader of its own, remembered in the same way",
    "wrap_prepush_hooks.py": "wants the places of the nodes in the text, not what it says",
    "bump_pin.py": "looks for the first error in a text that it has just changed",
}
_TOML = "\n".join(f'[[package]]\nname = "p{number}"\nwhen = 2026-01-02' for number in range(900))
_YAML = "jobs:\n" + "".join(f"  job{number}:\n    steps: [&a{number} {{run: echo {number}}}, *a{number}]\n" for number in range(200))


@pytest.fixture(autouse=True)
def _own_cache(tmp_path_factory, monkeypatch):
    home = str(tmp_path_factory.mktemp("home"))
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    monkeypatch.delenv("PY_CI_SHARED_NO_CACHE", raising=False)


@pytest.fixture
def parsed(monkeypatch) -> "list[int]":
    """The lengths of the texts that reached a parser."""
    seen: "list[int]" = []

    def noted(real: Any) -> Any:
        return lambda text, *args, **kwargs: seen.append(len(text)) or real(text, *args, **kwargs)

    monkeypatch.setattr(tomllib, "loads", noted(tomllib.loads))
    monkeypatch.setattr(yaml, "load", noted(yaml.load))  # safe_load() calls it
    return seen


def _in_a_pass(*calls: Any) -> "list[Any]":
    checks = SharedPass()
    checks.add(int)
    results = [checks.add(call) for call in calls]
    return [result() for result in results]


@pytest.mark.parametrize("read, text", [(documents.toml_of, _TOML), (documents.yaml_of, _YAML)], ids=["toml", "yaml"])
def test_two_gates_and_the_next_run_share_one_parsing(read: Any, text: str, parsed: "list[int]"):
    expected = read(text)
    parsed.clear()
    one, other = _in_a_pass(lambda: read(text), lambda: read(text))
    again = _in_a_pass(lambda: read(text))[0]
    assert parsed == [len(text)]
    assert one == other == again == expected
    one.clear()  # an object of its own for each
    assert other == expected
    changed = text.replace("9", "8", 1)
    assert _in_a_pass(lambda: read(changed)) == [read(changed)] != [expected]


def test_a_short_text_a_gate_by_itself_and_a_switched_off_cache_go_to_the_parser(parsed: "list[int]", monkeypatch):
    for _ in range(2):
        assert _in_a_pass(lambda: documents.toml_of("a = 1")) == [{"a": 1}]
        documents.yaml_of(_YAML)
    monkeypatch.setenv("PY_CI_SHARED_NO_CACHE", "1")
    _in_a_pass(lambda: documents.yaml_of(_YAML), lambda: documents.yaml_of(_YAML))
    assert parsed == [5, len(_YAML)] * 2 + [len(_YAML)] * 2


def test_a_long_lock_file_is_remembered_outside_a_pass_too(parsed: "list[int]"):
    text = "\n".join([_TOML] * 8)
    assert len(text) > visit_cache._LONG_TEXT
    assert documents.toml_of(text) == documents.toml_of(text)
    assert parsed == [len(text)]


@pytest.mark.parametrize("read, text, error", [(documents.toml_of, _TOML + "\n=", tomllib.TOMLDecodeError), (documents.yaml_of, _YAML + "\n}", yaml.YAMLError)], ids=["toml", "yaml"])
def test_an_error_is_raised_every_time(read: Any, text: str, error: "type[Exception]", parsed: "list[int]"):
    def message() -> str:
        with pytest.raises(error) as caught:
            read(text)
        return str(caught.value)

    alone = message()
    parsed.clear()
    assert _in_a_pass(message, message) == [alone, alone]
    assert len(parsed) == 2


def test_the_lines_of_a_workflow_survive(tmp_path, parsed: "list[int]"):
    path = tmp_path / "ci.yml"
    path.write_bytes(_YAML.encode())
    for _ in range(2):
        ((text, doc),) = _in_a_pass(lambda: _workflow_reader.load_yaml(path))
        assert (text, doc.line, doc["jobs"].key_lines["job3"], doc["jobs"]["job3"].line) == (_YAML, 1, 8, 9)
        assert doc["jobs"]["job3"]["steps"][0] is doc["jobs"]["job3"]["steps"][1]
    assert parsed == [len(_YAML)]


def _direct_calls(tree: ast.Module) -> "list[int]":
    aliases = ImportAliases.from_tree(tree)
    calls = ((node.lineno, aliases.qualified_name(node) or "") for node in ast.walk(tree) if isinstance(node, ast.Call))
    return sorted(line for line, name in calls if name in _PARSERS or name.endswith((".tomllib.loads", ".tomllib.load")))


def test_only_the_listed_modules_call_a_parser_themselves():
    found = {path.relative_to(SRC).as_posix(): _direct_calls(parse_file(path)) for path in sorted(SRC.rglob("*.py"))}
    calling = {rel: lines for rel, lines in found.items() if lines}
    assert {rel: lines for rel, lines in calling.items() if rel not in EXEMPT} == {}, "ask toml_of() or yaml_of() of _core/documents.py: they parse a text once for all gates"
    assert sorted(EXEMPT) == sorted(calling), "an exemption that is no longer needed"


def test_the_check_sees_every_spelling():
    source = "import yaml as y\nfrom yaml import safe_load\nfrom ._toml_compat import tomllib\nimport tomllib as t\ny.safe_load('')\nsafe_load('')\ntomllib.loads('')\nt.loads('')\n"
    assert _direct_calls(ast.parse(source)) == [5, 6, 7, 8]
