"""Python is the judge of the scoped import table: what a name stands for is what the interpreter hands over at that place.

Each program imports the module ``zmod`` or ``ymod`` under some name, may bind that name again in one of Python's ways, and hands ``m.f`` to ``probe``. It runs
with two made-up modules, once for each value of ``BRANCH``, and ``probe`` notes whose ``f`` arrived. The table must name exactly those modules.
"""

from __future__ import annotations

import ast
import sys
import types

import pytest

from py_ci_shared._core.aliases import ImportAliases

HEAD = "import zmod as m\n"
INTO_THE_MODULE = "def g():\n    global m\n    import zmod as m\n"


def _nested(outer: str, inner: str, after: str = "pass") -> str:
    """A function ``f`` that runs *outer*, a function in it that runs *inner*, and *after* in ``f`` again."""
    return f"def f():\n    {outer}\n    def g():\n        {inner}\n    g()\n    {after}\nf()\n"


#: ``PROBE`` stands for ``probe(m.f)``.
PROGRAMS = {
    "a plain use": HEAD + "PROBE\n",
    "a use in a function": HEAD + "def g():\n    PROBE\ng()\n",
    "a parameter": HEAD + "def g(m):\n    PROBE\ng(other)\n",
    "a parameter of a lambda": HEAD + "(lambda m: PROBE)(other)\n",
    "an assignment": HEAD + "def g():\n    m = other\n    PROBE\ng()\n",
    "an annotated assignment": HEAD + "def g():\n    m: object = other\n    PROBE\ng()\n",
    "a loop": HEAD + "def g():\n    for m in [other]:\n        PROBE\ng()\n",
    "a with": HEAD + "def g():\n    with ctx(other) as m:\n        PROBE\ng()\n",
    "a walrus": HEAD + "def g():\n    if (m := other):\n        PROBE\ng()\n",
    "a tuple": HEAD + "def g():\n    m, n = other, 1\n    PROBE\ng()\n",
    "a starred tuple": HEAD + "def g():\n    m, *n = other, 1\n    PROBE\ng()\n",
    "an import in another function": "def h():\n    import zmod as m\ndef g(m=other):\n    PROBE\ng()\n",
    "a class attribute seen from a method": HEAD + "class C:\n    m = other\n    def g(self):\n        PROBE\nC().g()\n",
    "a class attribute seen from the class body": HEAD + "class C:\n    m = other\n    PROBE\n",
    "a default is evaluated outside": HEAD + "def g(m=probe(m.f)):\n    pass\n",
    "a decorator is evaluated outside": HEAD + "def deco(x):\n    return lambda fn: fn\n@deco(probe(m.f))\ndef g(m):\n    pass\n",
    "a list comprehension": HEAD + "[PROBE for m in [other]]\n",
    "a set comprehension": HEAD + "{PROBE for m in [other]}\n",
    "a dict comprehension": HEAD + "{1: PROBE for m in [other]}\n",
    "a generator": HEAD + "list(PROBE for m in [other])\n",
    "the first iterable of a comprehension": HEAD + "[1 for m in [PROBE]]\n",
    "a use after a comprehension": HEAD + "[m for m in [other]]\nPROBE\n",
    "an import in try and in except": f"try:\n    if BRANCH:\n        raise ImportError\n    {HEAD}except ImportError:\n    import ymod as m\nPROBE\n",
    "an import in if and in else": f"if BRANCH:\n    {HEAD}else:\n    import ymod as m\nPROBE\n",
    "a name imported in two branches": "if BRANCH:\n    from zmod import f\nelse:\n    from ymod import f\nprobe(f)\n",
    "an alias of the module": HEAD + "n = m\nprobe(n.f)\n",
    "an alias in place of None": HEAD + "n = None\nif True:\n    n = m\nprobe(n.f)\n",
    # `global` and `nonlocal`: the name lives in a scope around the function that binds it
    "global, only read": HEAD + "def g():\n    global m\n    PROBE\ng()\n",
    "global in the module itself": "global m\n" + HEAD + "PROBE\n",
    "an import into the module": INTO_THE_MODULE + "g()\nPROBE\n",
    "an import into the module over None": "m = None\n" + INTO_THE_MODULE + "g()\nPROBE\n",
    "an import into the module, used in the same function": "m = None\n" + INTO_THE_MODULE + "    PROBE\ng()\n",
    "an import into the module, used in another function": "m = None\n" + INTO_THE_MODULE + "def h():\n    PROBE\ng()\nh()\n",
    "an import into the module from a class body": "class C:\n    global m\n    import zmod as m\nPROBE\n",
    "an alias into the module": "m = None\ndef g():\n    global m\n    import zmod\n    m = zmod\ng()\nPROBE\n",
    "an import into the module from two functions": INTO_THE_MODULE + "def h():\n    global m\n    import ymod as m\n(g if BRANCH else h)()\nPROBE\n",
    "something else into the module": "m = None\ndef g():\n    global m\n    m = other\ng()\nPROBE\n",
    "global passes over the function around it": _nested("m = other", "global m\n        import zmod as m\n        PROBE"),
    "global leaves the function around it alone": _nested("m = other", "global m\n        import zmod as m", "PROBE"),
    "an import into the function around it": _nested("m = None", "nonlocal m\n        import zmod as m", "PROBE"),
    "an import into the function around it, used inside": _nested("m = None", "nonlocal m\n        import zmod as m\n        PROBE"),
    "nonlocal passes over a function that does not bind": _nested(
        "m = None", "def h():\n            nonlocal m\n            import zmod as m\n        h()", "PROBE"
    ),
    "nonlocal leaves the module alone": HEAD + _nested("m = None", "nonlocal m\n        m = other") + "PROBE\n",
}
def _with_match() -> "dict[str, str]":
    """Programs with syntax that 3.9 does not have."""
    if sys.version_info < (3, 10):
        return {}
    return {
        "a captured value": HEAD + "def g():\n    match {'p': other}:\n        case {'p': m}:\n            PROBE\ng()\n",
        "a named pattern": HEAD + "def g():\n    match other:\n        case object() as m:\n            PROBE\ng()\n",
    }


