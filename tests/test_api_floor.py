"""Tests for py_ci_shared.api_floor: the guard filter, the vermin output parser, the loud missing-vermin finding, and
real vermin runs over seeded corpora."""

from __future__ import annotations

import ast
import multiprocessing
import subprocess
import sys
import textwrap
import warnings
from pathlib import Path

import pytest

from py_ci_shared import api_floor
from py_ci_shared._core import Baseline, CorpusError, EmptyScanError, UnparsedFilesError

BOM = b"\xef\xbb\xbf"
PYPROJECT = b'[project]\nname = "x"\nrequires-python = ">=3.8"\n'
# pyutilz 14dcfc5: Path.write_text(newline=) is 3.10+, and the 3.8/3.9 legs went red after the merge.
SEED = b'from pathlib import Path\n\n\ndef seed_write(p):\n    Path(p).write_text("x", newline="\\n")\n'


#: what a repository can have for a use of vermin of its own; each of them hid ``import tomllib``
_VERMIN_SETTINGS = [
    ("setup.cfg", "[vermin]\ntargets = 2.7\n  3.9-\n"),
    ("setup.cfg", "[vermin]\nbackports = typing-extensions\n"),
    ("vermin.ini", "[vermin]\nexclusions = tomllib\n"),
    (".vermin", "[vermin]\nexclusions = tomllib\n"),
]


def _corpus(tmp_path: Path, files: "dict[str, bytes]") -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


def _guarded(src: str) -> "set[int]":
    return api_floor.guarded_lines(ast.parse(textwrap.dedent(src)))


class TestGuards:
    def test_version_info_if_guards_both_branches(self):
        lines = _guarded("""
            import sys
            if sys.version_info >= (3, 9):
                new()
            else:
                old()
            after()
            """)
        assert {3, 4, 5, 6} <= lines and 7 not in lines

    def test_hasattr_in_an_and_chain_guards_the_later_operands_only(self):
        lines = _guarded("""
            import ast
            x = hasattr(ast, "unparse") and ast.unparse(t)
            y = ast.unparse(t)
            """)
        assert 3 in lines and 4 not in lines

    def test_conditional_expression_and_type_checking(self):
        lines = _guarded("""
            import sys
            from typing import TYPE_CHECKING
            h = new() if sys.version_info >= (3, 9) else None
            if TYPE_CHECKING:
                import tomllib
            """)
        assert {4, 5, 6} <= lines

    def test_try_import_with_a_guarding_handler(self):
        lines = _guarded("""
            try:
                import tomllib
            except ModuleNotFoundError:
                tomllib = None
            try:
                import zoneinfo
            except ValueError:
                zoneinfo = None
            """)
        assert 3 in lines and 7 not in lines

    def test_an_unrelated_if_is_not_a_guard(self):
        assert _guarded("if debug:\n    new()\n") == set()

    @pytest.mark.parametrize("leaves", ["return", "raise OSError", "pytest.skip('old')", "pytest.xfail('old')", "self.skipTest('old')", "sys.exit(1)"])
    def test_an_exit_for_an_old_python_guards_the_rest_of_the_block(self, leaves):
        lines = _guarded(f"""
            import sys
            def f(self):
                if sys.version_info < (3, 10):
                    {leaves}
                new()
            new()
            """)
        assert 6 in lines and 7 not in lines

    @pytest.mark.parametrize("test", ["sys.version_info >= (3, 10)", "debug", "not hasattr(sys, 'other')"])
    def test_an_exit_for_anything_else_guards_nothing_below_it(self, test):
        lines = _guarded(f"""
            import sys
            def f():
                if {test}:
                    return 1
                sys.stdlib_module_names
            """)
        assert 6 not in lines

    def test_an_if_that_goes_on_guards_nothing_below_it(self):
        assert 6 not in _guarded("""
            import sys
            def f():
                if sys.version_info < (3, 10):
                    warn()
                new()
            """)

    def test_an_exit_without_the_attribute_clears_that_attribute_only(self):
        lines = _guarded("""
            import sys
            def f():
                if not hasattr(sys, "stdlib_module_names"):
                    pytest.skip("3.10+")
                sys.stdlib_module_names
                sys.orig_argv
            """)
        assert 6 in lines and 7 not in lines

    @pytest.mark.parametrize("decorator", ["pytest.mark.skipif(sys.version_info < (3, 10), reason='x')", "unittest.skipIf(sys.version_info < (3, 10), 'x')"])
    def test_a_skipif_for_an_old_python_guards_the_body(self, decorator):
        lines = _guarded(f"""
            import sys
            @{decorator}
            def test_new():
                new()
            def test_other():
                new()
            """)
        assert 5 in lines and 7 not in lines


