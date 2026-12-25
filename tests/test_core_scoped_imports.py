"""Scope-aware import resolution (ImportAliases.from_tree(scoped=True)) and the gates migrated to it (audit 33-F1)."""

from __future__ import annotations

import ast
import gc
import sys
import weakref
from pathlib import Path

import pytest

from py_ci_shared._core import aliases as core_aliases
from py_ci_shared._core import node_index
from py_ci_shared._core.aliases import ImportAliases
from py_ci_shared.hardcoded_seed_in_library import find_hardcoded_seed_in_library
from py_ci_shared.module_reload_safety import find_unpaired_reloads
from py_ci_shared.naive_utcnow import find_naive_utcnow
from py_ci_shared.stdlib_json_ban import find_stdlib_json_imports
from py_ci_shared.swallowed_exceptions import find_swallowed_exceptions
from py_ci_shared.systemexit_in_library import find_systemexit_in_library
from py_ci_shared.unsafe_deserialization import find_unsafe_deserialization
from py_ci_shared.wallclock_test_waits import find_wallclock_test_waits


def _calls(src: str, *, scoped: bool = True) -> dict[int, "str | None"]:
    tree = ast.parse(src)
    res = ImportAliases.from_tree(tree, scoped=scoped)
    return {n.lineno: res.qualified_name(n) for n in ast.walk(tree) if isinstance(n, ast.Call)}


def test_flat_mode_is_unchanged_a_function_local_import_binds_everywhere():
    src = "import pickle\ndef g():\n    from safe import pickle\ndef f(b):\n    return pickle.loads(b)\n"
    assert _calls(src, scoped=False)[5] == "safe.pickle.loads"


def test_scoped_import_in_another_function_does_not_rebind():
    src = "import pickle\ndef g():\n    from safe import pickle\ndef f(b):\n    return pickle.loads(b)\n"
    assert _calls(src)[5] == "pickle.loads"


def test_a_parameter_shadows_the_import():
    assert _calls("import pickle\ndef f(pickle, b):\n    return pickle.loads(b)\n")[3] is None


def test_a_local_rebind_shadows_the_import_but_the_sibling_still_resolves():
    src = "import pickle\ndef f(b):\n    pickle = safe.L()\n    return pickle.loads(b)\ndef g(b):\n    return pickle.loads(b)\n"
    got = _calls(src)
    assert got[4] is None and got[6] == "pickle.loads"


def test_one_hop_alias_of_a_module_and_of_a_function():
    src = "import pickle\ndef f(b):\n    p = pickle\n    return p.loads(b)\ndef g(b):\n    L = pickle.loads\n    return L(b)\n"
    got = _calls(src)
    assert got[4] == "pickle.loads" and got[7] == "pickle.loads"


def test_a_try_except_import_fallback_does_not_count_as_a_shadow():
    src = "try:\n    import json\nexcept ImportError:\n    json = None\ndef f():\n    return json.loads('1')\n"
    assert _calls(src)[6] == "json.loads"