WITH_MATCH = _with_match()
#: Where the table says otherwise on purpose.
OTHERWISE = {
    "an import beats a plain assignment beside it, because of `except ImportError: m = None`": HEAD + "m = other if BRANCH else other\nPROBE\n",
}


class _Context:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, *exc):
        return False


def _handed_over(code: str, monkeypatch) -> "set[str]":
    """Whose ``f`` reached ``probe``, over both values of BRANCH."""
    names, seen = {}, []
    for name in ("zmod", "ymod"):
        module = types.ModuleType(name)
        module.f = object()  # type: ignore[attr-defined]
        names[id(module.f)] = f"{name}.f"
        monkeypatch.setitem(sys.modules, name, module)
    other = types.SimpleNamespace(f=object())
    for branch in (True, False):
        exec(compile(code, "program.py", "exec"), {"probe": seen.append, "other": other, "ctx": _Context, "BRANCH": branch})
    assert seen, "the program never reached the probe"
    return {names[id(x)] for x in seen if id(x) in names}


def _named(code: str) -> "set[str]":
    """The modules' ``f`` that the table names for the argument of ``probe``."""
    tree = ast.parse(code)
    call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "probe")
    return {name for name in ImportAliases.from_tree(tree, scoped=True).qualified_names(call.args[0]) if name.startswith(("zmod", "ymod"))}


@pytest.mark.parametrize("program", list(PROGRAMS.values()), ids=list(PROGRAMS))
def test_a_name_stands_for_what_python_hands_over(program, monkeypatch):
    code = program.replace("PROBE", "probe(m.f)")
    assert _named(code) == _handed_over(code, monkeypatch)


@pytest.mark.skipif(sys.version_info < (3, 10), reason="no match statement before Python 3.10")
@pytest.mark.parametrize("program", list(WITH_MATCH.values()), ids=list(WITH_MATCH))
def test_a_pattern_binds_a_name(program, monkeypatch):
    code = program.replace("PROBE", "probe(m.f)")
    assert _named(code) == _handed_over(code, monkeypatch)


@pytest.mark.parametrize("program", list(OTHERWISE.values()), ids=list(OTHERWISE))
def test_the_stated_exceptions_are_still_exceptions(program, monkeypatch):
    code = program.replace("PROBE", "probe(m.f)")
    assert _named(code) != _handed_over(code, monkeypatch)
