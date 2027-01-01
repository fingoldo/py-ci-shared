"""Tests for py_ci_shared.unresolved_module_attributes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Union

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.unresolved_module_attributes import (
    assert_no_unresolved_module_attributes,
    find_unresolved_module_attributes,
    scan_module_attributes,
)

BOM = b"\xef\xbb\xbf"


def _corpus(tmp_path: Path, files: "dict[str, Union[bytes, str]]") -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return tmp_path


def _report(tmp_path: Path, files: "dict[str, Union[bytes, str]]", **kw):
    root = _corpus(tmp_path, files)
    return scan_module_attributes(root, use_git=False, **kw)


def _hits(tmp_path: Path, files: "dict[str, Union[bytes, str]]", **kw) -> "list[str]":
    return [f"{f.path}:{f.line}:{f.message.split(':')[0]}" for f in _report(tmp_path, files, **kw).findings]


HELPERS = "def present():\n    return 1\n\nVALUE = 2\n"


def test_reports_the_seeded_violation(tmp_path):
    report = _report(tmp_path, {"helpers.py": HELPERS, "user.py": "import helpers\n\n\ndef run():\n    return helpers.removed_name()\n"})
    assert [(f.path, f.line, f.rule) for f in report.findings] == [("user.py", 5, "unresolved-module-attributes")]
    assert report.findings[0].message == "'helpers.removed_name': module 'helpers' (helpers.py) does not define 'removed_name'"
    assert report.checked_reads == 1


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    assert _hits(tmp_path, {"helpers.py": HELPERS, "user.py": "import helpers\n\n\ndef run():\n    return helpers.present() + helpers.VALUE\n"}) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    plain = _hits(tmp_path / "a", {"helpers.py": HELPERS, "user.py": "import helpers\nhelpers.gone\n"})
    bom = _hits(tmp_path / "b", {"helpers.py": BOM + HELPERS.encode(), "user.py": BOM + b"import helpers\nhelpers.gone\n"})
    assert plain == bom == ["user.py:2:'helpers.gone'"]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"helpers.py": HELPERS, "broken.py": "def broken(:\n", "user.py": "import helpers\nhelpers.gone\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        find_unresolved_module_attributes(root, use_git=False)
    assert len(find_unresolved_module_attributes(root, use_git=False, allow_unparsed=True)) == 1


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_unresolved_module_attributes(tmp_path, use_git=False)
    root = _corpus(tmp_path / "one", {"a.py": "x = 1\n"})
    with pytest.raises(EmptyScanError):
        find_unresolved_module_attributes(root, use_git=False, min_files=2)


# ---------------------------------------------------------------- what counts as a defined name


@pytest.mark.parametrize(
    "body",
    [
        "def NAME(): pass",
        "async def NAME(): pass",
        "class NAME: pass",
        "NAME = 1",
        "NAME: int = 1",
        "NAME: int",
        "OTHER = 0\nNAME = 1\nNAME += 1",
        "NAME, OTHER = 1, 2",
        "[OTHER, (NAME, *REST)] = 1, (2, 3)",
        "import NAME",
        "import os.path as NAME",
        "from os import path as NAME",
        "import json\nNAME = json",
        "if True:\n    NAME = 1",
        "try:\n    NAME = 1\nexcept ImportError:\n    NAME = None",
        "for NAME in range(3):\n    pass",
        "with open(__file__) as NAME:\n    pass",
        "while False:\n    NAME = 1",
        "if (NAME := 3):\n    pass",
        "__all__ = ['NAME']",
        "def f():\n    global NAME\n    NAME = 1",
    ],
)
def test_every_module_level_binding_shape_defines_the_name(tmp_path, body):
    files = {"target.py": body + "\n", "user.py": "import target\ntarget.NAME\n"}
    assert _hits(tmp_path, files) == []


@pytest.mark.parametrize(
    "body",
    [
        "def f():\n    NAME = 1",
        "class C:\n    NAME = 1",
        "def f(NAME):\n    pass",
        "# NAME = 1",
        "x = 'NAME'",
        "if True:\n    def f():\n        NAME = 1",
    ],
)
def test_a_local_or_class_attribute_does_not_define_a_module_name(tmp_path, body):
    files = {"target.py": body + "\n", "user.py": "import target\ntarget.NAME\n"}
    assert _hits(tmp_path, files) == ["user.py:2:'target.NAME'"]


def test_star_import_from_a_resolvable_module_defines_its_public_names_or_its_all(tmp_path):
    files = {
        "base.py": "PUBLIC = 1\n_private = 2\n",
        "limited.py": "A = 1\nB = 2\n__all__ = ['A']\n",
        "target.py": "from base import *\nfrom limited import *\n",
        "user.py": "import target\ntarget.PUBLIC\ntarget.A\ntarget._private\ntarget.B\n",
    }
    assert _hits(tmp_path, files) == ["user.py:4:'target._private'", "user.py:5:'target.B'"]


def test_a_package_defines_its_submodules(tmp_path):
    files = {"pkg/__init__.py": "X = 1\n", "pkg/sub.py": "Y = 1\n", "pkg/inner/__init__.py": "", "user.py": "import pkg\npkg.sub\npkg.inner\npkg.X\npkg.nope\n"}
    assert _hits(tmp_path, files) == ["user.py:5:'pkg.nope'"]


# ---------------------------------------------------------------- import forms


def test_dotted_import_binds_the_top_package_and_as_binds_the_leaf(tmp_path):
    files = {
        "pkg/__init__.py": "TOP = 1\n",
        "pkg/leaf.py": "LEAF = 1\n",
        "user.py": "import pkg.leaf\nimport pkg.leaf as lf\npkg.TOP\npkg.leaf\npkg.missing_top\nlf.LEAF\nlf.missing_leaf\n",
    }
    assert _hits(tmp_path, files) == ["user.py:5:'pkg.missing_top'", "user.py:7:'lf.missing_leaf'"]


def test_from_package_import_submodule_is_an_alias_with_or_without_as(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/sub.py": "S = 1\n",
        "user.py": "from pkg import sub\nfrom pkg import sub as other\nsub.S\nsub.gone\nother.gone2\n",
    }
    assert _hits(tmp_path, files) == ["user.py:4:'sub.gone'", "user.py:5:'other.gone2'"]


def test_from_package_import_a_name_is_not_a_module_alias(tmp_path):
    # `from pkg import sub` yields the name pkg binds, so the same-named file is not what `sub` is.
    files = {
        "pkg/__init__.py": "from pkg.impl import sub\n",
        "pkg/impl.py": "def sub():\n    pass\n",
        "pkg/sub.py": "S = 1\n",
        "user.py": "from pkg import sub\nsub.anything\n",
    }
    assert _hits(tmp_path, files) == []


def test_a_function_scope_import_is_checked_and_does_not_leak_to_the_module(tmp_path):
    files = {
        "helpers.py": HELPERS,
        "user.py": "def f():\n    import helpers\n    return helpers.gone\n\n\ndef g(helpers):\n    return helpers.gone\n\n\nhelpers_other = 1\n",
    }
    assert _hits(tmp_path, files) == ["user.py:3:'helpers.gone'"]


def test_a_nested_function_sees_the_enclosing_alias_but_a_class_body_does_not_leak(tmp_path):
    files = {
        "helpers.py": HELPERS,
        "user.py": "import helpers\n\n\ndef outer():\n    def inner():\n        return helpers.gone\n    return inner\n\n\nclass K:\n    helpers = object()\n    def m(self):\n        return helpers.gone2\n",
    }
    assert _hits(tmp_path, files) == ["user.py:6:'helpers.gone'", "user.py:13:'helpers.gone2'"]


def test_relative_from_import_of_a_sibling_module(tmp_path):
    files = {"pkg/__init__.py": "", "pkg/sib.py": "OK = 1\n", "pkg/user.py": "from . import sib\nsib.OK\nsib.gone\n"}
    assert _hits(tmp_path, files) == ["pkg/user.py:3:'sib.gone'"]


def test_a_non_first_party_module_is_not_judged_and_is_counted(tmp_path):
    report = _report(tmp_path, {"user.py": "import os\nimport numpy as np\nos.no_such_thing\nnp.whatever\n"})
    assert report.findings == [] and report.external_reads == 2 and report.checked_reads == 0


# ---------------------------------------------------------------- resolve_roots


def test_resolve_roots_find_a_sibling_package_the_tests_reach_through_sys_path(tmp_path):
    files = {
        "scrapers/queries.py": "Q = 1\n",
        "app/tests/test_x.py": "import sys\nimport queries\n\n\ndef test():\n    assert queries.Q_GONE\n",
    }
    root = _corpus(tmp_path, files)
    assert find_unresolved_module_attributes(root / "app", use_git=False) == []
    found = find_unresolved_module_attributes(root / "app", use_git=False, resolve_roots=[root / "scrapers"])
    assert [(f.path, f.line) for f in found] == [("tests/test_x.py", 6)]
    assert "queries.py" in found[0].message


def test_a_missing_resolve_root_is_an_error_not_a_silent_pass(tmp_path):
    root = _corpus(tmp_path, {"a.py": "x = 1\n"})
    with pytest.raises(FileNotFoundError, match="nope"):
        find_unresolved_module_attributes(root, use_git=False, resolve_roots=[tmp_path / "nope"])


def test_a_bare_name_found_in_several_directories_is_defined_when_any_defines_it(tmp_path):
    files = {"one/config.py": "A = 1\n", "two/config.py": "B = 1\n", "scan/t.py": "import config\nconfig.A\nconfig.B\nconfig.C\n"}
    root = _corpus(tmp_path, files)
    found = find_unresolved_module_attributes(root / "scan", use_git=False, resolve_roots=[root / "one", root / "two"])
    assert [f.line for f in found] == [4]


def test_several_scan_roots_are_all_scanned(tmp_path):
    root = _corpus(tmp_path, {"a/m.py": "X = 1\n", "b/t.py": "import m\nm.gone\n"})
    found = find_unresolved_module_attributes([root / "a", root / "b"], use_git=False, resolve_roots=[root / "a"])
    assert [f.path for f in found] == ["t.py"]


# ---------------------------------------------------------------- skipped, never silently passed


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("def __getattr__(name):\n    return name\n", "dynamic"),
        ("globals()['made'] = 1\n", "dynamic"),
        ("globals().update(made=1)\n", "dynamic"),
        ("exec('made = 1')\n", "dynamic"),
        ("import sys\nsetattr(sys.modules[__name__], 'made', 1)\n", "dynamic"),
        ("import sys\n\n\nclass _M(type(sys)):\n    pass\n\n\nsys.modules[__name__].__class__ = _M\n", "dynamic"),
        ("from not_a_real_module_xyz import *\n", "unresolvable"),
        ("def broken(:\n", "cannot be parsed"),
    ],
)
def test_a_module_whose_names_cannot_be_known_is_skipped_and_reported(tmp_path, body, reason):
    report = _report(tmp_path, {"target.py": body, "user.py": "import target\ntarget.made\n"}, allow_unparsed=True)
    assert report.findings == []
    assert [(s.path, s.line, s.alias, s.module) for s in report.skipped] == [("user.py", 2, "target", "target")]
    assert reason in report.skipped[0].reason


def test_a_star_import_of_a_dynamic_module_makes_the_importer_unjudgeable(tmp_path):
    files = {"lazy.py": "def __getattr__(n):\n    return n\n", "target.py": "from lazy import *\n", "user.py": "import target\ntarget.x\n"}
    report = _report(tmp_path, files)
    assert report.findings == [] and len(report.skipped) == 1


def test_a_namespace_package_is_skipped_and_reported(tmp_path):
    report = _report(tmp_path, {"ns/a.py": "X = 1\n", "user.py": "import ns\nns.a\n"})
    assert report.findings == [] and "namespace" in report.skipped[0].reason


def test_an_alias_bound_twice_in_one_scope_is_skipped_and_reported(tmp_path):
    files = {
        "helpers.py": HELPERS,
        "user.py": "try:\n    import helpers\nexcept ImportError:\n    helpers = None\nhelpers.gone\n",
    }
    report = _report(tmp_path, files)
    assert report.findings == [] and [s.reason for s in report.skipped] == ["alias rebound in the same scope"]


def test_two_different_modules_under_one_alias_name_are_skipped(tmp_path):
    files = {
        "a.py": "X = 1\n",
        "b.py": "Y = 1\n",
        "user.py": "def f(flag):\n    if flag:\n        import a as m\n    else:\n        import b as m\n    return m.X\n",
    }
    report = _report(tmp_path, files)
    assert report.findings == [] and len(report.skipped) == 1


def test_a_clean_module_is_not_recorded_as_skipped(tmp_path):
    report = _report(tmp_path, {"helpers.py": HELPERS, "user.py": "import helpers\nhelpers.present\n"})
    assert report.skipped == [] and report.checked_reads == 1


def test_an_alias_with_no_reads_is_not_recorded_as_skipped(tmp_path):
    report = _report(tmp_path, {"target.py": "def __getattr__(n):\n    return n\n", "user.py": "import target\n"})
    assert report.skipped == []


# ---------------------------------------------------------------- exemptions


def test_hasattr_guards_the_name_in_the_alias_scope_only(tmp_path):
    files = {
        "helpers.py": HELPERS,
        "user.py": (
            "import helpers\n\n\n"
            "def guarded():\n    if hasattr(helpers, 'maybe'):\n        return helpers.maybe\n\n\n"
            "def other():\n    return helpers.maybe\n"
        ),
    }
    # the module-scope alias is judged against hasattr calls anywhere in its scope subtree, which includes `guarded`
    assert _hits(tmp_path, files) == []
    files2 = {
        "helpers.py": HELPERS,
        "user.py": "def guarded():\n    import helpers\n    return hasattr(helpers, 'maybe') and helpers.maybe\n\n\ndef other():\n    import helpers\n    return helpers.maybe\n",
    }
    assert _hits(tmp_path / "second", files2) == ["user.py:8:'helpers.maybe'"]


def test_getattr_with_a_default_is_not_a_read_and_dunders_are_ignored(tmp_path):
    files = {"helpers.py": HELPERS, "user.py": "import helpers\ngetattr(helpers, 'maybe', None)\nhelpers.__version__\nhelpers.__file__\n"}
    report = _report(tmp_path, files)
    assert report.findings == [] and report.checked_reads == 0


def test_a_name_given_to_the_module_in_the_same_file_is_not_reported(tmp_path):
    files = {
        "helpers.py": HELPERS,
        "user.py": (
            "import helpers\nhelpers.assigned = 1\nsetattr(helpers, 'set_by_call', 2)\n"
            "def t(monkeypatch):\n    monkeypatch.setattr(helpers, 'patched', 3, raising=False)\n"
            "x = helpers.assigned, helpers.set_by_call, helpers.patched, helpers.never_given\n"
        ),
    }
    assert _hits(tmp_path, files) == ["user.py:6:'helpers.never_given'"]


def test_a_store_or_delete_is_not_a_read(tmp_path):
    files = {"helpers.py": HELPERS, "user.py": "import helpers\nhelpers.fresh = 1\ndel helpers.other\n"}
    assert _report(tmp_path, files).checked_reads == 0


def test_a_read_under_except_attribute_error_or_pytest_raises_is_deliberate(tmp_path):
    files = {
        "helpers.py": HELPERS,
        "user.py": (
            "import helpers\nimport pytest\n\n\n"
            "def a():\n    try:\n        return helpers.gone\n    except AttributeError:\n        return None\n\n\n"
            "def b():\n    with pytest.raises(AttributeError):\n        helpers.gone\n\n\n"
            "def c():\n    try:\n        return helpers.gone\n    except KeyError:\n        return None\n"
        ),
    }
    assert _hits(tmp_path, files) == ["user.py:19:'helpers.gone'"]


def test_a_comprehension_variable_shadowing_the_alias_is_not_the_module(tmp_path):
    files = {"helpers.py": HELPERS, "user.py": "import helpers\nrows = [helpers.gone for helpers in [object()]]\nbad = [helpers.gone2 for _ in range(2)]\n"}
    assert _hits(tmp_path, files) == ["user.py:3:'helpers.gone2'"]


def test_only_the_first_level_of_a_chain_is_checked(tmp_path):
    files = {"helpers.py": HELPERS, "user.py": "import helpers\nhelpers.VALUE.anything.at_all\nhelpers.present().x\nhelpers.gone.deeper\n"}
    assert _hits(tmp_path, files) == ["user.py:4:'helpers.gone'"]


# ---------------------------------------------------------------- the assert entry and its baseline


def test_the_assert_entry_lists_every_finding_and_hands_back_the_skipped(tmp_path):
    root = _corpus(
        tmp_path,
        {"helpers.py": HELPERS, "lazy.py": "def __getattr__(n):\n    return n\n", "user.py": "import helpers\nimport lazy\nhelpers.a\nhelpers.b\nlazy.c\n"},
    )
    skipped: list = []
    with pytest.raises(AssertionError) as info:
        assert_no_unresolved_module_attributes(root, use_git=False, skipped_report=skipped)
    text = str(info.value)
    assert "2 unresolved-module-attributes finding(s)" in text and "user.py:3" in text and "user.py:4" in text
    assert [s.alias for s in skipped] == ["lazy"]


def test_a_baseline_accepts_known_findings_and_rejects_new_ones(tmp_path):
    root = _corpus(tmp_path / "c", {"helpers.py": HELPERS, "user.py": "import helpers\nhelpers.old\n"})
    baseline = tmp_path / "baseline.json"
    with pytest.raises(pytest.skip.Exception):  # a refresh run skips by design after writing the file
        assert_no_unresolved_module_attributes(root, use_git=False, baseline_path=baseline, refresh=True, grow=True)
    data = json.loads(baseline.read_text(encoding="utf-8"))
    for key, entry in data["entries"].items():
        entry["note"] = (
            f"{key} is seeded by tests/test_unresolved_module_attributes.py::test_a_baseline_accepts_known_findings_and_rejects_new_ones "
            "to exercise the baseline accept branch of the gate, and is not a defect in repo code."
        )
    baseline.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    assert_no_unresolved_module_attributes(root, use_git=False, baseline_path=baseline)
    (root / "user.py").write_text("import helpers\nhelpers.old\nhelpers.fresh\n", encoding="utf-8")
    with pytest.raises(pytest.fail.Exception):
        assert_no_unresolved_module_attributes(root, use_git=False, baseline_path=baseline)


def test_a_package_module_does_not_shadow_a_stdlib_name(tmp_path):
    # ``import io`` inside a package is the stdlib module, never the package's own ``io.py`` sibling.
    files = {"pkg/__init__.py": "", "pkg/io.py": "def fake():\n    return 1\n", "pkg/user.py": "import io\n\n\ndef run():\n    return io.BytesIO\n"}
    assert _hits(tmp_path, files) == []


def test_a_bare_name_does_not_match_a_differently_cased_directory(tmp_path):
    # On a case-folding filesystem ``mrmr`` must not be found for a bare name spelled ``MRMR``.
    files = {"mrmr/__init__.py": "VALUE = 1\n", "user.py": "import MRMR as MRMRX\n\n\ndef run():\n    return MRMRX.VALUE\n"}
    assert _hits(tmp_path, files) == []


def test_a_bare_module_name_resolves_to_the_importers_own_package_first(tmp_path):
    """Two sibling projects each ship a db.py; app.py reads ONLY_B, which is missing from its own db.py."""
    hits = _hits(
        tmp_path,
        {
            "proj_a/db.py": "ONLY_A = 1\n",
            "proj_b/db.py": "ONLY_B = 2\n",
            "proj_a/app.py": "import db\n\n\ndef run():\n    return db.ONLY_B\n",
        },
        resolve_roots=[tmp_path / "proj_b"],
    )
    assert hits == ["proj_a/app.py:5:'db.ONLY_B'"]


def test_the_init_file_of_a_directory_is_looked_for_once_per_scan(tmp_path, monkeypatch):
    """Every file of a package asked the file system for ``__init__.py`` of its directory and each ancestor: 32 percent of the gate's time was path resolution on autopsia."""
    from pathlib import Path

    from py_ci_shared.unresolved_module_attributes import scan_module_attributes

    package = tmp_path / "pkg" / "sub"
    package.mkdir(parents=True)
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (package / "__init__.py").write_text("", encoding="utf-8")
    for index in range(6):
        (package / f"m{index}.py").write_text("import os\n\nx = os.sep\n", encoding="utf-8")
    asked: list[str] = []
    real = Path.is_file

    def counting(self, *args, **kwargs):
        if self.name == "__init__.py" and tmp_path in self.parents:  # the interpreter looks for packages of its own too
            asked.append(str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", counting)
    assert scan_module_attributes(tmp_path / "pkg", min_files=1).findings == []
    assert len(asked) <= 8, asked


# ---------------------------------------------------------------- where a scanned module is found


@pytest.mark.parametrize("statement", ["from pkg import helpers", "import pkg.helpers as helpers", "import pkg.helpers\nhelpers = pkg"])
@pytest.mark.parametrize(
    ("package", "roots"), [("pkg", ["pkg", "tests"]), ("src/pkg", ["src/pkg", "tests"]), ("src/pkg", ["."]), ("src/pkg", ["src", "tests"])]
)
def test_a_test_folder_beside_a_package_is_compared_with_it(tmp_path, statement, package, roots):
    """The folder above a root that is a package was searched for the files of that package only: with the roots ``[package, tests]`` each read in ``tests/``
    counted as one on a foreign module."""
    lines = statement.count("\n") + 1
    user = f"{statement}\nassert {'pkg.helpers.VALUE' if lines > 1 else 'helpers.VALUE'}\nassert {'pkg' if lines > 1 else 'helpers'}.gone\n"
    _corpus(tmp_path, {f"{package}/__init__.py": "", f"{package}/helpers.py": HELPERS, "tests/test_a.py": user})
    report = scan_module_attributes([tmp_path / root for root in roots], use_git=False)
    assert [(Path(f.path).name, f.line) for f in report.findings] == [("test_a.py", lines + 2)]
    assert (report.checked_reads, report.external_reads, report.skipped) == (2, 0, [])


def test_a_scanned_module_in_a_folder_that_is_not_searched_is_skipped_and_reported(tmp_path):
    files = {"tools/db.py": "KEPT = 1\n", "tests/test_a.py": "import db\nimport numpy\n\nassert db.gone\nassert numpy.gone\n"}
    report = _report(tmp_path, files)
    assert report.findings == [] and report.external_reads == 1
    assert [(s.path, s.line, s.alias) for s in report.skipped] == [("tests/test_a.py", 4, "db")]
    assert "below the folder 'tools'" in report.skipped[0].reason and "resolve_roots" in report.skipped[0].reason
    assert _hits(tmp_path, files, resolve_roots=[tmp_path / "tools"]) == ["tests/test_a.py:4:'db.gone'"]


def test_an_object_of_a_scanned_module_is_no_module(tmp_path):
    files = {"pkg/__init__.py": "", "pkg/mod.py": "def func():\n    pass\n", "tests/test_a.py": "from pkg.mod import func\nfunc.calls\n"}
    report = _report(tmp_path, files)
    assert (report.findings, report.skipped, report.external_reads) == ([], [], 1)


def test_a_root_that_is_a_package_does_not_shadow_the_standard_library(tmp_path):
    user = "import io\n\n\ndef run():\n    return io.BytesIO\n"
    root = _corpus(tmp_path, {"pkg/__init__.py": "", "pkg/io.py": "FAKE = 1\n", "pkg/user.py": user, "tests/test_a.py": user})
    assert scan_module_attributes([root / "pkg", root / "tests"], use_git=False).findings == []


@pytest.mark.parametrize(
    "init",
    [
        "from . import helpers\n",
        "from . import helpers as helpers, other\n",
        "from pkg import helpers\n",
        "import pkg.helpers as helpers\n",
        "__all__ = ['helpers']\n",
        "from . import helpers\n\n__all__ = ['helpers']\n",
        "from .helpers import VALUE\n",
    ],
)
def test_a_submodule_stays_a_module_when_its_package_imports_it(tmp_path, init):
    """The package binds the name, so the reads were taken for reads on an object of the package, and counted as external."""
    files = {"pkg/__init__.py": init, "pkg/other.py": "", "pkg/helpers.py": HELPERS, "pkg/user.py": "from . import helpers\nhelpers.VALUE\nhelpers.gone\n"}
    report = _report(tmp_path, files)
    assert [f.message for f in report.findings] == ["'helpers.gone': module '.helpers' (pkg/helpers.py) does not define 'gone'"]
    assert (report.external_reads, report.skipped) == (0, [])


@pytest.mark.parametrize(
    "init",
    [
        "from .impl import helpers\n",
        "from .impl import *\n",
        "def helpers():\n    pass\n",
        "try:\n    from . import helpers\nexcept ImportError:\n    helpers = None\n",
        "__all__ = ['helpers']\n\n\ndef load():\n    global helpers\n    helpers = 1\n",
    ],
)
def test_a_name_that_a_package_binds_beside_a_submodule_is_skipped_and_reported(tmp_path, init):
    files = {
        "pkg/__init__.py": init,
        "pkg/impl.py": "def helpers():\n    pass\n",
        "pkg/helpers.py": HELPERS,
        "pkg/user.py": "from . import helpers\nhelpers.gone\n",
    }
    report = _report(tmp_path, files)
    assert (report.findings, report.external_reads) == ([], 0)
    assert [(s.alias, s.reason) for s in report.skipped] == [("helpers", "its package binds that name to something else, beside the module helpers.py")]


# ---------------------------------------------------------------- annotations and defaults


@pytest.mark.parametrize(
    "definition",
    [
        "def f(x: helpers.gone):\n    pass",
        "def f(x) -> helpers.gone:\n    pass",
        "def f(x: 'list[int]', y: list[helpers.gone] = []):\n    pass",
        "def f(x: helpers.gone, /, y=1):\n    pass",
        "def f(*args: helpers.gone):\n    pass",
        "def f(**kwargs: helpers.gone):\n    pass",
        "def f(*, x: helpers.gone):\n    pass",
        "async def f(x: helpers.gone):\n    pass",
        "class C:\n    def f(self, x: helpers.gone):\n        pass",
        "f = lambda *, x=helpers.gone: x",
    ],
)
def test_the_annotations_and_defaults_of_a_function_are_read(tmp_path, definition):
    """An annotation runs when the module is imported (up to Python 3.13), so a missing name ends the import."""
    files = {"helpers.py": HELPERS, "user.py": f"import helpers\n{definition}\n"}
    assert [hit.rpartition(":")[2] for hit in _hits(tmp_path, files)] == ["'helpers.gone'"]
    assert _hits(tmp_path, {**files, "user.py": files["user.py"].replace("helpers.gone", "helpers.VALUE")}) == []


# ---------------------------------------------------------------- what is there, or missing, on purpose

_CASE = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test(self):\n"


@pytest.mark.parametrize(
    "expected",
    [
        "from pytest import raises\nwith raises(AttributeError):\n    helpers.new",
        "from pytest import raises as fails\nwith fails(AttributeError):\n    helpers.new",
        "import pytest\nwith pytest.raises(expected_exception=AttributeError):\n    helpers.new",
        "import pytest\nwith pytest.raises((KeyError, AttributeError), match='new'):\n    helpers.new",
        "import pytest\npytest.raises(AttributeError, lambda: helpers.new)",
        _CASE + "        with self.assertRaises(AttributeError):\n            helpers.new",
        _CASE + "        with self.assertRaisesRegex(AttributeError, 'new'):\n            helpers.new",
        _CASE + "        self.assertRaises(AttributeError, lambda: helpers.new)",
        "import contextlib\nwith contextlib.suppress(AttributeError):\n    helpers.new",
        "from contextlib import suppress\nwith suppress(KeyError, AttributeError):\n    helpers.new",
    ],
)
def test_a_read_that_is_expected_to_fail_is_deliberate(tmp_path, expected):
    files = {"helpers.py": HELPERS, "user.py": f"import helpers\n{expected}\n"}
    assert _hits(tmp_path, files) == []
    assert len(_hits(tmp_path, {**files, "user.py": files["user.py"].replace("AttributeError", "ValueError")})) == 1


@pytest.mark.parametrize(
    "question",
    [
        "hasattr(helpers, 'new')",
        "'new' in dir(helpers)",
        "'new' not in dir(helpers)",
        "'new' in vars(helpers)",
        "'new' in helpers.__dict__",
        "hasattr(helpers, NAME)",
    ],
)
def test_a_name_that_the_file_asks_for_is_not_reported(tmp_path, question):
    files = {"helpers.py": HELPERS, "user.py": f"import helpers\nNAME = 'new'\nif {question}:\n    helpers.new\n"}
    assert _hits(tmp_path, files) == []
    assert _hits(tmp_path, {**files, "user.py": files["user.py"].replace("'new'", "'old'")}) == ["user.py:4:'helpers.new'"]


@pytest.mark.parametrize(
    "gift",
    [
        "def test(monkeypatch):\n    monkeypatch.setattr('pkg.helpers.new', 1, raising=False)",
        "def test(monkeypatch):\n    monkeypatch.setattr(target=helpers, name='new', value=1, raising=False)",
        "WHERE = 'pkg.helpers'\n\n\ndef test(monkeypatch):\n    monkeypatch.setattr(f'{WHERE}.new', 1, raising=False)",
        "def test(mocker):\n    mocker.patch('pkg.helpers.new', create=True)",
        "from unittest.mock import patch\nwith patch('pkg.helpers.new', create=True):\n    pass",
        "from unittest.mock import patch\n\n\n@patch('pkg.helpers.new', create=True)\ndef test(fake):\n    pass",
        "from unittest import mock\nmock.patch.object(target=helpers, attribute='new', create=True).start()",
        "from unittest import mock\nmock.patch.multiple(helpers, new=1, create=True).start()",
        "from unittest import mock\nmock.patch.multiple('pkg.helpers', new=1, create=True).start()",
        "vars(helpers)['new'] = 1",
        "helpers.__dict__['new'] = 1",
        "import pkg.helpers as same\nsame.new = 1",
        "import pkg.helpers\npkg.helpers.new = 1",
    ],
)
def test_a_name_that_the_file_gives_to_the_module_is_not_reported(tmp_path, gift):
    """Only ``helpers.new = 1`` and a patch of ``helpers`` through the same alias were known."""
    files = {"pkg/__init__.py": "", "pkg/helpers.py": HELPERS, "pkg/others.py": "", "user.py": f"from pkg import helpers, others\n{gift}\nprint(helpers.new)\n"}
    assert _hits(tmp_path, files) == []
    elsewhere = gift.replace("pkg.helpers", "pkg.others").replace("(helpers", "(others").replace("=helpers", "=others").replace("helpers.__", "others.__")
    assert len(_hits(tmp_path, {**files, "user.py": f"from pkg import helpers, others\n{elsewhere}\nprint(helpers.new)\n"})) == 1


@pytest.mark.parametrize(
    "patch",
    [
        "def test(monkeypatch):\n    monkeypatch.setattr('pkg.helpers.new', 1)",
        "def test(monkeypatch):\n    monkeypatch.setattr(helpers, 'new', 1, raising=True)",
        "def test(monkeypatch):\n    monkeypatch.delattr(helpers, 'new')",
        "from unittest.mock import patch\nwith patch('pkg.helpers.new'):\n    pass",
        "from unittest import mock\nmock.patch.object(helpers, 'new').start()",
        "from unittest import mock\nmock.patch.multiple(helpers, new=1).start()",
    ],
)
def test_a_patch_that_fails_without_the_name_does_not_give_it(tmp_path, patch):
    """Such a patch of a deleted constant raises ``AttributeError`` itself, and it vouched for the read beside it."""
    files = {"pkg/__init__.py": "", "pkg/helpers.py": HELPERS, "user.py": f"from pkg import helpers\n{patch}\nprint(helpers.new)\n"}
    line = len(files["user.py"].splitlines())
    assert _hits(tmp_path, files) == [f"user.py:{line}:'helpers.new'"]


def test_a_builtin_can_be_patched_into_any_module(tmp_path):
    user = "from unittest.mock import patch\nfrom pkg import helpers\nwith patch('pkg.helpers.open'):\n    helpers.open.assert_not_called()\n"
    assert _hits(tmp_path, {"pkg/__init__.py": "", "pkg/helpers.py": HELPERS, "user.py": user}) == []


@pytest.mark.parametrize(
    "body",
    [
        "import lazy_loader as lazy\n__getattr__, __dir__, __all__ = lazy.attach(__name__, ['made'])\n",
        "from somewhere import __getattr__\n",
        "def make():\n    pass\n\n\n__getattr__ = make()\n",
        "if True:\n    def __getattr__(name):\n        return name\n",
        "import sys\nsys.modules[__name__] = object()\n",
        "import sys\nsys.modules[__name__].made = 1\n",
        "import sys\nthis = sys.modules[__name__]\nthis.made = 1\n",
        "import sys\nthis = sys.modules[__name__]\nfor name in ['made']:\n    setattr(this, name, 1)\n",
        "from sys import modules\nmodules[__name__].made = 1\n",
        "import importlib\nthis = importlib.import_module(__name__)\nthis.made = 1\n",
        "import sys\nvars(sys.modules[__name__])['made'] = 1\n",
        "globals().setdefault('made', 1)\n",
        "names = globals()\nnames['made'] = 1\n",
        "names = globals()\nnames.update(made=1)\n",
        "locals()['made'] = 1\n",
    ],
)
def test_a_module_that_gets_its_names_at_run_time_is_skipped_and_reported(tmp_path, body):
    report = _report(tmp_path, {"target.py": body, "user.py": "import target\ntarget.made\n"})
    assert report.findings == []
    assert ["dynamically" in s.reason for s in report.skipped] == [True]


@pytest.mark.parametrize(
    "body",
    [
        "import sys\nsys.modules['cupy'] = object()\n",
        "registry = {}\nregistry['made'] = 1\nregistry.update(made=1)\n",
        "class C:\n    def __getattr__(self, name):\n        return name\n",
        "import other\nother.made = 1\nvars(other)['made'] = 1\n",
    ],
)
def test_a_module_that_writes_elsewhere_is_judged(tmp_path, body):
    assert _hits(tmp_path, {"other.py": "", "target.py": body, "user.py": "import target\ntarget.made\n"}) == ["user.py:2:'target.made'"]


@pytest.mark.parametrize(
    "header",
    ["@helpers.gone\ndef run(helpers): ...", "def run(helpers, x=helpers.gone): ...", "class Run(helpers.gone):\n    helpers = 1", "run = lambda helpers=helpers.gone: helpers.other"],
)
def test_the_header_of_a_definition_reads_the_names_around_it(tmp_path, header):
    """The parameter or class attribute of the same name is bound inside, and the header runs outside."""
    assert _hits(tmp_path, {"helpers.py": HELPERS, "user.py": f"import helpers\n\n{header}\n"}) == ["user.py:3:'helpers.gone'"]


def test_a_module_is_found_only_under_the_exact_case_of_its_file(tmp_path):
    """Windows finds ``helpers.py`` for ``Helpers``; an import does not."""
    files = {"helpers.py": HELPERS, "user.py": "import Helpers\nHelpers.gone\n"}
    report = _report(tmp_path, files)
    assert (report.findings, report.external_reads) == ([], 1)
