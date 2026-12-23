"""Tests for ``py_ci_shared.uncalled_functions``.

The check exists because three controls in one downstream repo were written, exported, tested and
never invoked. The interesting behaviour is therefore what does NOT count as a call, and that is
what most of these tests pin.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from py_ci_shared._core import UnparsedFilesError
from py_ci_shared.uncalled_functions import (
    CATEGORIES,
    Exemption,
    assert_no_new_uncalled_function,
    find_uncalled_functions,
    reexported_public_api,
)


@pytest.fixture(autouse=True)
def _refresh_may_grow(monkeypatch):
    """These tests seed and rewrite baselines; the shrink-only default has its own tests (test_core_baseline.py::TestShrinkOnlyRefresh)."""
    monkeypatch.setenv("PY_CI_SHARED_REFRESH_ALLOW_GROW", "1")


def _write(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


class TestWhatCountsAsUncalled:
    def test_a_function_nothing_calls_is_reported(self, tmp_path):
        f = _write(tmp_path, "m.py", "def never_called():\n    return 1\n")
        assert find_uncalled_functions([f], tmp_path) == {"m.py::never_called": "never_called"}

    def test_a_function_called_from_another_module_is_not(self, tmp_path):
        a = _write(tmp_path, "a.py", "def helper():\n    return 1\n")
        b = _write(tmp_path, "b.py", "from a import helper\n\n\ndef go():\n    return helper()\n")
        assert "a.py::helper" not in find_uncalled_functions([a, b], tmp_path)

    def test_a_call_through_a_re_export_alias_chain_counts(self, tmp_path):
        """``_impl._helper`` re-exported by ``shared`` as ``helper`` and imported by its consumer as ``_probe``:
        the only call site names neither the definition's name nor a same-file alias of it."""
        impl = _write(tmp_path, "_impl.py", "def _helper():\n    return 1\n")
        shared = _write(tmp_path, "shared.py", "from _impl import _helper as helper  # noqa: F401\n")
        user = _write(tmp_path, "user.py", "from shared import helper as _probe\n\n\ndef go():\n    return _probe()\n")
        assert "_impl.py::_helper" not in find_uncalled_functions([impl, shared, user], tmp_path)

    def test_a_re_exported_function_nobody_calls_is_still_reported(self, tmp_path):
        impl = _write(tmp_path, "_impl.py", "def _helper():\n    return 1\n")
        shared = _write(tmp_path, "shared.py", "from _impl import _helper as helper  # noqa: F401\n")
        assert "_impl.py::_helper" in find_uncalled_functions([impl, shared], tmp_path)

    def test_a_function_called_only_within_its_own_module_is_not(self, tmp_path):
        """A private helper used by its own file is live. Excluding the defining module from the
        reference scan would report every one of them."""
        f = _write(tmp_path, "m.py", "def _helper():\n    return 1\n\n\ndef public():\n    return _helper()\n")
        assert "m.py::_helper" not in find_uncalled_functions([f], tmp_path)

    def test_a_reference_without_a_call_still_counts(self, tmp_path):
        """`handlers = [f]` is a call site once something iterates it. A false "this is dead" is far
        more expensive than a missed one -- it invites deletion of working code."""
        a = _write(tmp_path, "a.py", "def handler():\n    return 1\n")
        b = _write(tmp_path, "b.py", "from a import handler\n\nHANDLERS = [handler]\n")
        assert "a.py::handler" not in find_uncalled_functions([a, b], tmp_path)

    def test_a_decorator_use_counts(self, tmp_path):
        a = _write(tmp_path, "a.py", "def deco(fn):\n    return fn\n")
        b = _write(tmp_path, "b.py", "from a import deco\n\n\n@deco\ndef thing():\n    return 1\n")
        assert "a.py::deco" not in find_uncalled_functions([a, b], tmp_path)

    def test_a_literal_getattr_counts(self, tmp_path):
        """Dynamic dispatch is a real call site even though no Name node names it."""
        a = _write(tmp_path, "a.py", "def dynamic():\n    return 1\n")
        b = _write(tmp_path, "b.py", "import a\n\nfn = getattr(a, 'dynamic')\n")
        assert "a.py::dynamic" not in find_uncalled_functions([a, b], tmp_path)


