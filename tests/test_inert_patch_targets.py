"""`inert_patch_targets.scan` catches the reset that invents an attribute, and stays quiet otherwise.

Each positive case is a real shape found in a production tree; each negative case is a shape an
earlier, greedier version of this check reported, and every one of those would have been a reason to
switch the check off.
"""

from __future__ import annotations


import ast

import pytest

from py_ci_shared.inert_patch_targets import module_index, scan, scan_tree


@pytest.fixture
def project(tmp_path):
    """A tiny package: `pkg/_owner.py` holds the state, `pkg/_facade.py` re-exports the function."""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "_owner.py").write_text("_SINGLETON = None\ncounter = 0\n\n\ndef reset():\n    pass\n", encoding="utf-8")
    (pkg / "_facade.py").write_text("from pkg._owner import reset\n", encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir()
    return tmp_path, pkg, tests


def _both_ways(paths, root):
    """The findings against an index made beforehand, which one walk over the modules and the tests must find as well."""
    found = scan(paths, module_index([root], package_root=root))
    assert scan_tree(paths, [root], package_root=root) == found
    return found


def _scan(tmp_path, tests, body: str):
    path = tests / "test_probe.py"
    path.write_text(body, encoding="utf-8")
    return _both_ways([path], tmp_path)


class TestTheDefect:
    def test_resetting_a_name_the_module_does_not_have_is_caught(self, project):
        tmp_path, _pkg, tests = project
        findings = _scan(tmp_path, tests, "import pkg._facade as f\n\n\ndef test_x():\n    f._SINGLETON = None\n")

        assert len(findings) == 1
        assert findings[0].target == "pkg._facade._SINGLETON"

    def test_the_message_names_the_module_that_owns_it(self, project):
        """Without this the reader has to go looking; with it the fix is the next keystroke."""
        tmp_path, _pkg, tests = project
        findings = _scan(tmp_path, tests, "import pkg._facade as f\n\n\ndef test_x():\n    f.counter = 0\n")

        assert "pkg._owner" in findings[0].detail


class TestWhatMustStayQuiet:
    def test_setting_a_name_the_module_really_has(self, project):
        tmp_path, _pkg, tests = project
        assert not _scan(tmp_path, tests, "import pkg._owner as o\n\n\ndef test_x():\n    o.counter = 5\n")

    def test_setting_a_name_the_module_only_imported(self, project):
        """Stubbing a module's own imported dependency is the ordinary idiom, not a defect."""
        tmp_path, _pkg, tests = project
        assert not _scan(tmp_path, tests, "import pkg._facade as f\n\n\ndef test_x():\n    f.reset = lambda: None\n")

    def test_a_module_that_forwards_at_run_time_is_skipped(self, project):
        """A `__setattr__` proxy or a `globals()` re-export loop decides its attributes at run time.
        The source cannot answer, and it is where the author is most likely doing this on purpose --
        an early version reported twelve findings against exactly such a package."""
        tmp_path, pkg, tests = project
        (pkg / "_proxy.py").write_text("import pkg._owner as _o\n\n\ndef __getattr__(name):\n    return getattr(_o, name)\n", encoding="utf-8")
        assert not _scan(tmp_path, tests, "import pkg._proxy as p\n\n\ndef test_x():\n    p._SINGLETON = None\n")

    def test_an_alias_rebound_in_another_function_is_not_that_module(self, project):
        """`import pkg._facade as f` in one test and `f = SomeObject()` in another: a file-wide alias
        map reads the second one's attribute assignment as a module reset. Found the hard way."""
        tmp_path, _pkg, tests = project
        body = (
            "import pkg._owner\n\n\n"
            "def test_a():\n    import pkg._facade as f\n    assert f is not None\n\n\n"
            "def test_b():\n    f = object.__new__(type('T', (), {}))\n    f._SINGLETON = None\n"
        )
        assert not _scan(tmp_path, tests, body)

    def test_a_third_party_module_is_never_reported(self, project):
        tmp_path, _pkg, tests = project
        assert not _scan(tmp_path, tests, "import logging\n\n\ndef test_x():\n    logging.SOMETHING = 1\n")


class TestATupleUnpackingBindsEveryNameInIt:
    """`a, b, c = None, None, None` binds three module attributes, not zero.

    Collecting only bare `Name` targets bound none of them, so a test patching any of the four
    names on pyutilz's `system.distributed` was reported as inventing an attribute the module
    very much has -- five findings, all of them this. A false report here is expensive: it sends
    the reader to "fix" a patch that was correct, and the obvious fix is to delete it.
    """

    @staticmethod
    def _with_state(tmp_path, pkg, tests, module_body, test_body):
        """Write a state module and a probe test, then scan."""
        (pkg / "_state.py").write_text(module_body, encoding="utf-8")
        return _scan(tmp_path, tests, test_body)

    def test_a_name_bound_by_tuple_unpacking_is_not_reported(self, project):
        tmp_path, pkg, tests = project

        found = self._with_state(
            tmp_path,
            pkg,
            tests,
            "m_app, m_ip = None, None\n",
            "import pkg._state as state\n\n\ndef test_it():\n    state.m_ip = 0\n",
        )

        assert found == [], [f.target for f in found]

    def test_every_name_in_the_tuple_counts_not_just_the_first(self, project):
        tmp_path, pkg, tests = project

        found = self._with_state(
            tmp_path,
            pkg,
            tests,
            "a, b, c, d = 1, 2, 3, 4\n",
            "import pkg._state as state\n\n\ndef test_it():\n    state.a = 9\n    state.b = 9\n    state.c = 9\n    state.d = 9\n",
        )

        assert found == [], [f.target for f in found]

    def test_a_starred_target_unpacks_the_same_way(self, project):
        tmp_path, pkg, tests = project

        found = self._with_state(
            tmp_path,
            pkg,
            tests,
            "first, *rest = 1, 2, 3\n",
            "import pkg._state as state\n\n\ndef test_it():\n    state.first = 9\n    state.rest = []\n",
        )

        assert found == [], [f.target for f in found]

    def test_a_name_that_really_is_absent_is_still_reported(self, project):
        """The narrowing must not swallow the thing the check is for."""
        tmp_path, pkg, tests = project

        found = self._with_state(
            tmp_path,
            pkg,
            tests,
            "a, b = 1, 2\n",
            "import pkg._state as state\n\n\ndef test_it():\n    state.never_defined = 9\n",
        )

        assert [f.target for f in found] == ["pkg._state.never_defined"]


class TestAPresenceGuardedAssignmentInventsNothing:
    """The careful shape -- a sentinel, a guarded set, a guarded restore -- was being reported.

    That is the pattern this check WANTS: the assignment runs only when the module really has the
    attribute, so it cannot create one. Reporting it says a correct test is inventing state, and
    the obvious response to the finding is to delete the guard. Found on two repositories.

    The guard usually sits in a `finally` several scopes below the `getattr` that produced the
    sentinel, which is why the sentinel is resolved across the whole file rather than the
    current block.
    """

    @staticmethod
    def _run(tmp_path, pkg, tests, test_body):
        """Write a state module with no `absent` attribute, then scan *test_body*."""
        (pkg / "_state.py").write_text("_MTIME = 0\n", encoding="utf-8")
        return _scan(tmp_path, tests, test_body)

    def test_a_sentinel_guarded_set_and_restore_is_not_reported(self, project):
        tmp_path, pkg, tests = project

        found = self._run(
            tmp_path,
            pkg,
            tests,
            "import pkg._state as state\n\n\n_SENTINEL = object()\n\n\ndef test_it():\n    saved = getattr(state, 'absent', _SENTINEL)\n    if saved is not _SENTINEL:\n        state.absent = 0\n    try:\n        pass\n    finally:\n        if saved is not _SENTINEL:\n            state.absent = saved\n",
        )

        assert found == [], [f.target for f in found]

    def test_a_hasattr_guard_is_recognised_too(self, project):
        tmp_path, pkg, tests = project

        found = self._run(tmp_path, pkg, tests, "import pkg._state as state\n\n\ndef test_it():\n    if hasattr(state, 'absent'):\n        state.absent = 1\n")

        assert found == [], [f.target for f in found]

    def test_an_unguarded_restore_is_still_reported(self, project):
        """The actual defect: `getattr(mod, NAME, 0)` then an unconditional set, which invents
        the attribute and leaves it behind for the process."""
        tmp_path, pkg, tests = project

        found = self._run(
            tmp_path, pkg, tests, "import pkg._state as state\n\n\ndef test_it():\n    saved = getattr(state, 'absent', 0)\n    state.absent = saved\n"
        )

        assert [f.target for f in found] == ["pkg._state.absent"]


class TestAPlainImportOfASubmoduleStillBindsThePackage:
    """`import pkg.sub` binds `pkg` -- the PACKAGE. Reading it as the submodule breaks re-exports.

    A test that does `import pkg` and then `import pkg.sub` binds one name, `pkg`, and it is the
    package. An earlier version mapped the bare name to whichever dotted module was imported last,
    so `pkg.thing = x` was checked against the SUBMODULE's namespace -- and every name the package
    re-exports came back absent. Five findings in one repository were this and nothing else, all of
    them on deliberate re-export identity tests: the fix each finding invited was to delete the very
    assertion that proves the re-export is a live alias.
    """

    @staticmethod
    def _project(tmp_path):
        """`pkg` re-exports `_SOURCES` from `pkg.queries`; `pkg.vocabulary` is an unrelated sibling."""
        pkg = tmp_path / "pkg"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("from pkg.queries import _SOURCES\n\n__all__ = ['_SOURCES']\n", encoding="utf-8")
        (pkg / "queries.py").write_text("_SOURCES = ('a',)\n", encoding="utf-8")
        # An UNRELATED sibling, and the one the test ALSO imports -- the real shape. The defect
        # resolved the bare package name to this module, which has nothing to do with `_SOURCES`.
        (pkg / "vocabulary.py").write_text("WORDS = ()\n", encoding="utf-8")
        tests = tmp_path / "tests"
        tests.mkdir()
        return tests

    def test_a_reexported_name_set_on_the_package_is_not_reported(self, tmp_path):
        """The shape the checker was wrong about: the submodule import must not steal the name."""
        tests = self._project(tmp_path)
        body = "import pkg\n" "import pkg.vocabulary\n" "\n" "\n" "def test_the_reexport_is_a_live_alias():\n" "    pkg._SOURCES = ('sentinel',)\n"

        assert not _scan(tmp_path, tests, body)

    def test_a_name_absent_from_the_package_is_still_reported(self, tmp_path):
        """The fix must not buy quiet by resolving the bare name to nothing at all."""
        tests = self._project(tmp_path)
        body = "import pkg\n" "import pkg.vocabulary\n" "\n" "\n" "def test_it():\n" "    pkg.never_defined = 1\n"

        assert [f.target for f in _scan(tmp_path, tests, body)] == ["pkg.never_defined"]

    def test_an_explicit_alias_still_means_the_submodule(self, tmp_path):
        """`import pkg.vocabulary as v` binds `v`, and `v` IS the submodule -- unchanged by the fix."""
        tests = self._project(tmp_path)
        body = "import pkg.vocabulary as v\n\n\ndef test_it():\n    v.never_defined = 1\n"

        assert [f.target for f in _scan(tmp_path, tests, body)] == ["pkg.vocabulary.never_defined"]


class TestAuditRegressions:
    def _index_and_scan(self, tmp_path, module: str, test: str, name: str = "_state.py"):
        pkg = tmp_path / "pkg"
        pkg.mkdir(exist_ok=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / name).write_bytes(module.encode("utf-8") if isinstance(module, str) else module)
        tests = tmp_path / "tests"
        tests.mkdir(exist_ok=True)
        path = tests / "test_probe.py"
        path.write_text(test, encoding="utf-8")
        return _both_ways([path], tmp_path)

    def test_a_function_local_is_not_a_module_attribute(self, tmp_path):
        found = self._index_and_scan(tmp_path, "def f():\n    NAME = 1\n    return NAME\n", "import pkg._state as m\n\n\ndef test_it():\n    m.NAME = 2\n")
        assert [f.target for f in found] == ["pkg._state.NAME"]

    def test_module_scope_bindings_under_if_try_with_for_and_global_count(self, tmp_path):
        module = (
            "import contextlib\n"
            "if FLAG:\n    A = 1\n"
            "try:\n    B = 2\nexcept ImportError as C:\n    pass\n"
            "with contextlib.nullcontext() as D:\n    pass\n"
            "for E in range(1):\n    pass\n"
            "def f():\n    global G\n    G = 1\n"
            "if (H := 3):\n    pass\n"
        )
        test = "import pkg._state as m\n\n\ndef test_it():\n" + "".join(f"    m.{n} = 0\n" for n in "ABCDEGH")
        assert self._index_and_scan(tmp_path, module, test) == []

    def test_a_bom_module_is_indexed(self, tmp_path):
        found = self._index_and_scan(
            tmp_path, b"\xef\xbb\xbfNAME = 1\n", "import pkg._bom as m\n\n\ndef test_it():\n    m.NAME = 2\n    m.OTHER = 3\n", name="_bom.py"
        )
        assert [f.target for f in found] == ["pkg._bom.OTHER"]

    @pytest.mark.parametrize(
        "line,target",
        [
            ("setattr(m, 'ZZZ', 1)", "pkg._state.ZZZ"),
            ("m.ZZZ: int = 1", "pkg._state.ZZZ"),
            ("m.ZZZ, m.NAME = 1, 2", "pkg._state.ZZZ"),
            ("m.ZZZ += 1", "pkg._state.ZZZ"),
        ],
    )
    def test_other_ways_of_setting_an_attribute_are_seen(self, tmp_path, line, target):
        found = self._index_and_scan(tmp_path, "NAME = 1\n", f"import pkg._state as m\n\n\ndef test_it():\n    {line}\n")
        assert [f.target for f in found] == [target]

    def test_setattr_of_an_existing_name_is_fine(self, tmp_path):
        assert self._index_and_scan(tmp_path, "NAME = 1\n", "import pkg._state as m\n\n\ndef test_it():\n    setattr(m, 'NAME', 1)\n") == []

    def test_deeply_nested_ifs_are_walked_once(self, tmp_path, monkeypatch):
        import py_ci_shared.inert_patch_targets as ipt

        depth = 20
        body = "".join("    " * (i + 1) + "if x:\n" for i in range(depth)) + "    " * (depth + 1) + "m.ZZZ = 1\n"
        test = "import pkg._state as m\n\n\ndef test_it():\n" + "".join("    " + line + "\n" for line in body.splitlines())
        calls = []
        real = ipt._module_assignments
        monkeypatch.setattr(ipt, "_module_assignments", lambda *a: calls.append(1) or real(*a))
        found = self._index_and_scan(tmp_path, "NAME = 1\n", test)
        assert [f.target for f in found] == ["pkg._state.ZZZ"]
        assert len(calls) < 100, f"{len(calls)} walks for {depth} nested ifs"

    def test_an_unparsable_test_file_is_a_finding(self, tmp_path):
        found = self._index_and_scan(tmp_path, "NAME = 1\n", "def test_it(:\n")
        assert [f.target for f in found] == ["<unparsable>"]

    def test_an_unparsable_module_is_collected(self, tmp_path):
        pkg = tmp_path / "pkg"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "broken.py").write_text("def f(:\n", encoding="utf-8")
        unparsed: list = []
        index = module_index([tmp_path], package_root=tmp_path, unparsed=unparsed)
        assert "pkg.broken" not in index and len(unparsed) == 1 and "broken.py" in unparsed[0]