def test_class_body_names_are_invisible_to_methods_and_builtins_resolve_to_themselves():
    src = "import os\nclass A:\n    os = 1\n    def m(self):\n        return os.getcwd() + str(open('x'))\n"
    tree = ast.parse(src)
    res = ImportAliases.from_tree(tree, scoped=True)
    names = {res.qualified_name(n) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert names == {"os.getcwd", "str", "open"}


def _unsafe(tmp_path: Path, src: str) -> list[int]:
    (tmp_path / "m.py").write_text(src, encoding="utf-8")
    return [f.line for f in find_unsafe_deserialization(tmp_path, use_git=False)]


def test_unsafe_deserialization_not_silenced_by_a_stray_local_import(tmp_path):
    src = "import pickle\n\n\ndef g():\n    from safe import pickle\n\n\ndef f(b):\n    return pickle.loads(b)\n"
    assert _unsafe(tmp_path, src) == [9]


def test_unsafe_deserialization_ignores_a_parameter_named_like_the_library(tmp_path):
    assert _unsafe(tmp_path, "import pickle\n\n\ndef f(pickle, b):\n    return pickle.loads(b)\n") == []


def test_unsafe_deserialization_follows_a_module_alias_and_a_function_alias(tmp_path):
    src = "import pickle\n\n\ndef f(b):\n    p = pickle\n    return p.loads(b)\n\n\ndef g(b):\n    L = pickle.loads\n    return L(b)\n"
    assert _unsafe(tmp_path, src) == [6, 11]


@pytest.mark.parametrize(
    "lazy",
    [
        "torch = None\n\n\ndef _lazy():\n    global torch\n    import torch\n",
        "\n\n\ndef _lazy():\n    global torch\n    import torch\n",
        "torch = None\n\n\ndef _lazy():\n    global torch; import torch as t\n    torch = t\n",
    ],
    ids=["over None", "nothing in the module", "through another name"],
)
def test_unsafe_deserialization_follows_a_lazy_import_into_the_module(tmp_path, lazy):
    """``global torch`` and then ``import torch`` binds the name of the module; the ``None`` that keeps its place hid the import."""
    assert _unsafe(tmp_path, f"{lazy}\n\ndef load(p):\n    _lazy()\n    return torch.load(p)\n") == [11]


def test_naive_utcnow_aware_library_exemption_requires_a_real_import(tmp_path):
    (tmp_path / "m.py").write_text("import datetime\n\n\ndef f(arrow=datetime.datetime):\n    return arrow.utcnow()\n", encoding="utf-8")
    assert len(find_naive_utcnow(tmp_path, use_git=False)) == 1
    (tmp_path / "m.py").write_text("import arrow\n\n\ndef f():\n    return arrow.utcnow()\n", encoding="utf-8")
    assert find_naive_utcnow(tmp_path, use_git=False) == []


def _private_parent_map(tree):
    """The table the scoped aliases built for themselves before they read the shared one: every child to its parent, a child of the tree itself to None."""
    parents = {}
    stack = [tree]
    while stack:
        cur = stack.pop()
        for child in ast.iter_child_nodes(cur):
            parents[id(child)] = None if cur is tree else cur
            stack.append(child)
    return parents


def test_scoped_resolution_reads_the_shared_parent_table_and_resolves_the_same_names(monkeypatch):
    """swallowed_exceptions and systemexit_in_library built a private parent map of every file's tree."""
    src = (
        "import os\nimport pickle as pk\n\nclass C:\n    import json\n\n    def m(self, os):\n        a = os.path.join('a')\n        return a, json.dumps(1)\n\n"
        "def f(b):\n    from safe import pk\n    g = lambda pk: pk.loads(b)\n    return pk.loads(b), g, os.getcwd()\n\nx = pk.dumps(1)\n"
    )

    assert core_aliases.parent_map is node_index.parent_map

    def resolved():
        tree = ast.parse(src)
        aliases = ImportAliases.from_tree(tree, scoped=True)
        return [aliases.qualified_name(node) for node in ast.walk(tree) if isinstance(node, ast.Call)]

    shared = resolved()
    monkeypatch.setattr(core_aliases, "parent_map", _private_parent_map)
    assert shared == resolved()
    assert "pickle.dumps" in shared and "safe.pk.loads" in shared


def _resolved(src: str) -> dict[str, "tuple[str, ...]"]:
    """``{source of the callee: every target it can have}`` for the calls of *src*, by scope."""
    tree = ast.parse(src)
    aliases = ImportAliases.from_tree(tree, scoped=True)
    return {ast.unparse(node.func): aliases.qualified_names(node) for node in ast.walk(tree) if isinstance(node, ast.Call)}


@pytest.mark.parametrize(
    "comprehension",
    [
        "[pickle.loads(b) for pickle in readers]",
        "{pickle.loads(b) for pickle in readers}",
        "{b: pickle.loads(b) for _, pickle in readers}",
        "list(pickle.loads(b) for pickle in readers)",
        "[x for pickle in readers for x in pickle.loads(b)]",
        "[[pickle.loads(b) for b in bs] for pickle in readers]",
        "[pickle for pickle in readers if pickle.loads(b)]",
    ],
)
def test_a_comprehension_variable_shadows_the_import_inside_it_only(comprehension):
    assert _resolved(f"import pickle\nx = {comprehension}\n")["pickle.loads"] == ()
    assert _calls(f"import pickle\nx = {comprehension}\npickle.loads(b)\n")[3] == "pickle.loads"


def test_the_first_iterable_and_a_walrus_belong_to_the_scope_around_a_comprehension():
    assert _resolved("import pickle\nx = [pickle for pickle in pickle.loads(b)]\n")["pickle.loads"] == ("pickle.loads",)
    walrus = "import pickle\ndef f(b):\n    x = [(pickle := y) for y in b]\n    return pickle.loads(b)\n"
    assert _calls(walrus)[4] is None


@pytest.mark.skipif(sys.version_info < (3, 10), reason="no match statement before Python 3.10")
@pytest.mark.parametrize("pattern", ["{'p': pickle}", "[*pickle]", "{**pickle}", "int() as pickle", "pickle"])
def test_a_case_capture_shadows_the_import(pattern):
    src = f"import pickle\ndef f(x, b):\n    match x:\n        case {pattern}:\n            return pickle.loads(b)\n"
    assert _calls(src)[5] is None


_FALLBACK = "try:\n    import ujson as js\nexcept ImportError:\n    import json as js\n"


def test_a_name_imported_twice_has_both_targets_and_the_last_one_is_the_name():
    tree = ast.parse(_FALLBACK + "js.loads(b)\nother = js\nother.dumps(b)\n")
    for scoped in (False, True):
        aliases = ImportAliases.from_tree(tree, scoped=scoped)
        call = tree.body[1].value
        assert aliases.qualified_names(call) == ("ujson.loads", "json.loads")
        assert aliases.qualified_name(call) == "json.loads"
        assert aliases.mapping == {"js": "json"}  # its readers expect one string per name
    assert ImportAliases.from_tree(tree, scoped=True).qualified_names(tree.body[3].value) == ("ujson.dumps", "json.dumps")  # through the alias


def test_qualified_names_is_empty_where_qualified_name_is_none():
    tree = ast.parse("import pickle\ndef f(pickle):\n    pickle.loads(b)\n    f()()\n    print(b)\n")
    aliases = ImportAliases.from_tree(tree, scoped=True)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert {ast.unparse(node): aliases.qualified_names(node) for node in calls} == {"pickle.loads(b)": (), "f()()": (), "f()": (), "print(b)": ("print",)}


def _swallowed(root: Path) -> list:
    return find_swallowed_exceptions(root)[0]


def _either(first: str, second: str) -> str:
    return f"try:\n    {first}\nexcept ImportError:\n    {second}\n"


@pytest.mark.parametrize("banned_first", [True, False])
@pytest.mark.parametrize(
    "find, banned, harmless, use, folder",
    [
        (find_unsafe_deserialization, "import pickle as p", "import safe as p", "def f(b):\n    return p.loads(b)\n", "."),
        (find_unsafe_deserialization, "from pickle import Unpickler as U", "from safe import U", "def f(b):\n    return U(b).load()\n", "."),
        (find_unsafe_deserialization, "import torch as t", "import safe as t", "def f(b):\n    return t.load(b)\n", "."),
        (find_unsafe_deserialization, "from yaml import Loader as L", "from yaml import SafeLoader as L", "import yaml\ndef f(b):\n    return yaml.load(b, L)\n", "."),
        (find_naive_utcnow, "from datetime import datetime as d", "import arrow as d", "def f():\n    return d.utcnow()\n", "."),
        (find_stdlib_json_imports, "from importlib import import_module as m", "from safe import m", "J = m('json')\n", "."),
        (find_unpaired_reloads, "from importlib import reload as r", "from safe import r", "def test_a():\n    r(x)\n", "tests"),
        (find_wallclock_test_waits, "from time import sleep as s", "from safe import s", "def test_a():\n    s(1)\n", "tests"),
        (find_hardcoded_seed_in_library, "from random import seed as s", "from safe import s", "def f(seed=None):\n    s(7)\n", "."),
        (find_systemexit_in_library, "from sys import exit as leave", "from safe import leave", "def f():\n    leave(1)\n", "."),
        (_swallowed, "from contextlib import suppress as sup", "from safe import sup", "def f():\n    with sup(Exception):\n        g()\n", "."),
    ],
)
def test_a_banned_target_is_found_in_either_branch_of_a_fallback_import(tmp_path, find, banned, harmless, use, folder, banned_first):
    """Only the last import counted, so ``try: import pickle as p`` with a harmless ``except`` branch passed."""
    first, second = (banned, harmless) if banned_first else (harmless, banned)
    target = tmp_path / folder / "test_m.py" if folder == "tests" else tmp_path / "m.py"
    target.parent.mkdir(exist_ok=True)
    target.write_text(_either(first, second) + use, encoding="utf-8")
    assert len(find(tmp_path)) == 1
    target.write_text(_either(harmless, harmless) + use, encoding="utf-8")  # control: no branch imports it
    assert len(find(tmp_path)) == 0


def test_a_comprehension_variable_named_like_a_library_is_no_finding(tmp_path):
    assert _unsafe(tmp_path, "import pickle\n\n\ndef f(readers, b):\n    return [pickle.loads(b) for pickle in readers]\n") == []


@pytest.mark.parametrize(
    "source, last",
    [
        ("from numba import njit as _njit\n_njit(f)\n", "njit"),
        ("from numba import njit\nnjit(f)\n", "njit"),
        ("import numpy as np\nnp.sort(x)\n", "sort"),
        ("import numpy.linalg as la\nla.norm(x)\n", "norm"),
        ("def local(x): ...\nlocal(1)\n", "local"),
        ("table[0](1)\n", None),
        ("make()(1)\n", None),
    ],
)
def test_called_is_the_last_name_as_the_module_spells_it(source, last):
    tree = ast.parse(source)
    call = next(node.value for node in tree.body if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call))
    aliases = ImportAliases.from_tree(tree)
    assert aliases.called(call) == aliases.called(call.func if last else call) == last