class TestANameBelongsToItsModule:
    """The names were compared across the whole tree, so a dead ``_parse`` was hidden by any other module with a ``_parse`` of its own: six dead
    functions here, eleven in mlframe and one in autopsia."""

    DEAD = "def _parse():\n    return 1\n"

    @pytest.mark.parametrize(
        "other",
        [
            "def _parse():\n    return 2\n\n\n_parse()\n",
            "from elsewhere import _load as _parse\n\n_parse()\n",
            "def go(_parse):\n    return _parse()\n",
            "from a import _parse  # noqa: F401\n",
        ],
    )
    def test_the_same_name_in_another_module_is_no_use(self, tmp_path, other):
        files = [_write(tmp_path, "a.py", self.DEAD), _write(tmp_path, "b.py", other)]
        assert find_uncalled_functions(files, tmp_path, private_only=True) == {"a.py::_parse": "_parse"}

    @pytest.mark.parametrize(
        "user",
        [
            "from a import _parse\n\n_parse()\n",
            "def go():\n    from a import _parse\n\n    return _parse()\n",
            "from a import _parse as read\n\nread()\n",
            "import a\n\na._parse()\n",
            "import a as b\n\nb._parse()\n",
            "import a\n\ngetattr(a, '_parse')()\n",
            "from a import *\n\n_parse()\n",
        ],
    )
    def test_every_way_to_another_module_is_a_use(self, tmp_path, user):
        files = [_write(tmp_path, "a.py", self.DEAD), _write(tmp_path, "b.py", user)]
        assert find_uncalled_functions(files, tmp_path, private_only=True) == {}

    def test_a_use_through_a_facade_that_only_imports_it(self, tmp_path):
        files = [
            _write(tmp_path, "pkg/_impl.py", self.DEAD),
            _write(tmp_path, "pkg/__init__.py", "from ._impl import _parse  # noqa: F401\n"),
            _write(tmp_path, "user.py", "from pkg import _parse\n\n_parse()\n"),
        ]
        assert find_uncalled_functions(files, tmp_path, private_only=True) == {}

    def test_the_interpreter_calls_the_module_hooks(self, tmp_path):
        src = "def __getattr__(name):\n    raise AttributeError(name)\n\n\ndef __dir__():\n    return []\n"
        assert find_uncalled_functions([_write(tmp_path, "m.py", src)], tmp_path) == {}


class TestTheThreeThingsThatMustNotCountAsACall:
    """The whole point of parsing rather than grepping. Each of these is how a dead control hides,
    and with ``ast`` each falls out for free rather than needing an exception."""

    def test_an_all_entry_does_not_count(self, tmp_path):
        """The commonest disguise: exporting a function makes it look used to a grep and to
        vulture, and means nothing about whether anything calls it."""
        f = _write(tmp_path, "m.py", '__all__ = ["exported"]\n\n\ndef exported():\n    return 1\n')
        assert "m.py::exported" in find_uncalled_functions([f], tmp_path)

    def test_its_own_doctest_does_not_count(self, tmp_path):
        f = _write(
            tmp_path,
            "m.py",
            'def documented():\n    """Do a thing.\n\n    >>> documented()\n    1\n    """\n    return 1\n',
        )
        assert "m.py::documented" in find_uncalled_functions([f], tmp_path)

    def test_a_comment_does_not_count(self, tmp_path):
        f = _write(tmp_path, "m.py", "# TODO: wire up mentioned() somewhere\ndef mentioned():\n    return 1\n")
        assert "m.py::mentioned" in find_uncalled_functions([f], tmp_path)

    def test_an_import_alone_does_not_count(self, tmp_path):
        """Importing something and never calling it is precisely the state this check hunts."""
        a = _write(tmp_path, "a.py", "def imported_only():\n    return 1\n")
        b = _write(tmp_path, "b.py", "from a import imported_only  # noqa: F401\n")
        assert "a.py::imported_only" in find_uncalled_functions([a, b], tmp_path)


class TestAliasedImportsResolve:
    """The first version of this module reported a live function as dead because an alias and its
    original never met -- `redact_secrets as _redact_secrets`, called under the alias."""

    def test_an_alias_that_is_called_counts_as_a_call(self, tmp_path):
        a = _write(tmp_path, "a.py", "def original():\n    return 1\n")
        b = _write(tmp_path, "b.py", "from a import original as _alias\n\n\ndef go():\n    return _alias()\n")
        assert "a.py::original" not in find_uncalled_functions([a, b], tmp_path)

    def test_an_alias_that_is_never_used_does_not(self, tmp_path):
        """Aliasing is not using. Counting the import itself would make the alias a hiding place."""
        a = _write(tmp_path, "a.py", "def original():\n    return 1\n")
        b = _write(tmp_path, "b.py", "from a import original as _alias  # noqa: F401\n")
        assert "a.py::original" in find_uncalled_functions([a, b], tmp_path)


