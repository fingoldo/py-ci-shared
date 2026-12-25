"""Tests for py_ci_shared._numba_compiled, the reader of compiled functions behind njit_fastmath_nan and njit_unsupported_calls."""

from __future__ import annotations

import ast

import pytest

from py_ci_shared._numba_compiled import compiled_functions

HEAD = "import functools\nimport numba\nfrom numba import njit\n"
PLAIN = "def f(x):\n    return x\n"


def _compiled(source: str) -> "list[tuple[str, dict[str, object]]]":
    tree = ast.parse(source)
    return [(found.func.name, {key: ast.literal_eval(value) for key, value in found.options.items()}) for found in compiled_functions(tree)]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("@njit(cache=True)\n", ""),
        ("@numba.njit(cache=True)\n", ""),
        ("fast = njit(cache=True)\n@fast\n", ""),
        ("fast = functools.partial(njit, cache=True)\n@fast\n", ""),
        ("fast = functools.partial(njit, cache=True)\n@fast()\n", ""),
        ("OPTIONS = {'cache': True}\n@njit(**OPTIONS)\n", ""),
        ("OPTIONS = dict(cache=True)\n@njit(**OPTIONS)\n", ""),
        ("BASE = {'cache': False}\n@njit(**{**BASE, 'cache': True})\n", ""),
        ("", "g = njit(cache=True)(f)\n"),
        ("", "g = njit(f, cache=True)\n"),
        ("", "def make():\n    return njit(cache=True)(f)\n"),
    ],
)
def test_each_way_to_compile_a_function_is_read_with_its_options(before, after):
    assert _compiled(HEAD + before + PLAIN + after) == [("f", {"cache": True})]


@pytest.mark.parametrize(
    "imports",
    [
        "try:\n    from numba import njit\nexcept ImportError:\n    from ._fallback import njit\n",
        "try:\n    from numba import njit\nexcept ImportError:\n    njit = None\n",
        "try:\n    from numba import njit\nexcept ImportError:\n    def njit(*args, **options):\n        return args[0]\n",
        "try:\n    from ._fallback import njit\nexcept ImportError:\n    from numba import njit\n",
    ],
)
def test_a_fallback_import_does_not_hide_the_compiler(imports):
    assert ("f", {}) in _compiled(imports + "@njit\n" + PLAIN)


def test_torch_script_counts_and_an_njit_of_another_package_does_not():
    assert _compiled("import torch\n@torch.jit.script\n" + PLAIN) == [("f", {})]
    assert _compiled("import numba\nfrom other import njit\n@njit\n" + PLAIN) == []


@pytest.mark.parametrize(
    "code",
    [
        PLAIN,
        PLAIN + "g = functools.partial(f, 1)\n",
        PLAIN + "def wrap(f):\n    return njit(f)\n",  # the parameter, not the function of the module
        "class A:\n    def f(self):\n        return 1\n    def g(self):\n        return njit(f)\n",
        "fast = fast(1)\n@fast\n" + PLAIN,
        "OPTIONS = {**OPTIONS}\n@functools.wraps(**OPTIONS)\n" + PLAIN,
    ],
)
def test_code_that_compiles_no_function_of_the_module(code):
    assert _compiled(HEAD + code) == []


def test_a_later_option_wins_and_an_unknown_one_is_left_out():
    assert _compiled(HEAD + "fast = functools.partial(njit, fastmath=True)\n@fast(fastmath=False)\n" + PLAIN) == [("f", {"fastmath": False})]
    assert _compiled(HEAD + "from .options import OPTIONS\n@njit(**OPTIONS, cache=True)\n" + PLAIN) == [("f", {"cache": True})]