@pytest.mark.parametrize(
    "imports, here_and_there, there",
    [
        ("from numba import njit as fast\n", ("fast", "njit"), ("njit",)),
        ("from ._jit import cached_njit as fast\n", ("fast", "cached_njit"), ("cached_njit",)),
        ("try:\n    from numba import njit as fast\nexcept ImportError:\n    from ._compat import noop as fast\n", ("fast", "njit", "noop"), ("njit", "noop")),
        ("", ("fast",), ("fast",)),
    ],
)
def test_a_function_goes_by_its_name_here_and_in_each_module_it_can_come_from(imports, here_and_there, there):
    tree = ast.parse(imports + "fast(f)\n")
    call, aliases = tree.body[-1].value, ImportAliases.from_tree(tree)
    assert aliases.called_names(call) == aliases.called_names(call.func) == here_and_there
    assert aliases.defined_names(call) == there
    assert all(aliases.is_called(call, name) and aliases.is_called(call, {name, "other"}) for name in here_and_there)
    assert not aliases.is_called(call, "fas") and not aliases.is_called(call, "faster")  # a text is one name, not a set of letters


def test_what_has_no_name_goes_by_none():
    call = ast.parse("table[0](1)").body[0].value
    aliases = ImportAliases()
    assert aliases.called_names(call) == aliases.defined_names(call) == ()
    assert not aliases.is_called(call, "table")