class TestPrivateOnly:
    SRC = """def public_dead():
    return 1


def _private_dead():
    return 2


def __dunder_like__():
    return 3


def _private_live():
    return 4


_private_live()
"""

    def test_default_reports_public_and_private_dead_functions(self, tmp_path):
        f = _write(tmp_path, "m.py", self.SRC)
        assert set(find_uncalled_functions([f], tmp_path).values()) == {"public_dead", "_private_dead", "__dunder_like__"}

    def test_private_only_reports_the_underscore_subset_and_not_dunders(self, tmp_path):
        f = _write(tmp_path, "m.py", self.SRC)
        assert find_uncalled_functions([f], tmp_path, private_only=True) == {"m.py::_private_dead": "_private_dead"}

    def test_private_only_is_exactly_the_private_subset_of_the_default_findings(self, tmp_path):
        """References are still collected from public functions: a private helper called only by a public one stays live."""
        f = _write(
            tmp_path,
            "m.py",
            """def public():
    return _helper()


def _helper():
    return 1


def _orphan():
    return 2
""",
        )
        default = find_uncalled_functions([f], tmp_path)
        private = find_uncalled_functions([f], tmp_path, private_only=True)
        assert private == {k: v for k, v in default.items() if v.startswith("_")}
        assert private == {"m.py::_orphan": "_orphan"}

    def test_assert_entry_passes_for_a_dead_public_function_and_fails_for_a_dead_private_one(self, tmp_path):
        baseline = tmp_path / "b.json"
        baseline.write_text("{}", encoding="utf-8")
        public = _write(
            tmp_path,
            "p.py",
            """def public_dead():
    return 1
""",
        )
        assert_no_new_uncalled_function([public], tmp_path, baseline, private_only=True, refresh=False)
        private = _write(
            tmp_path,
            "q.py",
            """def _private_dead():
    return 1
""",
        )
        with pytest.raises(BaseException, match="_private_dead"):
            assert_no_new_uncalled_function([private], tmp_path, baseline, private_only=True, refresh=False)


class TestConstantsAndClasses:
    """`constants=True`: nine patterns of this package were compiled and never applied, and one of them had a comment that described its rule."""

    SRC = """import re
from typing import Union, cast

__all__ = ["EXPORTED"]
__version__ = "1"
_UNUSED_RE = re.compile("a")
_FIRST, _second = 1, 2
_annotated: int = 3
EXPORTED = 4
_Quoted = Union[int, str]
_Result = Union[int, str]
_Rest = Union[int, str]
_Cast = Union[int, str]
_TABLE = 5
_IN_PROSE = 6
_Attribute = 7


class _UnusedClass:
    pass


class _Base:
    pass


class Public(_Base):
    pass


def f(x: "list[_Quoted]", *rest: _Rest) -> _Result:
    \"\"\"_IN_PROSE\"\"\"
    assert x, "uses _IN_PROSE and nothing else"
    return cast("_Cast", (x, rest, _FIRST, globals()["_TABLE"], self._Attribute))
"""

    def test_a_name_that_nothing_reads_is_reported(self, tmp_path):
        f = _write(tmp_path, "m.py", self.SRC)
        found = set(find_uncalled_functions([f], tmp_path, constants=True).values())
        assert found == {"_UNUSED_RE", "_second", "_annotated", "EXPORTED", "_IN_PROSE", "_UnusedClass", "Public", "f"}
        assert set(find_uncalled_functions([f], tmp_path, constants=True, private_only=True).values()) == {n for n in found if n.startswith("_")}

    def test_only_functions_are_judged_without_the_option(self, tmp_path):
        assert set(find_uncalled_functions([_write(tmp_path, "m.py", self.SRC)], tmp_path).values()) == {"f"}

    def test_a_constant_that_another_module_reads_is_used(self, tmp_path):
        files = [_write(tmp_path, "a.py", "LIMIT = 1\nOTHER = 2\n"), _write(tmp_path, "b.py", "from a import LIMIT as top\nimport a\nprint(top, a.OTHER)\n")]
        assert find_uncalled_functions(files, tmp_path, constants=True) == {}

    def test_the_message_speaks_of_names(self, tmp_path):
        baseline = tmp_path / "b.json"
        baseline.write_text("{}", encoding="utf-8")
        files = [_write(tmp_path, "m.py", "_UNUSED = 1\n")]
        with pytest.raises(BaseException, match=r"these names are defined and never used by production code(?s:.)*_UNUSED"):
            assert_no_new_uncalled_function(files, tmp_path, baseline, constants=True, refresh=False)
        assert_no_new_uncalled_function(files, tmp_path, baseline, refresh=False)


