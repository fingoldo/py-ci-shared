"""The unresolved-import scanner must catch the real shapes and stay quiet on the legitimate ones."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import ClassVar

import pytest

from py_ci_shared.unresolved_imports import ModuleIndex, find_unresolved_from_imports


def _pkg(root: Path, name: str, files: dict[str, str]) -> Path:
    """Write a package `name` under `root` from {relative path: source}."""
    base = root / name
    for rel, src in files.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(src, encoding="utf-8")
    return root


def _scan(root: Path) -> list[str]:
    """Run the scanner over a synthetic tree rooted at `root`."""
    index = ModuleIndex([root], [root])
    return find_unresolved_from_imports([root], index, resolvable_prefixes=("pkg",))


def test_a_removed_name_at_module_scope_is_caught(tmp_path):
    """The 39-shard shape: a module-scope import of a name a refactor deleted."""
    root = _pkg(
        tmp_path,
        "pkg",
        {
            "__init__.py": "",
            "helpers.py": "def kept():\n    return 1\n",
            "consumer.py": "from pkg.helpers import removed\n",
        },
    )
    problems = _scan(root)
    assert any("does not define 'removed'" in p and "module scope" in p for p in problems), problems


def test_a_removed_name_inside_a_function_is_caught_and_labelled(tmp_path):
    """The broken-default shape: the import waits for a branch, so import-time checks miss it."""
    root = _pkg(
        tmp_path,
        "pkg",
        {
            "__init__.py": "",
            "helpers.py": "def kept():\n    return 1\n",
            "consumer.py": "def fit(x=None):\n    if x is None:\n        from pkg.helpers import removed\n\n        return removed()\n    return x\n",
        },
    )
    problems = _scan(root)
    assert any("does not define 'removed'" in p and "inside a function" in p for p in problems), problems


def test_a_missing_module_is_caught(tmp_path):
    """`from pkg.nonexistent import X` -- the module itself is gone, not just the name."""
    root = _pkg(tmp_path, "pkg", {"__init__.py": "", "consumer.py": "from pkg.nonexistent import thing\n"})
    assert any("does not exist" in p for p in _scan(root)), _scan(root)


def test_a_relative_import_from_a_plain_module_resolves_to_its_package(tmp_path):
    """`from .sibling import X` inside pkg/mod.py means pkg.sibling, not pkg.mod.sibling.

    Getting this wrong reports every relative import in a tree as a missing module -- 3932 of them on the
    repository this was built against, which is indistinguishable from the scanner being useless.
    """
    root = _pkg(
        tmp_path,
        "pkg",
        {"__init__.py": "", "sibling.py": "def thing():\n    return 1\n", "mod.py": "from .sibling import thing\n"},
    )
    assert _scan(root) == []


def test_a_submodule_counts_as_a_name_of_its_package(tmp_path):
    """`from pkg.sub import leaf` is valid when pkg/sub/leaf.py exists, though __init__ binds no `leaf`."""
    root = _pkg(
        tmp_path,
        "pkg",
        {"__init__.py": "", "sub/__init__.py": "", "sub/leaf.py": "VALUE = 1\n", "consumer.py": "from pkg.sub import leaf\n"},
    )
    assert _scan(root) == []


def test_tuple_unpacking_binds_every_name(tmp_path):
    """`a, b = factory()` publishes both names; reading only bare-Name targets reports them undefined."""
    root = _pkg(
        tmp_path,
        "pkg",
        {
            "__init__.py": "",
            "registry.py": "def _factory():\n    return (1, 2)\n\n\n_alpha, _beta = _factory()\n",
            "consumer.py": "from pkg.registry import _alpha, _beta\n",
        },
    )
    assert _scan(root) == []


def test_a_dynamic_facade_is_not_judged(tmp_path):
    """A module that publishes names through `globals()[...]` cannot be resolved by parsing it."""
    root = _pkg(
        tmp_path,
        "pkg",
        {
            "__init__.py": "",
            "facade.py": "import sys\n\nfor _n in ('a', 'b'):\n    globals()[_n] = _n\n",
            "consumer.py": "from pkg.facade import a\n",
        },
    )
    assert _scan(root) == []


def test_a_conditional_definition_binds_its_name(tmp_path):
    """A version-guarded or ImportError-fallback definition is still a definition."""
    root = _pkg(
        tmp_path,
        "pkg",
        {
            "__init__.py": "",
            "compat.py": "import sys\n\nif sys.version_info >= (3, 11):\n    def thing():\n        return 1\nelse:\n    def thing():\n        return 2\n",
            "consumer.py": "from pkg.compat import thing\n",
        },
    )
    assert _scan(root) == []


def test_a_third_party_target_is_not_judged(tmp_path):
    """Only prefixes the caller declares resolvable are checked; absence elsewhere proves nothing."""
    root = _pkg(tmp_path, "pkg", {"__init__.py": "", "consumer.py": "from numpy.linalg import definitely_not_a_real_name\n"})
    assert _scan(root) == []


def test_an_implicit_namespace_package_is_importable(tmp_path):
    """A directory of modules with no __init__.py is importable since 3.3; absent is not missing."""
    root = _pkg(
        tmp_path,
        "pkg",
        {"__init__.py": "", "ns/leaf.py": "VALUE = 1\n", "consumer.py": "from pkg.ns import leaf\n"},
    )
    assert _scan(root) == []


def test_an_import_with_an_ImportError_fallback_is_not_a_finding(tmp_path):
    """An optional dependency or optional baseline snapshot handles its own absence."""
    root = _pkg(
        tmp_path,
        "pkg",
        {
            "__init__.py": "",
            "consumer.py": "try:\n    from pkg.absent import thing\nexcept ImportError:\n    thing = None\n",
        },
    )
    assert _scan(root) == []


def test_an_import_asserted_to_fail_is_not_a_finding(tmp_path):
    """`with pytest.raises(ImportError): from x import y` -- the absence IS the contract being pinned.

    Reporting this one would be actively wrong: the scanner would be demanding the repo break its own test.
    """
    root = _pkg(
        tmp_path,
        "pkg",
        {
            "__init__.py": "",
            "consumer.py": "import pytest\n\n\ndef test_gone():\n    with pytest.raises(ImportError):\n        from pkg.absent import thing\n",
        },
    )
    assert _scan(root) == []


def test_guard_detection_is_one_walk_not_one_per_import(tmp_path):
    """A guarded import is recognised from a single walk of the file, not a walk per import.

    _absence_is_expected walks the whole tree for ONE import, so asking it per import is quadratic: on a 400-import
    module that is 1.4 s against 3 ms. The two must agree exactly, or the scan would change its verdicts.
    """
    import ast

    from py_ci_shared.unresolved_imports import _absence_is_expected, _guarded_import_ids

    source = "try:\n    from pkg.a import x\nexcept ImportError:\n    x = None\n"
    source += "with pytest.raises(ImportError):\n    from pkg.b import y\n"
    source += "".join(f"from pkg.m{i} import n{i}\n" for i in range(20))
    tree = ast.parse(source)
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    guarded = _guarded_import_ids(tree)
    assert [id(n) in guarded for n in imports] == [_absence_is_expected(tree, n) for n in imports]
    assert sum(id(n) in guarded for n in imports) == 2


class TestAuditRegressions:
    def test_a_class_getattr_does_not_make_the_module_dynamic(self, tmp_path):
        root = _pkg(
            tmp_path,
            "pkg",
            {
                "__init__.py": "",
                "proxy.py": "class Lazy:\n    def __getattr__(self, name):\n        return name\n# mentions exec( and globals()[ in a comment\n",
                "consumer.py": "from pkg.proxy import Lazy, Gone\n",
            },
        )
        assert _scan(root) == [f"{(root / 'pkg' / 'consumer.py').as_posix()}:1: 'pkg.proxy' does not define 'Gone' (module scope)"]

    def test_a_module_getattr_or_import_time_globals_write_is_dynamic(self, tmp_path):
        root = _pkg(
            tmp_path,
            "pkg",
            {
                "__init__.py": "",
                "lazy.py": "def __getattr__(name):\n    return name\n",
                "reg.py": "globals().update({'a': 1})\n",
                "consumer.py": "from pkg.lazy import anything\nfrom pkg.reg import a\n",
            },
        )
        assert _scan(root) == []

    def test_a_prefix_is_matched_on_a_dotted_boundary(self, tmp_path):
        root = _pkg(tmp_path, "pkg", {"__init__.py": "", "consumer.py": "from pkg_other import X\nfrom pkg.missing import Y\n"})
        problems = _scan(root)
        assert len(problems) == 1 and "module 'pkg.missing' does not exist" in problems[0]

    @pytest.mark.parametrize(
        "source",
        [
            "with open(__file__) as item:\n    pass\n",
            "for item in range(2):\n    pass\n",
            "if (item := 3):\n    pass\n",
            "def setup():\n    global item\n    item = 1\n",
            "try:\n    pass\nexcept ValueError as item:\n    pass\n",
        ],
        ids=["with", "for", "walrus", "global", "except-as"],
    )
    def test_every_module_level_binding_counts(self, tmp_path, source):
        root = _pkg(tmp_path, "pkg", {"__init__.py": "", "m.py": source, "consumer.py": "from pkg.m import item\n"})
        assert _scan(root) == []

    @pytest.mark.skipif(sys.version_info < (3, 12), reason="`type X = ...` is 3.12 syntax")
    def test_a_type_alias_binds_its_name(self, tmp_path):
        root = _pkg(tmp_path, "pkg", {"__init__.py": "", "m.py": "type Alias = int\n", "consumer.py": "from pkg.m import Alias\n"})
        assert _scan(root) == []

    def test_a_local_inside_a_guarded_def_is_not_a_module_name(self, tmp_path):
        root = _pkg(
            tmp_path,
            "pkg",
            {
                "__init__.py": "",
                "m.py": "import sys\nif sys.version_info >= (3, 9):\n    def f():\n        local_only = 1\n        return local_only\n",
                "consumer.py": "from pkg.m import f, local_only\n",
            },
        )
        assert _scan(root) == [f"{(root / 'pkg' / 'consumer.py').as_posix()}:1: 'pkg.m' does not define 'local_only' (module scope)"]

    def test_every_missing_name_is_reported(self, tmp_path):
        root = _pkg(tmp_path, "pkg", {"__init__.py": "", "a.py": "C = 1\n", "consumer.py": "from pkg.a import A, B, C\n"})
        (problem,) = _scan(root)
        assert "'A', 'B'" in problem and "'C'" not in problem

    @pytest.mark.parametrize(
        "guard",
        [
            "with contextlib.suppress(ImportError):\n    from pkg.absent import x\n",
            "with suppress(ModuleNotFoundError):\n    from pkg.absent import x\n",
            "try:\n    from pkg.absent import x\nexcept (ImportError, AttributeError):\n    x = None\n",
            "try:\n    from pkg.absent import x\nexcept BaseException:\n    x = None\n",
            "with pytest.raises((ImportError, AttributeError)):\n    from pkg.absent import x\n",
        ],
        ids=["suppress", "suppress-bare", "tuple-handler", "base-exception", "tuple-raises"],
    )
    def test_every_guard_shape_is_recognised(self, tmp_path, guard):
        root = _pkg(tmp_path, "pkg", {"__init__.py": "", "consumer.py": "import contextlib\nfrom contextlib import suppress\nimport pytest\n" + guard})
        assert _scan(root) == []

    def test_an_unguarded_twin_is_still_reported(self, tmp_path):
        root = _pkg(tmp_path, "pkg", {"__init__.py": "", "consumer.py": "with open('x') as f:\n    from pkg.absent import x\n"})
        assert len(_scan(root)) == 1

    def test_bom_and_unparsable_files(self, tmp_path):
        root = _pkg(tmp_path, "pkg", {"__init__.py": "", "consumer.py": "from pkg.bom import thing\n", "broken.py": "def (:\n"})
        (root / "pkg" / "bom.py").write_bytes(b"\xef\xbb\xbfthing = 1\n")
        problems = _scan(root)
        assert len(problems) == 1 and "broken.py:1: unparsable" in problems[0]


class TestStarImportsAreResolved:
    """A facade built on ``from .core import *`` used to mark the whole package unresolvable, so a name it never carried
    (mlframe: ``from mlframe.metrics import show_plots_unless_agg``, imported by training code, absent from metrics) passed."""

    FACADE: ClassVar[dict[str, str]] = {
        "__init__.py": "",
        "core.py": "from .parts import *\n\ndef fast():\n    return 1\n\ndef _private():\n    return 2\n",
        "parts.py": "def part():\n    return 3\n",
        "facade.py": "from pkg.core import *\n",
    }

    def test_a_name_the_star_chain_does_not_provide_is_caught(self, tmp_path):
        root = _pkg(tmp_path, "pkg", {**self.FACADE, "user.py": "from pkg.facade import missing_name\n"})
        problems = _scan(root)
        assert any("does not define 'missing_name'" in p for p in problems), problems

    def test_names_provided_through_a_two_link_chain_resolve(self, tmp_path):
        root = _pkg(tmp_path, "pkg", {**self.FACADE, "user.py": "from pkg.facade import fast, part\n"})
        assert _scan(root) == []

    def test_a_private_name_is_not_republished_by_a_star(self, tmp_path):
        root = _pkg(tmp_path, "pkg", {**self.FACADE, "user.py": "from pkg.facade import _private\n"})
        assert any("does not define '_private'" in p for p in _scan(root)), _scan(root)

    def test_a_literal_dunder_all_decides_what_a_star_exports(self, tmp_path):
        files = {
            "__init__.py": "",
            "core.py": "__all__ = ['listed']\n\ndef listed():\n    return 1\n\ndef unlisted():\n    return 2\n",
            "facade.py": "from pkg.core import *\n",
            "ok.py": "from pkg.facade import listed\n",
            "bad.py": "from pkg.facade import unlisted\n",
        }
        problems = _scan(_pkg(tmp_path, "pkg", files))
        assert len(problems) == 1 and "bad.py" in problems[0] and "'unlisted'" in problems[0], problems

    def test_a_star_from_outside_the_parsed_tree_stays_unjudged(self, tmp_path):
        root = _pkg(tmp_path, "pkg", {"__init__.py": "", "facade.py": "from numpy import *\n", "user.py": "from pkg.facade import anything_numpy_has\n"})
        assert _scan(root) == []

    def test_a_dynamic_star_source_stays_unjudged(self, tmp_path):
        files = {
            "__init__.py": "",
            "core.py": "def __getattr__(name):\n    return 1\n",
            "facade.py": "from pkg.core import *\n",
            "user.py": "from pkg.facade import whatever\n",
        }
        assert _scan(_pkg(tmp_path, "pkg", files)) == []


def test_a_second_index_does_not_inherit_the_first_indexs_submodules(tmp_path):
    """N-3: the memoised name set of an unchanged __init__ was mutated in place, so a later index saw a deleted submodule."""
    _pkg(tmp_path, "pkg", {"__init__.py": "X = 1\n", "sub.py": "Y = 2\n"})
    (tmp_path / "user.py").write_text("from pkg import sub\n", encoding="utf-8")
    assert _scan(tmp_path) == []

    (tmp_path / "pkg" / "sub.py").unlink()

    assert [line for line in _scan(tmp_path) if "'sub'" in line]


def test_a_file_is_resolved_once_per_process_not_once_per_scan(tmp_path, monkeypatch):
    """ModuleIndex._dotted resolves each file it names; the second scan of the same tree answers from the memo."""
    import pathlib

    root = _pkg(tmp_path, "pkg", {"__init__.py": "", "a.py": "X = 1\n", "b.py": "from pkg.a import X\n", "c.py": "from pkg import b\n"})
    assert _scan(root) == []
    calls: "list[object]" = []
    real = pathlib.Path.resolve

    def counting(self, *args, **kwargs):
        calls.append(self)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "resolve", counting)
    assert _scan(root) == []
    assert len(calls) <= 3  # the roots of the new ModuleIndex; no file is resolved again


def test_the_module_scope_nodes_are_collected_once_per_tree(tmp_path, monkeypatch):
    """The dynamic-module test, the star-import sources and the bound names of a module each walked its module scope again."""
    import ast

    from py_ci_shared import unresolved_imports as module

    tree = ast.parse("from os import *\nimport sys\nX = 1\nif X:\n    Y = 2\n\n\ndef f(a=X):\n    return a\n")
    calls: list[int] = []
    real = module._module_level_nodes
    monkeypatch.setattr(module, "_module_level_nodes", lambda body: calls.append(1) or real(body))
    assert module._is_dynamic_module(tree) is False
    assert module._star_import_sources(tree, "pkg.mod", is_package=False) == ["os"]
    assert {"X", "Y", "f", "sys"} <= module._bound_names(tree)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "consumer",
    [
        "from pytest import raises as fails\nwith fails(ImportError):\n    from pkg.absent import thing\n",
        "import pytest\nwith pytest.raises(expected_exception=ImportError):\n    from pkg.absent import thing\n",
        "import unittest\nclass T(unittest.TestCase):\n  def test(self):\n    with self.assertRaises(ImportError):\n      from pkg.absent import thing\n",
        "from contextlib import suppress as ignoring\nwith ignoring(ImportError):\n    from pkg.absent import thing\n",
    ],
)
def test_a_failure_is_expected_in_every_spelling(tmp_path, consumer):
    root = _pkg(tmp_path, "pkg", {"__init__.py": "", "consumer.py": consumer})
    assert _scan(root) == []
    (root / "pkg" / "consumer.py").write_text(consumer.replace("ImportError", "ValueError"), encoding="utf-8")
    assert len(_scan(root)) == 1


@pytest.mark.parametrize(
    "facade",
    [
        "__getattr__, __dir__, __all__ = attach(__name__)\n",
        "from ._lazy import __getattr__\n",
        "import sys\nsys.modules[__name__] = make()\n",
        "globals().setdefault('a', 1)\n",
    ],
)
def test_a_module_that_gets_its_names_at_run_time_is_not_judged(tmp_path, facade):
    files = {"__init__.py": "", "_lazy.py": "def __getattr__(name): ...\n", "facade.py": facade, "consumer.py": "from pkg.facade import a\n"}
    assert _scan(_pkg(tmp_path, "pkg", files)) == []