@pytest.mark.parametrize("asked", ["never", "by qualified_name", "by value_of"])
def test_a_tree_is_freed_once_nobody_holds_it(asked):
    """The scoped aliases lie in the memo of their tree. When they held the tree as well, each tree that a gate had asked about stayed for the whole run, and
    PY_CI_SHARED_PARSE_CACHE_MB limited nothing."""
    tree = ast.parse("import pickle\nlimit = 5\ndef f(b):\n    return pickle.loads(b, limit)\n")
    aliases = ImportAliases.from_tree(tree, scoped=True)
    call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call))
    if asked == "by qualified_name":
        assert aliases.qualified_name(call) == "pickle.loads"
    elif asked == "by value_of":
        assert aliases.value_of(call.args[1]).value == 5
    freed = weakref.ref(tree)
    del tree, call, aliases
    gc.collect()
    assert freed() is None


@pytest.mark.parametrize("ask", [ImportAliases.qualified_name, ImportAliases.value_of])
def test_scoped_aliases_refuse_to_guess_once_their_tree_is_gone(ask):
    tree = ast.parse("import pickle\nlimit = 5\nuse(limit)\n")
    aliases, name = ImportAliases.from_tree(tree, scoped=True), tree.body[2].value.args[0]
    del tree
    gc.collect()
    with pytest.raises(ReferenceError, match="hold it"):
        ask(aliases, name)