class TestDefinedIn:
    """`defined_in`: the public names of an internal package have no caller outside the repository either."""

    def test_only_the_named_files_are_judged_and_all_files_are_read_for_uses(self, tmp_path):
        core = _write(tmp_path, "_core/m.py", "def used():\n    return 1\n\n\ndef unused():\n    return 2\n")
        gate = _write(tmp_path, "gate.py", "from _core.m import used\n\n\ndef public():\n    return used()\n")
        assert find_uncalled_functions([core, gate], tmp_path, defined_in=[core]) == {"_core/m.py::unused": "unused"}

    def test_a_file_that_is_not_read_cannot_be_judged(self, tmp_path):
        core, gate = _write(tmp_path, "_core/m.py", "X = 1\n"), _write(tmp_path, "gate.py", "Y = 1\n")
        with pytest.raises(ValueError, match="defined_in names files that are not among files"):
            find_uncalled_functions([gate], tmp_path, defined_in=[core])


class TestScope:
    def test_methods_are_out_of_scope(self, tmp_path):
        """A method is reached through an instance and its name is often shared across unrelated
        classes, so "is this called" needs type information this check does not have. Reporting one
        would be a guess."""
        f = _write(tmp_path, "m.py", "class C:\n    def method(self):\n        return 1\n")
        assert find_uncalled_functions([f], tmp_path) == {}

    def test_a_syntax_error_raises_unless_the_caller_allows_it(self, tmp_path):
        """An unparsable file's call sites are unknown, so every function it calls would read as dead."""
        bad = _write(tmp_path, "bad.py", "from good import orphan\norphan()\ndef (:\n")
        good = _write(tmp_path, "good.py", "def orphan():\n    return 1\n")
        with pytest.raises(UnparsedFilesError, match=re.escape("bad.py")):
            find_uncalled_functions([bad, good], tmp_path)
        assert find_uncalled_functions([bad, good], tmp_path, allow_unparsed=True) == {"good.py::orphan": "orphan"}


class TestTheRatchet:
    def test_a_missing_baseline_fails_and_is_written_only_on_refresh(self, tmp_path, monkeypatch):
        """Seeding on a missing file turned a deleted or mistyped baseline into a permanent pass."""
        monkeypatch.delenv("PY_CI_SHARED_REFRESH", raising=False)
        f = _write(tmp_path, "m.py", "def orphan():\n    return 1\n")
        baseline = tmp_path / "baseline.json"
        with pytest.raises(pytest.fail.Exception, match="does not exist"):
            assert_no_new_uncalled_function([f], tmp_path, baseline)
        assert not baseline.exists()
        with pytest.raises(pytest.skip.Exception):
            assert_no_new_uncalled_function([f], tmp_path, baseline, refresh=True)
        assert baseline.exists()
        data = json.loads(baseline.read_text(encoding="utf-8"))
        for key, entry in data["entries"].items():
            entry["note"] = (
                f"{key} is seeded by tests/test_uncalled_functions.py::TestTheRatchet::test_a_missing_baseline_fails_and_is_written_only_on_refresh "
                "to exercise the missing-baseline refresh branch of the gate, and is not a defect in repo code."
            )
        baseline.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        assert_no_new_uncalled_function([f], tmp_path, baseline)

    def test_refresh_via_env_var_as_under_xdist(self, tmp_path, monkeypatch):
        f = _write(tmp_path, "m.py", "def orphan():\n    return 1\n")
        baseline = tmp_path / "baseline.json"
        monkeypatch.setenv("PY_CI_SHARED_REFRESH", "uncalled-functions")
        with pytest.raises(pytest.skip.Exception):
            assert_no_new_uncalled_function([f], tmp_path, baseline)
        assert baseline.exists()

    def test_a_baselined_function_does_not_fail(self, tmp_path):
        f = _write(tmp_path, "m.py", "def orphan():\n    return 1\n")
        baseline = tmp_path / "baseline.json"
        baseline.write_text('["m.py::orphan"]', encoding="utf-8")
        assert_no_new_uncalled_function([f], tmp_path, baseline)

    def test_a_new_one_fails(self, tmp_path):
        f = _write(tmp_path, "m.py", "def orphan():\n    return 1\n\n\ndef fresh():\n    return 2\n")
        baseline = tmp_path / "baseline.json"
        baseline.write_text('["m.py::orphan"]', encoding="utf-8")
        with pytest.raises(BaseException) as excinfo:
            assert_no_new_uncalled_function([f], tmp_path, baseline)
        assert "m.py::fresh" in str(excinfo.value)

    def test_a_stale_baseline_entry_fails(self, tmp_path):
        """An entry whose function is now called must be dropped, or the baseline stops meaning
        anything for that name."""
        f = _write(tmp_path, "m.py", "def used():\n    return 1\n\n\ndef go():\n    return used()\n")
        baseline = tmp_path / "baseline.json"
        # `go` is baselined TOO, deliberately: it is itself uncalled here, and leaving it out made
        # the check fail on it as a new finding before ever reaching the stale entry -- the first
        # version of this test asserted the stale message and got the new-finding one.
        baseline.write_text('["m.py::used", "m.py::go"]', encoding="utf-8")
        with pytest.raises(BaseException) as excinfo:
            assert_no_new_uncalled_function([f], tmp_path, baseline)
        assert "no longer uncalled" in str(excinfo.value)

    def test_ignore_takes_bare_names(self, tmp_path):
        f = _write(tmp_path, "m.py", "def public_api():\n    return 1\n")
        baseline = tmp_path / "baseline.json"
        baseline.write_text("[]", encoding="utf-8")
        assert_no_new_uncalled_function([f], tmp_path, baseline, ignore=["public_api"])


