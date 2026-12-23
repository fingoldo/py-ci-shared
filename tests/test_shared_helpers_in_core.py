"""52-T4 / 52-S15: the helpers that were copied, with identical bodies, into several scanners now live once in ``_core``.

Each case names the shared function in ``py_ci_shared._core.shared_helpers`` and every scanner that imported it under the old
private name. The identity check fails while a scanner still carries its own copy (or while the shared module is missing)."""

from __future__ import annotations

import ast
import importlib

import pytest

from py_ci_shared._core.shared_helpers import argument, assigned, assigned_names, constant_of, exported_by, name_bindings, stored_targets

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
    "_tokens": ("shell_tokens", ["ci_install_covers_conftest", "coverage_config_parity"]),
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
}


@pytest.mark.parametrize("source", CONSTANTS)
def test_a_name_stands_for_a_constant_only_when_one_place_binds_it(source):
    tree = ast.parse(source)
    passed = next(node.args[0] for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "use")
    known = constant_of(passed, tree)
    assert (None if known is None else known.value) == CONSTANTS[source]
