"""52-T4 / 52-S15: the helpers that were copied, with identical bodies, into several scanners now live once in ``_core``.

Each case names the shared function in ``py_ci_shared._core.shared_helpers`` and every scanner that imported it under the old
private name. The identity check fails while a scanner still carries its own copy (or while the shared module is missing)."""

from __future__ import annotations

import ast
import importlib
from collections import defaultdict
from pathlib import Path

import pytest

import py_ci_shared
from py_ci_shared._core.aliases import ImportAliases
from py_ci_shared._core.shared_helpers import (
    annotated_class,
    argument,
    assigned,
    assigned_names,
    constant_of,
    exported_by,
    leaves,
    name_bindings,
    stored_targets,
    text_of,
    union_members,
    value_behind,
)
from py_ci_shared._core.unparse import unparse_stable

CORE = "py_ci_shared._core.shared_helpers"

#: old private name -> (function in CORE, scanners that must bind the very same object under the old name)
CASES = {
    "_final": ("final_name", ["state_before_work", "verified_then_reopened"]),
    "_head": ("head_name", ["cross_package_private_names", "patch_target_read_at_call"]),
    "_is_test_path": ("is_test_path", ["optional_collaborator_wired", "systemexit_in_library"]),
    "is_test_path": (
        "is_test_path",
        [
            "_gate_report",
            "_text_ratchet",
            "code_audit._base",
            "cross_package_private_names",
            "git_child_env",
            "module_reload_safety",
            "njit_twin_untested",
            "phantom_code_references",
            "sentinel_or_fallback",
            "thread_lifecycle",
        ],
    ),
    "_is_type_checking": ("is_type_checking_test", ["import_cycles", "unexecuted_function_bodies"]),
    "_line_of": ("line_of_index", ["edge_function_hygiene"]),
    "_module_statements": ("module_statements", ["id_keyed_cache_validates_identity", "module_cache_thread_safety"]),
    "_norm": ("normalize_distribution_name", ["sibling_floor_skew", "uv_lock_parity"]),
    "_tokens": ("shell_tokens", ["coverage_config_parity"]),
    "_toml_str": ("toml_quoted", ["_consumers", "_scaffold"]),
}


@pytest.mark.parametrize("local", sorted(CASES))
def test_a_duplicated_helper_is_one_function_in_core(local: str):
    core_name, scanners = CASES[local]
    shared = getattr(importlib.import_module(CORE), core_name)
    for scanner in scanners:
        module = importlib.import_module(f"py_ci_shared.{scanner}")
        assert getattr(module, local) is shared, f"{scanner}.{local} is still its own copy"


@pytest.mark.parametrize(
    "rel, expected",
    [
        ("tests/helpers.py", True),
        ("pkg/test/data.sql", True),
        ("conftest.py", True),
        ("pkg/conftest.py", True),
        ("pkg/test_api.py", True),
        ("pkg/api_test.py", True),
        ("lib/widget_test.dart", True),
        ("pkg/api.py", False),
        ("testing/api.py", False),
        ("pkg/tests.py", False),
        ("pkg/contest.py", False),
        ("latest/api.py", False),
    ],
)
def test_what_a_test_path_is(rel: str, expected: bool):
    from py_ci_shared._core.shared_helpers import is_test_path
    from py_ci_shared.code_audit._base import is_test_file

    assert is_test_path(rel) is expected
    assert is_test_file(rel) is expected


def _node(text: str) -> ast.AST:
    """The statement *text* is; for a bare expression, the expression itself."""
    statement = ast.parse(text).body[0]
    return statement.value if isinstance(statement, ast.Expr) else statement


def _shown(nodes) -> list:
    return [ast.unparse(node) for node in nodes]


#: statement -> (the ``target = value`` pairs, every place it writes)
ASSIGNED = {
    "x = v": (["x = v"], ["x"]),
    "x: T = v": (["x = v"], ["x"]),
    "x: T": ([], []),
    "(x := v)": (["x = v"], ["x"]),
    "a = b = v": (["a = v", "b = v"], ["a", "b"]),
    "a, b = v, w": (["a = v", "b = w"], ["a", "b"]),
    "a, (b, c) = v, (w, x)": (["a = v", "b = w", "c = x"], ["a", "b", "c"]),
    "a, b = f()": (["(a, b) = f()"], ["a", "b"]),
    "a, *b = v, w": (["(a, *b) = (v, w)"], ["a", "b"]),
    "o.a, d[k] = v, w": (["o.a = v", "d[k] = w"], ["o.a", "d[k]"]),
    "x += v": ([], ["x"]),
    "f(x)": ([], []),
}