def test_the_sentinel_pass_runs_only_over_a_file_that_spells_getattr(project, monkeypatch):
    """`_FILE_SENTINELS` is filled from `getattr(obj, "name", default)` only; a file without that word is not walked for it."""
    from py_ci_shared import inert_patch_targets as module

    tmp_path, _pkg, tests = project
    walked: list[object] = []
    real = module._fast_walk
    monkeypatch.setattr(module, "_fast_walk", lambda node: walked.append(node) or real(node))
    plain = "import pkg._facade as f\n\n\ndef test_x():\n    f._SINGLETON = 1\n"
    with_getattr = plain + "    seen = getattr(f, '_SINGLETON', None)\n"
    probe = tests / "test_probe.py"
    index = module_index([tmp_path], package_root=tmp_path)
    walked.clear()
    probe.write_text(plain, encoding="utf-8")
    assert [x.target for x in scan([probe], index)] == ["pkg._facade._SINGLETON"]
    assert not [n for n in walked if isinstance(n, ast.Module)]  # no whole-tree walk for the sentinels
    walked.clear()
    probe.write_text(with_getattr, encoding="utf-8")
    assert [x.target for x in scan([probe], index)] == ["pkg._facade._SINGLETON"]
    assert len([n for n in walked if isinstance(n, ast.Module)]) == 1  # exactly the sentinel walk


def test_one_walk_parses_every_file_once(project, monkeypatch):
    """The modules and the tests are read together: a file under both is still parsed once."""
    tmp_path, _pkg, tests = project
    (tests / "test_probe.py").write_text("import pkg._facade as f\n\n\ndef test_x():\n    f._SINGLETON = None\n", encoding="utf-8")
    parsed = []
    real = ast.parse
    monkeypatch.setattr(ast, "parse", lambda source, *args, **kwargs: parsed.append(source) or real(source, *args, **kwargs))

    findings = scan_tree([tests / "test_probe.py"], [tmp_path], package_root=tmp_path)

    assert [f.target for f in findings] == ["pkg._facade._SINGLETON"]
    assert len(parsed) == len(set(parsed)) <= 4


def test_a_module_that_cannot_be_parsed_is_not_judged(project):
    """Nothing is known about its names, so a patch of it is no finding, in one walk and in two."""
    tmp_path, pkg, tests = project
    (pkg / "_broken.py").write_text("def (:\n", encoding="utf-8")
    assert _scan(tmp_path, tests, "import pkg._broken as b\n\n\ndef test_x():\n    b.anything = 1\n") == []