class TestAuditRegressions:
    def test_self_recursion_is_not_a_call(self, tmp_path):
        f = _write(tmp_path, "m.py", "def countdown(n):\n    return countdown(n - 1) if n else 0\n")
        assert find_uncalled_functions([f], tmp_path) == {"m.py::countdown": "countdown"}
        g = _write(tmp_path, "n.py", "from m import countdown\n\ndef main():\n    return countdown(3)\n\nmain()\n")
        assert find_uncalled_functions([f, g], tmp_path) == {}

    def test_a_same_name_local_is_not_a_call(self, tmp_path):
        f = _write(
            tmp_path,
            "m.py",
            "def helper():\n    return 1\n\ndef other(helper=None):\n    return helper\n\ndef third():\n    helper = 2\n    return helper\n\nother()\nthird()\n",
        )
        assert find_uncalled_functions([f], tmp_path) == {"m.py::helper": "helper"}
        g = _write(tmp_path, "n.py", "def helper():\n    return 1\n\ndef user():\n    def inner():\n        return helper()\n    return inner()\n\nuser()\n")
        assert find_uncalled_functions([g], tmp_path) == {}

    def test_a_function_imported_inside_the_calling_function_is_called(self, tmp_path):
        """A lazy import binds the name locally, but to the function itself: it is a reference, not a shadow.

        Reading it as shadowing reported every lazily imported function as dead -- 49 in one consuming project,
        where ``from pkg.ids import make_id`` inside a CLI command is the normal way to keep start-up cheap.
        """
        f = _write(tmp_path, "ids.py", "def make_id():\n    return 1\n")
        g = _write(tmp_path, "cli.py", "def command():\n    from ids import make_id\n    return make_id()\n\ncommand()\n")
        assert find_uncalled_functions([f, g], tmp_path) == {}

    def test_a_function_imported_under_an_alias_inside_a_function_is_called(self, tmp_path):
        f = _write(tmp_path, "ids.py", "def make_id():\n    return 1\n")
        g = _write(tmp_path, "cli.py", "def command():\n    from ids import make_id as mk\n    return mk()\n\ncommand()\n")
        assert find_uncalled_functions([f, g], tmp_path) == {}

    def test_defs_under_module_if_and_try_are_judged(self, tmp_path):
        f = _write(
            tmp_path,
            "m.py",
            "import sys\nif sys.platform == 'win32':\n    def win_only():\n        return 1\nelse:\n    def posix_only():\n        return 2\n"
            "try:\n    import fast\nexcept ImportError:\n    def fallback():\n        return 3\n\nposix_only()\n",
        )
        assert find_uncalled_functions([f], tmp_path) == {"m.py::win_only": "win_only", "m.py::fallback": "fallback"}

    def test_the_file_floor(self, tmp_path):
        baseline = tmp_path / "baseline.json"
        baseline.write_text("[]", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match="parsed"):
            assert_no_new_uncalled_function([], tmp_path, baseline)

    def test_a_bom_file_is_parsed_and_an_unparsable_one_fails_the_entry_point(self, tmp_path):
        bom = tmp_path / "bom.py"
        bom.write_bytes(b"\xef\xbb\xbfdef orphan():\n    return 1\n")
        assert find_uncalled_functions([bom], tmp_path) == {"bom.py::orphan": "orphan"}
        bad = _write(tmp_path, "bad.py", "def (:\n")
        baseline = tmp_path / "baseline.json"
        baseline.write_text('["bom.py::orphan"]', encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match="could not be read or parsed"):
            assert_no_new_uncalled_function([bom, bad], tmp_path, baseline)