@pytest.mark.parametrize("statement", ASSIGNED)
def test_what_a_statement_assigns_and_where_it_writes(statement):
    pairs, written = ASSIGNED[statement]
    node = _node(statement)
    assert [f"{target} = {value}" for target, value in zip(_shown(t for t, _ in assigned(node)), _shown(v for _, v in assigned(node)))] == pairs
    assert _shown(stored_targets(node)) == written


def test_only_plain_names_are_assigned_names():
    assert [name for name, _ in assigned_names(_node("a, o.b, d[k] = 1, 2, 3"))] == ["a"]
    assert sorted(name for name, _ in name_bindings(ast.parse("a = 1\ndef f():\n    b: int = 2\n    if (c := 3):\n        d = e = 4\n"))) == ["a", "b", "c", "d", "e"]


@pytest.mark.parametrize("statement", ["__all__ = [a]", "__all__: list[str] = [a]", "__all__ += [a]", "x, __all__ = 1, [a]"])
def test_every_way_to_fill_all_is_an_export(statement):
    value = exported_by(_node(statement))
    assert value is not None and ast.unparse(value) == "[a]"


@pytest.mark.parametrize("statement", ["all_ = [a]", "x += [a]", "__all__: list[str]", "m.__all__ = [a]"])
def test_nothing_else_is_an_export(statement):
    assert exported_by(_node(statement)) is None


@pytest.mark.parametrize(("call", "found"), [("f(a, b)", "b"), ("f(a, dst=b)", "b"), ("f(a, target=b)", "b"), ("f(a)", None), ("f(a, other=b)", None)])
def test_an_argument_is_found_by_position_and_by_name(call, found):
    value = argument(_node(call), 1, "dst", "target")
    assert (None if value is None else ast.unparse(value)) == found


CONSTANTS = {
    "daemon = True\nuse(daemon)": True,
    "daemon: bool = True\nuse(daemon)": True,
    "daemon, name = True, 'x'\nuse(daemon)": True,
    "use(True)": True,
    "daemon = True\ndaemon = f()\nuse(daemon)": None,
    "daemon = True\ndaemon |= x\nuse(daemon)": None,
    "daemon = True\ndef g(daemon): use(daemon)": None,
    "daemon = True\nfor daemon in x: pass\nuse(daemon)": None,
    "daemon = True\nfrom m import daemon\nuse(daemon)": None,
    "daemon = f()\nuse(daemon)": None,
    "use(daemon)": None,
    # Each scope has names of its own: what another function calls daemon says nothing about this one.
    "def f():\n    daemon = True\n    use(daemon)\ndef g():\n    daemon = False": True,
    "daemon = True\ndef f(): use(daemon)\ndef g():\n    daemon = False": True,
    "def f():\n    daemon = True\nuse(daemon)": None,
    "daemon = True\ndef f():\n    daemon = False\n    use(daemon)": False,
    "daemon = True\ndef f():\n    global daemon\n    daemon = False\nuse(daemon)": None,
    "daemon = True\ndef f():\n    global daemon\n    return daemon\nuse(daemon)": True,
    "daemon = True\ndef f():\n    global daemon\n    daemon = False\ndef g():\n    daemon = True\n    use(daemon)": True,
    "def f():\n    global daemon\n    daemon = True\nuse(daemon)": True,
    "def f():\n    daemon = True\n    def g():\n        nonlocal daemon\n        daemon = False\n    use(daemon)": None,
    "daemon = True\nuse(daemon) if (daemon := g()) else 0": None,
    "daemon = True\nf = lambda: use(daemon)": True,
    "daemon = True\nf = lambda daemon: use(daemon)": None,
    "daemon = True\n[use(daemon) for daemon in x]": None,
    "daemon = True\n[use(daemon) for other in x]": True,
    "class C:\n    daemon = True\n    use(daemon)": True,
    "daemon = False\nclass C:\n    daemon = True\n    def f(self): use(daemon)": False,
    "with x as daemon: use(daemon)": None,
    "try: f()\nexcept E as daemon: use(daemon)": None,
}


