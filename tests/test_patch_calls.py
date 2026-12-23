"""``_patch_calls`` says which name a call replaces and whether it needs the name to be there. The calls themselves are the judge: each sample also runs."""

from __future__ import annotations

import ast
import sys
import types
from unittest import mock

import pytest

from py_ci_shared._patch_calls import Replaced, injects_a_mock, replaced_names

_IMPORTS = """
from unittest import mock
from unittest.mock import DEFAULT, patch
from unittest.mock import patch as p

import patched as mod

WHERE = 'patched'
RAISING = False
"""


@pytest.fixture
def patched(monkeypatch) -> types.ModuleType:
    """An importable module that has one name, ``there``."""
    module = types.ModuleType("patched")
    module.there = 1  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "patched", module)
    return module


def _read(line: str) -> "tuple[ast.Module, list[ast.Call]]":
    tree = ast.parse(_IMPORTS + line)
    return tree, [node for node in ast.walk(tree.body[-1]) if isinstance(node, ast.Call)]


@pytest.mark.parametrize("name", ["new", "open", "there"])
@pytest.mark.parametrize(
    "line",
    [
        "setattr(mod, 'new', 2)",
        "monkeypatch.setattr(mod, 'new', 2)",
        "monkeypatch.setattr(mod, 'new', 2, raising=False)",
        "monkeypatch.setattr(mod, 'new', 2, raising=RAISING)",
        "monkeypatch.setattr(mod, 'new', 2, raising=True)",
        "monkeypatch.setattr(mod, 'new', 2, False)",
        "monkeypatch.setattr(target=mod, name='new', value=2)",
        "monkeypatch.setattr('patched.new', 2)",
        "monkeypatch.setattr(f'{WHERE}.new', 2, raising=False)",
        "monkeypatch.delattr(mod, 'new')",
        "monkeypatch.delattr(mod, 'new', raising=False)",
        "monkeypatch.delattr(mod, 'new', False)",
        "monkeypatch.delattr('patched.new')",
        "patch('patched.new').start()",
        "patch(target='patched.new', new=2).start()",
        "p('patched.new', create=True).start()",
        "patch('patched.new', 2, None, True).start()",
        "patch.object(mod, 'new').start()",
        "mock.patch.object(target=mod, attribute='new', create=True).start()",
        "p.object(mod, 'new', 2, None, True).start()",
        "patch.multiple(mod, new=2).start()",
        "patch.multiple('patched', new=2, create=True).start()",
        "patch.multiple('patched', None, True, new=2).start()",
    ],
)
def test_a_call_creates_the_name_when_it_does_not_need_it(patched, line: str, name: str):
    line = line.replace("'new'", f"'{name}'").replace(".new'", f".{name}'").replace(" new=2)", f" {name}=2)").replace(" new=2, create", f" {name}=2, create")
    tree, calls = _read(line)
    found = [replaced for call in calls for replaced in replaced_names(call, tree)]
    assert [replaced.name for replaced in found] == [name]
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setitem(sys.modules, "patched", types.ModuleType("patched"))  # it has none of the names
        names = {"monkeypatch": monkeypatch}
        try:
            exec(compile(tree, "sample.py", "exec"), names)
            works = True
        except AttributeError:
            works = False
        finally:
            mock.patch.stopall()
    assert found[0].creates is works


@pytest.mark.parametrize(
    ("line", "owner", "given"),
    [
        ("patch('a.b.new')", "a.b", None),
        ("patch('a.b.new', fake)", "a.b", "fake"),
        ("patch('a.b.new', new=DEFAULT)", "a.b", None),
        ("patch.object(mod.part, 'new', new=fake)", "mod.part", "fake"),
        ("patch.multiple('a.b', spec=True, new=fake)", "a.b", "fake"),
        ("patch.multiple(mod, new=DEFAULT)", "mod", None),
        ("monkeypatch.setattr('a.b.new', fake)", "a.b", "fake"),
        ("monkeypatch.setattr(mod, 'new', fake)", "mod", "fake"),
        ("monkeypatch.delattr(mod, 'new')", "mod", None),
        ("mocker.patch('a.b.new')", "a.b", None),
        ("mocker.patch.object(mod, 'new', fake)", "mod", "fake"),
        ("self.monkeypatch.setattr(mod, 'new', fake)", "mod", "fake"),
    ],
)
def test_owner_name_and_what_takes_its_place(line: str, owner: str, given: "str | None"):
    tree, calls = _read(line)
    (found,) = replaced_names(calls[0], tree)
    assert isinstance(found, Replaced) and found.name == "new"
    assert (found.owner if isinstance(found.owner, str) else ast.unparse(found.owner)) == owner
    assert (None if found.given is None else ast.unparse(found.given)) == given


@pytest.mark.parametrize(
    "line",
    [
        "client.patch('/items/1.json', data)",
        "client.patch(url)",
        "patch('no_module')",
        "patch(unknown)",
        "patch.dict(mod.TABLE, {'new': 1})",
        "monkeypatch.setitem(sys.modules, 'a.b', fake)",
        "monkeypatch.setattr(mod, name, fake)",
        "thing.object(mod, 'new')",
        "thing.multiple(mod, new=1)",
        "patch.object(mod)",
        "patch()",
    ],
)
def test_what_replaces_no_name_that_the_source_tells(line: str):
    tree, calls = _read(line)
    assert [replaced for call in calls for replaced in replaced_names(call, tree)] == []


@pytest.mark.parametrize(
    "decorator",
    [
        "patch('patched.there')",
        "p(target='patched.there')",
        "patch('patched.there', 2)",
        "patch('patched.there', new=2)",
        "patch('patched.there', new=None)",
        "patch('patched.there', DEFAULT)",
        "mock.patch('patched.there', spec=True)",
        "patch('patched.there', new_callable=dict)",
        "patch.object(mod, 'there')",
        "patch.object(mod, 'there', 2)",
        "mock.patch.object(mod, 'there', new=mock.DEFAULT)",
        "patch.multiple(mod, there=2)",
        "patch.dict({}, there=2)",
    ],
)
def test_a_decorator_that_hands_its_mock_to_the_function(patched, decorator: str):
    tree = ast.parse(f"{_IMPORTS}\n@{decorator}\ndef count(*handed):\n    return len(handed)\n")
    function = tree.body[-1]
    assert isinstance(function, ast.FunctionDef)
    names: "dict[str, object]" = {}
    exec(compile(tree, "sample.py", "exec"), names)
    assert injects_a_mock(function.decorator_list[0], tree) is bool(names["count"]())  # type: ignore[operator]


@pytest.mark.parametrize("decorator", ["patch", "pytest.fixture", "app.patch('/items')", "fixture()"])
def test_other_decorators_hand_in_nothing(decorator: str):
    tree = ast.parse(f"{_IMPORTS}\n@{decorator}\ndef f(made): ...\n")
    function = tree.body[-1]
    assert isinstance(function, ast.FunctionDef)
    assert injects_a_mock(function.decorator_list[0], tree) is (decorator == "app.patch('/items')")
