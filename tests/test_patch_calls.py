"""``_patch_calls`` says which name a call replaces, whether it needs the name to be there, and which function of the file it puts there. The calls themselves
are the judge: each sample also runs."""

from __future__ import annotations

import ast
import inspect
import sys
import types
from unittest import mock

import pytest

from py_ci_shared._patch_calls import Replaced, injects_a_mock, patch_calls, replaced_names, stand_ins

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
        ("monkeypatch.delattr(mod, 'new', False)", "mod", None),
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


# ---- which function of the file is put there -----------------------------------------------------------------------


def _functions_put_there(source: str) -> "list[str]":
    """The parameters of each function that the calls of *source* put in the place of a name."""
    tree = ast.parse(_IMPORTS + source)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    return [f"({ast.unparse(function.args)})" for call in calls for _, function in stand_ins(call, tree)]


@pytest.mark.parametrize(
    "source",
    [
        "def fake(a): ...\ndef test(monkeypatch):\n    monkeypatch.setattr(mod, 'there', fake)\n    return mod.there\n",
        "def test(monkeypatch):\n    monkeypatch.setattr(mod, 'there', fake)\n    return mod.there\ndef fake(a): ...\n",
        "def test(monkeypatch):\n    monkeypatch.setattr(mod, 'there', lambda a, b=1: a)\n    return mod.there\n",
        "fake = lambda a, *b: a\ndef test(monkeypatch):\n    monkeypatch.setattr('patched.there', fake)\n    return mod.there\n",
        # a function of the test hides that of the module, and of two the one above the call is meant
        "def fake(a): ...\ndef test(monkeypatch):\n    def fake(a, b): ...\n    monkeypatch.setattr(mod, 'there', fake)\n    return mod.there\n",
        "def test(monkeypatch):\n    def fake(a): ...\n    monkeypatch.setattr(mod, 'there', fake)\n    def fake(a, b): ...\n    return mod.there\n",
        "def fake(a): ...\ndef fake(a, b): ...\ndef test(monkeypatch):\n    monkeypatch.setattr(mod, 'there', fake)\n    return mod.there\n",
        "fake = 1\ndef fake(a): ...\ndef test(monkeypatch):\n    monkeypatch.setattr(mod, 'there', fake)\n    return mod.there\n",
        # that of another test is none of this one's
        "def other():\n    def fake(a, b): ...\ndef fake(a): ...\ndef test(monkeypatch):\n    monkeypatch.setattr(mod, 'there', fake)\n    return mod.there\n",
        "def test(monkeypatch):\n    def fake(a): ...\n    def put():\n        monkeypatch.setattr(mod, 'there', fake)\n    put()\n    return mod.there\n",
        # a name of a class body is no name of its methods
        (
            "def fake(a): ...\nclass T:\n    def fake(self, a, b): ...\n    def run(self, monkeypatch):\n        monkeypatch.setattr(mod, 'there', fake)\n"
            "def test(monkeypatch):\n    T().run(monkeypatch)\n    return mod.there\n"
        ),
        # a decorator runs outside the function
        (
            "def fake(a): ...\n@patch.object(mod, 'there', fake)\ndef run():\n    def fake(a, b): ...\n    return mod.there\n"
            "def test(monkeypatch):\n    return run()\n"
        ),
        "def fake(a): ...\ndef test(monkeypatch):\n    with patch('patched.there', new=fake):\n        return mod.there\n",
        "def fake(a): ...\ndef test(monkeypatch):\n    with patch.multiple(mod, there=fake):\n        return mod.there\n",
        # behind a mock
        "def fake(a): ...\ndef test(monkeypatch):\n    with patch('patched.there', side_effect=fake):\n        return mod.there.side_effect\n",
        "def test(monkeypatch):\n    with mock.patch.object(mod, 'there', side_effect=lambda a: a):\n        return mod.there.side_effect\n",
    ],
)
def test_the_function_that_is_put_there_is_the_one_that_python_finds(patched, source: str):
    names: "dict[str, object]" = {}
    exec(compile(_IMPORTS + source, "sample.py", "exec"), names)
    with pytest.MonkeyPatch.context() as monkeypatch:
        put_there = names["test"](monkeypatch)  # type: ignore[operator]
    assert _functions_put_there(source) == [str(inspect.signature(put_there))]


@pytest.mark.parametrize(
    "source",
    [
        "def fake(a): ...\ndef test(monkeypatch, fake):\n    monkeypatch.setattr(mod, 'there', fake)\n",  # a fixture
        "def fake(a): ...\ndef test(monkeypatch):\n    fake = make()\n    monkeypatch.setattr(mod, 'there', fake)\n",
        "def fake(a): ...\ndef test(monkeypatch):\n    from elsewhere import fake\n    monkeypatch.setattr(mod, 'there', fake)\n",
        "def fake(a): ...\ndef test(monkeypatch):\n    for fake in FAKES:\n        monkeypatch.setattr(mod, 'there', fake)\n",
        "def fake(a): ...\ndef test(monkeypatch):\n    with make() as fake:\n        monkeypatch.setattr(mod, 'there', fake)\n",
        "def fake(a): ...\ndef test(monkeypatch):\n    fake, other = make()\n    monkeypatch.setattr(mod, 'there', fake)\n",
        "class fake: ...\ndef test(monkeypatch):\n    monkeypatch.setattr(mod, 'there', fake)\n",
        "def test(monkeypatch):\n    monkeypatch.setattr(mod, 'there', unknown)\n",
        "def test(monkeypatch):\n    monkeypatch.setattr(mod, 'there', 5)\n",
        "def test(monkeypatch):\n    monkeypatch.delattr(mod, 'there', False)\n",
        "def fake(a): ...\ndef test():\n    run(fake, side_effect=fake)\n",
    ],
)
def test_what_is_put_there_is_no_function_that_the_file_tells(source: str):
    assert _functions_put_there(source) == []


def test_every_call_that_replaces_a_name_is_among_the_patch_calls():
    tree = ast.parse(
        _IMPORTS
        + "from builtins import setattr as put\n"
        + "p('patched.there')\nmock.patch.object(mod, 'there')\nput(mod, 'there', 1)\nmonkeypatch.delattr(mod, 'there')\nprint(mod)\nmod.there()\n"
    )
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    replacing = [call for call in calls if replaced_names(call, tree)]
    assert len(replacing) == 4
    assert patch_calls(tree) == replacing


def test_a_call_is_read_once_for_all_the_checks_that_ask():
    tree = ast.parse(_IMPORTS + "patch('patched.there', 1)\n")
    (call,) = patch_calls(tree)
    assert replaced_names(call, tree) is replaced_names(call, tree)
    assert [found.name for found in replaced_names(call, tree)] == ["there"]