@pytest.mark.parametrize("source", CONSTANTS)
def test_a_name_stands_for_a_constant_only_when_one_place_of_its_scope_binds_it(source):
    known = constant_of(*_passed(source))
    assert (None if known is None else known.value) == CONSTANTS[source]


#: Source -> what stands behind the argument of ``use(...)``, as source text.
BEHIND = {
    "use(f(1))": "f(1)",
    "a = f(1)\nuse(a)": "f(1)",
    "a = f(1)\nb = a\ndef g(): use(b)": "f(1)",
    "a = f(1)\nuse(a.b)": "a.b",
    "a = f(1)\na = f(2)\nuse(a)": "a",
    "def g(a): use(a)": "a",
    "for a in x: use(a)": "a",
    "from m import a\nuse(a)": "a",
    "a = b\nb = a\nuse(a)": "b",  # ends after a few names
    "a = a.strip()\nuse(a)": "a.strip()",
}


def _passed(source: str) -> "tuple[ast.expr, ast.Module]":
    """What the source gives to ``use(...)``, and its tree."""
    tree = ast.parse(source)
    return next(node.args[0] for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "use"), tree


@pytest.mark.parametrize("source", BEHIND)
def test_what_stands_behind_a_name(source):
    assert unparse_stable(value_behind(*_passed(source))) == BEHIND[source]


#: Source -> the text of the argument of ``use(...)``: with an unknown piece left as None, and with ``?`` for each one.
TEXTS = {
    "use('ab')": ("ab", "ab"),
    "a = 'x'\nuse(a + 'y' + 'z')": ("xyz", "xyz"),
    "a = 'x'\nuse(f'{a}-{a}')": ("x-x", "x-x"),
    "n = 5\nuse(f'LIMIT {n}')": ("LIMIT 5", "LIMIT 5"),
    "a = 'x'\nb = a + 'y'\nuse(f'<{b}>')": ("<xy>", "<xy>"),
    "use('')": ("", ""),
    "use(f'')": ("", ""),
    "use('a' + f(1))": (None, "a?"),
    "use(f'a {b} c')": (None, "a ? c"),
    "a = 'x'\nuse(f'{a!r}')": (None, "?"),
    "a = 'x'\nuse(f'{a:>4}')": (None, "?"),
    "use(5)": (None, "?"),
    "use(b'ab')": (None, "?"),
    "use('ab' * 2)": (None, "?"),
    "def g(a): use(a)": (None, "?"),
    "a = a + 'x'\nuse(a)": (None, "?x"),  # ends
    "a = f'{a}{a}'\nuse(a)": (None, "??"),
}


@pytest.mark.parametrize("source", TEXTS)
def test_the_text_of_an_expression(source):
    node, tree = _passed(source)
    assert (text_of(node, tree), text_of(node, tree, unknown="?")) == TEXTS[source]
    assert (text_of(None, tree), text_of(None, tree, unknown="?")) == (None, "?")


@pytest.mark.parametrize(
    ("annotation", "members"),
    [
        ("int", ["int"]),
        ("int | None", ["int", "None"]),
        ("Optional[int]", ["int", "None"]),
        ("_Maybe[int]", ["int", "None"]),
        ("t.Union[int, 'str | None']", ["int", "str", "None"]),
        ("'int | None'", ["int", "None"]),
        ("Annotated[int | None, 'why']", ["int", "None"]),
        ("dict[str, int] | None", ["dict[str, int]", "None"]),
        ("np.ndarray | float", ["numpy.ndarray", "float"]),
        ("'not python('", ["not python("]),
    ],
)
def test_the_members_of_a_union_however_it_is_written(annotation, members):
    aliases = ImportAliases.from_tree(ast.parse("import numpy as np\nimport typing as t\nfrom typing import Annotated, Optional, Optional as _Maybe\n"))
    assert union_members(ast.parse(annotation, mode="eval").body, aliases) == members


@pytest.mark.parametrize(
    ("annotation", "name"),
    [
        ("Config", "Config"),
        ("app.Config", "Config"),
        ("'Config | None'", "Config"),
        ("Optional[app.Config]", "Config"),
        ("Renamed", "Config"),
        ("Config | Other", None),
        ("None", None),
    ],
)
def test_the_one_class_an_annotation_names(annotation, name):
    aliases = ImportAliases.from_tree(ast.parse("import app\nfrom app import Config as Renamed\nfrom typing import Optional\n"))
    assert annotated_class(ast.parse(annotation, mode="eval").body, aliases, lambda _: False) == name