_METHOD_CALLS = {
    "write_text by keyword": ('p.write_text("x", newline="\\n")', True),
    "write_text by position": ('p.write_text("x", "utf-8", "strict", "\\n")', True),
    "write_text without newline": ('p.write_text("x", encoding="utf-8")', False),
    "removeprefix": ('p.removeprefix("x")', True),
    "removesuffix": ('p.name.removesuffix("x")', True),
    "is_relative_to": ("p.is_relative_to(q)", True),
    "pandas": ('p.str.removeprefix("x")', False),
    "a plain function": ('removeprefix("x")', False),
}


@pytest.mark.parametrize(("call", "is_new"), _METHOD_CALLS.values(), ids=_METHOD_CALLS)
def test_a_new_method_on_a_variable_is_reported(tmp_path, monkeypatch, call, is_new):
    # vermin types a receiver only when it is a literal or an inline `Path(...)`: the break this gate was written for passed on `target_path.write_text(...)`
    monkeypatch.setattr(api_floor, "_vermin_available", lambda: True)
    monkeypatch.setattr(api_floor, "_run_vermin", lambda *args, **kwargs: [])
    root = _corpus(tmp_path, {"pyproject.toml": PYPROJECT, "a.py": f"def f(p, q):\n    {call}\n".encode()})
    assert [(f.path, f.line) for f in api_floor.find_api_floor(root, use_git=False)] == ([("a.py", 2)] if is_new else [])
    assert api_floor.find_api_floor(root, use_git=False, target="3.10") == []


def test_parse_vermin_output_handles_drive_letters_and_skips_summaries_and_python2_only():
    text = "\n".join(
        [
            r"C:\repo\a.py:5::!2:3.10:'pathlib.Path.write_text(newline)'",
            "/repo/b.py:9:11:!2:3.11:'tomllib' module",
            "/repo/c.py:7::2.0:!3:'long' member",
            "/repo/e.py:3::!2:3.12:'int.is_integer' member",
            "/repo/d.py:::!2:3.11:",
            ":::!2:3.11:",
            r"C:\repo\f.py:1::!2:3.12:generic class `class C[T]: ...`",
            "/repo/g.py:3::::long is a v2 feature",
        ]
    )
    assert api_floor.parse_vermin_output(text) == [
        (r"C:\repo\a.py", 5, "3.10", "'pathlib.Path.write_text(newline)'"),
        ("/repo/b.py", 9, "3.11", "'tomllib' module"),
        (r"C:\repo\f.py", 1, "3.12", "generic class `class C[T]: ...`"),
    ]


def test_target_from_pyproject(tmp_path):
    assert api_floor.target_from_pyproject(_corpus(tmp_path, {"pyproject.toml": PYPROJECT}) / "pyproject.toml") == "3.8"
    (tmp_path / "p2.toml").write_bytes(b'[project]\nrequires-python = "~=3.10, !=3.10.1"\n')
    assert api_floor.target_from_pyproject(tmp_path / "p2.toml") == "3.10"
    (tmp_path / "p3.toml").write_bytes(b'[project]\nname = "x"\n')
    with pytest.raises(CorpusError, match="no >= lower bound"):
        api_floor.target_from_pyproject(tmp_path / "p3.toml")


def test_without_vermin_the_gate_reports_it_and_never_passes(tmp_path, monkeypatch):
    root = _corpus(tmp_path, {"pyproject.toml": PYPROJECT, "pkg/a.py": b"x = 1\n"})
    monkeypatch.setattr(api_floor, "_vermin_available", lambda: False)
    found = api_floor.find_api_floor(root, use_git=False)
    assert [f.rule for f in found] == [api_floor.RULE_UNAVAILABLE]
    with pytest.raises(AssertionError, match="vermin is not installed"):
        api_floor.assert_api_floor(root, use_git=False)