class TestGuardedLocalImport:
    def test_a_lazily_imported_function_with_an_import_error_fallback_is_called(self, tmp_path):
        """``try: from a import f`` / ``except ImportError: f = None`` then ``f()``: the fallback assignment must not turn
        the imported name into a local shadow."""
        a = _write(tmp_path, "a.py", "def f():\n    return 1\n")
        b = _write(
            tmp_path,
            "b.py",
            "def g():\n    try:\n        from a import f\n    except ImportError:\n        f = None\n    if f is not None:\n        return f()\n",
        )
        assert "a.py::f" not in find_uncalled_functions([a, b], tmp_path)


class TestExemptionCategories:
    """Named exemption categories: one reason per name, from a fixed set, and the package facade's re-exports on request."""

    def test_reexported_names_come_from_the_facade_and_all(self, tmp_path):
        init = _write(tmp_path, "pkg/__init__.py", 'from .impl import exported_fn\n\n__all__ = ["listed_fn"]\n')
        impl = _write(tmp_path, "pkg/impl.py", "def exported_fn():\n    return 1\n\ndef listed_fn():\n    return 2\n\ndef internal():\n    return 3\n")
        found = reexported_public_api([init, impl], tmp_path)
        assert set(found) == {"exported_fn", "listed_fn"}
        assert found["exported_fn"].category == "PUBLIC_API"
        assert "pkg" in found["exported_fn"].reason

    def test_public_api_from_exports_exempts_the_re_exported_one_only(self, tmp_path):
        init = _write(tmp_path, "pkg/__init__.py", "from .impl import api\n")
        impl = _write(tmp_path, "pkg/impl.py", "def api():\n    return 1\n\ndef dead_helper():\n    return 2\n")
        baseline = tmp_path / "baseline.json"
        baseline.write_text("[]", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception) as excinfo:
            assert_no_new_uncalled_function([init, impl], tmp_path, baseline, public_api_from_exports=True)
        message = str(excinfo.value)
        assert "pkg/impl.py::dead_helper" in message
        assert "pkg/impl.py::api" not in message

    def test_an_exemption_outside_the_category_set_fails(self, tmp_path):
        f = _write(tmp_path, "m.py", "def orphan():\n    return 1\n")
        baseline = tmp_path / "baseline.json"
        baseline.write_text("[]", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match="not one of"):
            assert_no_new_uncalled_function([f], tmp_path, baseline, exempt={"orphan": Exemption("MADE_UP", "because")})

    def test_an_exemption_without_a_reason_fails(self, tmp_path):
        f = _write(tmp_path, "m.py", "def orphan():\n    return 1\n")
        baseline = tmp_path / "baseline.json"
        baseline.write_text("[]", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match="non-empty reason"):
            assert_no_new_uncalled_function([f], tmp_path, baseline, exempt={"orphan": Exemption("PUBLIC_API", "   ")})

    def test_a_valid_exemption_passes(self, tmp_path):
        f = _write(tmp_path, "m.py", "def orphan():\n    return 1\n")
        baseline = tmp_path / "baseline.json"
        baseline.write_text("[]", encoding="utf-8")
        assert_no_new_uncalled_function([f], tmp_path, baseline, exempt={"orphan": Exemption("OFFLINE_HELPER", "run by hand for benchmarks")})

    def test_every_category_has_a_description(self):
        assert "PUBLIC_API" in CATEGORIES
        assert all(description.strip() for description in CATEGORIES.values())