def test_no_annotation_names_no_class():
    assert annotated_class(None, ImportAliases.from_tree(ast.parse("")), lambda _: False) is None


#: The body of an ``if`` -> whether what stands behind the ``if`` can still run after it.
BLOCKS = {
    "return": True,
    "raise OSError": True,
    "continue": True,
    "print('old')\nreturn": True,
    "sys.exit(1)": True,
    "leave(1)": True,  # `from sys import exit as leave`
    "os._exit(1)": True,
    "os.abort()": True,
    "pytest.skip('old')": True,
    "pytest.xfail('old')": True,
    "pytest.fail('old')": True,
    "self.skipTest('old')": True,
    "self.fail('old')": True,
    "if a:\n    return\nelse:\n    raise OSError": True,
    "if a:\n    return\nelif b:\n    pytest.skip('old')\nelse:\n    raise OSError": True,
    "if a:\n    return": False,
    "if a:\n    return\nelif b:\n    raise OSError": False,
    "if a:\n    print('old')\nelse:\n    return": False,
    "return\nprint('never')": False,  # the last statement decides, and nobody writes this
    "print('old')": False,
    "with suppress(OSError):\n    raise OSError": False,
    "pytest.importorskip('tomllib')": False,
    "skip": False,
}


@pytest.mark.parametrize("block", BLOCKS)
def test_a_block_that_never_lets_the_rest_run(block):
    aliases = ImportAliases.from_tree(ast.parse("import os\nimport sys\nimport pytest\nfrom sys import exit as leave\n"))
    assert leaves(ast.parse(block).body, aliases) is BLOCKS[block]


# Both lists may only shrink: take a name out when its copies become one definition, never add one (share the definition instead).
EQUAL_BODIES = [
    "_balanced", "_decorator_name", "_final", "_key", "_module_scope", "_target", "find_cancellation_prone_moments",
    "find_cuda_barrier_divergence", "find_cuda_block_slack_declared", "find_cuda_device_idioms", "find_lock_held_across_io",
]
DRIFTED_CONSTANTS = [
    "SKIP_DIRS", "TEST_DIR_NAMES", "_ADDERS", "_ARRAY_MODULES", "_BROAD", "_CONTAINERS", "_CONTAINER_CALLS", "_DEFAULT_EXCLUDE",
    "_DICT_FACTORIES", "_EXIT_CALLS", "_HASH_SUFFIXES", "_IMPORT_ERRORS", "_JIT_NAMES", "_LOG_METHODS", "_MUTATING_METHODS",
    "_MUTATORS", "_OPENERS", "_PARAMETERS", "_SEED_KEYWORDS", "_SETUP_NAMES", "_SKIP_DIRS", "_STREAMS", "_TEXT_METHODS",
]


def _copies() -> tuple[list[str], list[str]]:
    """Module-level functions with equal bodies in two modules under any name, and constant names whose sets of words overlap and differ."""
    package = Path(py_ci_shared.__file__).parent
    bodies, consts = defaultdict(set), defaultdict(dict)
    for path in sorted(package.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        mod = path.relative_to(package).as_posix()
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                body = n.body[1:] if ast.get_docstring(n) is not None else n.body
                if sum(1 for s in body for _ in ast.walk(s)) >= 40:
                    bodies[ast.dump(ast.Module(body=body, type_ignores=[])) + ast.dump(n.args)].add((mod, n.name))
            elif isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None:
                targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                value = n.value.args[0] if isinstance(n.value, ast.Call) and len(n.value.args) == 1 else n.value
                if isinstance(value, (ast.Set, ast.Tuple, ast.List)) and value.elts and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in value.elts):
                    for t in targets:
                        if isinstance(t, ast.Name) and t.id.isupper():
                            consts[t.id][mod] = frozenset(e.value for e in value.elts)
    equal = sorted(sorted({name for _, name in g})[0] for g in bodies.values() if len({m for m, _ in g}) > 1)
    drifted = sorted(k for k, v in consts.items() if any(a != b and a & b for a in v.values() for b in v.values()))
    return equal, drifted


def test_no_new_equal_body_and_no_new_drifted_constant():
    equal, drifted = _copies()
    assert equal == EQUAL_BODIES
    assert drifted == DRIFTED_CONSTANTS