def test_floor_and_unparsable_checks_come_before_vermin(tmp_path, monkeypatch):
    monkeypatch.setattr(api_floor, "_vermin_available", lambda: False)
    with pytest.raises(EmptyScanError):
        api_floor.find_api_floor(_corpus(tmp_path / "e", {"pyproject.toml": PYPROJECT}), use_git=False)
    broken = _corpus(tmp_path / "b", {"pyproject.toml": PYPROJECT, "broken.py": b"def (:\n", "ok.py": b"x = 1\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        api_floor.find_api_floor(broken, use_git=False)
    assert [f.rule for f in api_floor.find_api_floor(broken, use_git=False, allow_unparsed=True)] == [api_floor.RULE_UNAVAILABLE]


def test_findings_drop_guarded_lines_and_files_vermin_did_not_name(tmp_path):
    from py_ci_shared._core import scan_python

    root = _corpus(tmp_path, {"a.py": b"import sys\nif sys.version_info >= (3, 10):\n    new()\nnew()\n"})
    files = list(scan_python(root, use_git=False))
    path = str(files[0].path.resolve())
    hits = [(path, 3, "3.10", "'x'"), (path, 4, "3.10", "'x'"), (str(tmp_path / "elsewhere.py"), 1, "3.10", "'y'")]
    found = api_floor._findings(files, hits, "3.8")
    assert [(f.path, f.line) for f in found] == [("a.py", 4)]


class TestRealVermin:
    @pytest.fixture(autouse=True)
    def _need_vermin(self):
        pytest.importorskip("vermin")

    def test_reports_the_seed(self, tmp_path):
        root = _corpus(tmp_path, {"pyproject.toml": PYPROJECT, "seed.py": SEED})
        found = api_floor.find_api_floor(root, use_git=False)
        assert [(f.path, f.line, f.rule) for f in found] == [("seed.py", 5, api_floor.RULE)]
        assert "write_text(newline)" in found[0].message and "3.10" in found[0].message and "3.8" in found[0].message

    def test_negative_control_guarded_and_target_met(self, tmp_path):
        guarded = b'import sys\nfrom pathlib import Path\n\nif sys.version_info >= (3, 10):\n    Path("p").write_text("x", newline="\\n")\n'
        root = _corpus(tmp_path, {"pyproject.toml": PYPROJECT, "guarded.py": guarded})
        assert api_floor.find_api_floor(root, use_git=False) == []
        seed_root = _corpus(tmp_path / "s", {"pyproject.toml": PYPROJECT, "seed.py": SEED})
        assert api_floor.find_api_floor(seed_root, use_git=False, target="3.10") == []

    def test_a_bom_prefixed_file_is_reported_like_the_plain_one(self, tmp_path):
        plain = api_floor.find_api_floor(_corpus(tmp_path / "p", {"pyproject.toml": PYPROJECT, "seed.py": SEED}), use_git=False)
        bom = api_floor.find_api_floor(_corpus(tmp_path / "b", {"pyproject.toml": PYPROJECT, "seed.py": BOM + SEED}), use_git=False)
        assert bom == plain and len(plain) == 1

    def test_a_call_that_vermin_reports_itself_is_not_doubled(self, tmp_path):
        both = SEED + b'\n\ndef other(p):\n    p.write_text("x", newline="\\n")\n'
        found = api_floor.find_api_floor(_corpus(tmp_path, {"pyproject.toml": PYPROJECT, "seed.py": both}), use_git=False)
        assert [f.line for f in found] == [5, 9]
        assert found[0].message == found[1].message

    def test_annotations_are_not_evaluated(self, tmp_path):
        src = b"from __future__ import annotations\n\n\ndef f(x: list[int]) -> dict[str, int]:\n    return {}\n"
        assert api_floor.find_api_floor(_corpus(tmp_path, {"pyproject.toml": PYPROJECT, "a.py": src}), use_git=False) == []

    def test_assert_and_baseline(self, tmp_path):
        root = _corpus(tmp_path / "r", {"pyproject.toml": PYPROJECT, "seed.py": SEED})
        with pytest.raises(AssertionError, match="newer than requires-python"):
            api_floor.assert_api_floor(root, use_git=False)
        baseline = tmp_path / "baseline.json"
        Baseline(baseline, gate="api_floor").save(Baseline.count(api_floor.find_api_floor(root, use_git=False)))
        api_floor.assert_api_floor(root, use_git=False, baseline_path=baseline)

    def test_vermin_runs_in_this_process(self, tmp_path, monkeypatch):
        """As a command it started 16 processes for each run. One that could not start was replaced for ever, and the gate waited 30 minutes."""

        def refuse(*args, **kwargs):
            raise AssertionError("a process was started")

        for name in ("Popen", "run"):
            monkeypatch.setattr(subprocess, name, refuse)
        monkeypatch.setattr(multiprocessing.process.BaseProcess, "start", refuse)
        root = _corpus(tmp_path, {"pyproject.toml": PYPROJECT, **{f"m{i}.py": SEED + b"#" * i for i in range(3)}})
        assert [f.path for f in api_floor.find_api_floor(root, use_git=False)] == ["m0.py", "m1.py", "m2.py"]

    def test_a_deep_expression_is_judged_like_any_other_file(self, tmp_path):
        """vermin ended with a RecursionError, and its exit code is that of "violations found": this file and all behind it were clean, also in the cache."""
        limit = sys.getrecursionlimit()
        files = {"a.py": b"import tomllib\n", "m.py": b"import tomllib\nx = " + b" + ".join([b"a"] * 400) + b"\n", "z.py": b"import tomllib  # last\n"}
        root = _corpus(tmp_path, {"pyproject.toml": PYPROJECT, **files})
        assert [f.path for f in api_floor.find_api_floor(root, use_git=False)] == ["a.py", "m.py", "z.py"]
        assert sys.getrecursionlimit() == limit

    def test_a_file_with_an_invalid_escape_is_judged_where_warnings_are_errors(self, tmp_path):
        root = _corpus(tmp_path, {"pyproject.toml": PYPROJECT, "a.py": b"import tomllib\nPATTERN = '\\d'\n"})
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert [f.path for f in api_floor.find_api_floor(root, use_git=False)] == ["a.py"]

    @pytest.mark.parametrize("name, text", _VERMIN_SETTINGS)
    def test_the_settings_of_the_repository_for_vermin_do_not_count(self, tmp_path, monkeypatch, name, text):
        root = _corpus(tmp_path, {"pyproject.toml": PYPROJECT, "a.py": b"import tomllib\n", name: text.encode()})
        monkeypatch.chdir(root)
        assert [f.path for f in api_floor.find_api_floor(root, use_git=False)] == ["a.py"]

    @pytest.mark.skipif(sys.version_info < (3, 12), reason="an older Python cannot parse it")
    def test_a_class_with_a_type_parameter_is_reported(self, tmp_path):
        """The name of the feature has a colon in it, ``class C[T]: ...``, and the line was cut there."""
        found = api_floor.find_api_floor(_corpus(tmp_path, {"pyproject.toml": PYPROJECT, "a.py": b"class Box[T]:\n    pass\n"}), use_git=False)
        assert [(f.path, f.line) for f in found] == [("a.py", 1)] and "requires Python 3.12" in found[0].message

    @pytest.mark.parametrize("target", ["three", "3.x"])
    def test_a_floor_that_vermin_does_not_take_is_an_error(self, tmp_path, target):
        with pytest.raises((CorpusError, ValueError)):
            api_floor.find_api_floor(_corpus(tmp_path, {"a.py": b"import tomllib\n"}), use_git=False, target=target)


def test_the_result_directory_is_made_once_per_home_not_once_per_file(tmp_path, monkeypatch):
    """``_run_vermin`` asked for the directory for every file it keyed (a mkdir each, 3,600 times on mlframe)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    api_floor._result_dir_of.cache_clear()
    made: list[Path] = []
    real = Path.mkdir

    def counting(self, *args, **kwargs):
        if self.name == "vermin":
            made.append(self)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", counting)
    first = api_floor._result_dir()
    after_first = len(made)
    assert [api_floor._result_dir() for _ in range(5)] == [first] * 5
    assert len(made) == after_first
    api_floor._result_dir_of.cache_clear()


def test_a_file_is_keyed_from_the_shared_bytes_cache(tmp_path, monkeypatch):
    """The key reads the file's bytes, which the scan has already read."""
    import os
    import time

    from py_ci_shared._core import source

    monkeypatch.setattr(api_floor, "_load_result", lambda key: [])
    target = tmp_path / "m.py"
    target.write_bytes(b"x = 1\n")
    old = time.time() - 3600
    os.utime(target, (old, old))
    assert api_floor._run_vermin([str(target)], "3.8") == []
    assert str(target) in source._BYTES
