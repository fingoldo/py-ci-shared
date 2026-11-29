"""`source_text_claims` finds every spelling the four repos' own bans caught, and none of the legitimate reads.

Each positive case is a shape that got past at least one repository's copy of this rule; each negative case is
a read a careless rule would flag, which is how such a rule gets switched off.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from py_ci_shared._core import Baseline
from py_ci_shared.source_text_claims import REFRESH_FLAG, assert_no_new_source_text_claims, find_source_text_claims


@pytest.fixture(autouse=True)
def _refresh_may_grow(monkeypatch):
    """These tests seed and rewrite baselines; the shrink-only default has its own tests (test_core_baseline.py::TestShrinkOnlyRefresh)."""
    monkeypatch.setenv("PY_CI_SHARED_REFRESH_ALLOW_GROW", "1")


def _claims(tmp_path: Path, body: str, **kwargs):
    path = tmp_path / "test_probe.py"
    path.write_text(body, encoding="utf-8")
    return find_source_text_claims(path, **kwargs)


def _lines(tmp_path: Path, body: str, **kwargs) -> list[int]:
    return [c.line for c in _claims(tmp_path, body, **kwargs)]


class TestTheReaders:
    @pytest.mark.parametrize(
        "body",
        [
            "import inspect\ndef test_x():\n    assert 'x' in inspect.getsource(f)\n",
            "from inspect import getsource\ndef test_x():\n    assert 'x' in getsource(f)\n",
            "import inspect as i\ndef test_x():\n    src = i.getsource(f)\n    assert 'x' in src\n",
            "import inspect\ndef test_x():\n    lines, _ = inspect.getsourcelines(f)\n    assert 'x' in ''.join(lines)\n",
            "import ast\ndef test_x():\n    assert 'x' in ast.unparse(tree)\n",
            "import dis as d\ndef test_x():\n    assert 'LOAD' in d.code_info(f)\n",
            "def test_x():\n    assert 'x' in f.__code__.co_names\n",
        ],
        ids=["getsource", "bare getsource", "aliased", "getsourcelines", "unparse", "dis alias", "co_names"],
    )
    def test_each_reader_is_caught(self, tmp_path, body):
        assert _claims(tmp_path, body)


class TestSourceFilesReadTheLongWay:
    def test_a_dunder_file_read(self, tmp_path):
        body = "from pathlib import Path\nimport m\ndef test_x():\n    text = Path(m.__file__).read_text()\n    assert 'x' in text\n"
        assert _lines(tmp_path, body) == [5]

    def test_a_module_constant_holding_the_path(self, tmp_path):
        body = '_SCRIPT = ROOT / "scripts" / "verify.py"\n\ndef test_x():\n    text = _SCRIPT.read_text()\n    assert "x" in text\n'
        assert _lines(tmp_path, body) == [5]

    def test_a_glob_loop_variable(self, tmp_path):
        body = 'def test_x():\n    for path in ROOT.glob("*.py"):\n        text = path.read_text()\n        assert "x" not in text\n'
        assert _lines(tmp_path, body) == [4]

    def test_a_generator_over_a_glob(self, tmp_path):
        """glossum's test_saver_loads_ol_to_en_too joined a module family this way and the loop-only rule missed it."""
        body = 'def test_x():\n    src = "".join(p.read_text() for p in sorted(DIR.glob("tv*.py")))\n    assert "x" in src\n'
        assert _lines(tmp_path, body) == [3]

    def test_a_generator_over_a_non_source_glob(self, tmp_path):
        body = 'def test_x():\n    text = "".join(p.read_text() for p in DIR.glob("*.json"))\n    assert "x" in text\n'
        assert _lines(tmp_path, body) == []

    def test_a_sql_file_counts_as_source(self, tmp_path):
        body = 'def test_x():\n    sql = (SQL_DIR / "q.sql").read_text()\n    assert "ORDER BY" in sql\n'
        assert _lines(tmp_path, body) == [3]

    def test_sql_can_be_excluded(self, tmp_path):
        body = 'def test_x():\n    sql = (SQL_DIR / "q.sql").read_text()\n    assert "ORDER BY" in sql\n'
        assert _lines(tmp_path, body, treat_sql_as_source=False) == []

    def test_open_then_read(self, tmp_path):
        body = 'def test_x():\n    with open("pkg/mod.py") as fh:\n        src = fh.read()\n    assert "x" in src\n'
        assert _lines(tmp_path, body) == [4]


class TestTheTextTravels:
    def test_a_derived_slice(self, tmp_path):
        """Only production_scrapers' own script saw this; the text is still source after the slice."""
        body = 'import inspect\ndef test_x():\n    src = inspect.getsource(m)\n    block = src[src.index("def f"):]\n    assert "return 1" in block\n'
        assert _lines(tmp_path, body) == [5]

    def test_a_reader_helper(self, tmp_path):
        """Only mlframe's scanner followed this; it put 322 assertions one level out of every other rule."""
        body = 'def _read(rel):\n    return (ROOT / rel).read_text()\n\ndef test_x():\n    src = _read("pkg/mod.py")\n    assert "x" in src\n'
        assert _lines(tmp_path, body) == [6]

    def test_a_position_comparison(self, tmp_path):
        body = 'import inspect\ndef test_x():\n    src = inspect.getsource(m)\n    assert src.find("a") < src.find("b")\n'
        assert _lines(tmp_path, body) == [4]

    @pytest.mark.parametrize("check", ["assert m", "assert m is not None", "assert (m := re.search('x', src))"])
    def test_a_regex_match_over_source(self, tmp_path, check):
        """glossum's test_update_includes_source_word_match asserted a bare match object and was not flagged."""
        body = f"import inspect, re\ndef test_x():\n    src = inspect.getsource(mod)\n    m = re.search('x', src)\n    {check}\n"
        assert _lines(tmp_path, body) == [5]

    def test_a_regex_match_over_rendered_output(self, tmp_path):
        body = "import re\ndef test_x():\n    m = re.search('x', render())\n    assert m\n"
        assert _lines(tmp_path, body) == []

    def test_an_if_fail_guard(self, tmp_path):
        body = 'import inspect, pytest\ndef test_x():\n    src = inspect.getsource(m)\n    if "x" not in src:\n        pytest.fail("gone")\n'
        assert _lines(tmp_path, body) == [4]


class TestWhatIsNotAClaim:
    def test_a_name_in_another_function_does_not_leak(self, tmp_path):
        body = 'import inspect\ndef test_a():\n    src = inspect.getsource(m)\n\ndef test_b():\n    src = render()\n    assert "x" in src\n'
        assert _lines(tmp_path, body) == []

    def test_parsing_source_is_how_meta_linters_work(self, tmp_path):
        body = "import ast\ndef test_x():\n    tree = ast.parse(Path(m.__file__).read_text())\n    assert any(isinstance(n, ast.Try) for n in ast.walk(tree))\n"
        assert _lines(tmp_path, body) == []

    @pytest.mark.parametrize("name", ["README.md", "config.toml", "cache.json", "prompt.txt"])
    def test_reading_a_non_source_file_next_to_dunder_file(self, tmp_path, name):
        body = f'def test_x():\n    text = (Path(__file__).parent / "{name}").read_text()\n    assert "x" in text\n'
        assert _lines(tmp_path, body) == []

    def test_calling_the_bound_name_is_behaviour(self, tmp_path):
        body = 'import inspect\ndef test_x():\n    fn = inspect.getsource\n    assert fn("x") == "y"\n'
        assert _lines(tmp_path, body) == []

    def test_a_reader_without_a_content_check(self, tmp_path):
        body = "import inspect\ndef test_x():\n    assert inspect.getsource(f)\n"
        assert _lines(tmp_path, body) == []


class TestReadMode:
    def test_every_source_read_is_reported_asserted_or_not(self, tmp_path):
        body = 'import inspect\ndef test_x():\n    src = inspect.getsource(m)\n    text = (ROOT / "x.py").read_text()\n    doc = (ROOT / "README.md").read_text()\n'
        assert _lines(tmp_path, body, mode="read") == [3, 4]

    def test_parsing_a_file_whose_path_is_a_parameter(self, tmp_path):
        """dashboard's `_names_in(path)` got its path from a caller's glob loop; only the parse said it was Python."""
        body = 'import ast\ndef _names_in(path):\n    tree = ast.parse(path.read_text(encoding="utf-8"))\n    return tree\n'
        assert _lines(tmp_path, body, mode="read") == [3]

    def test_parsing_a_file_from_a_helper_built_list(self, tmp_path):
        """realtime_applications' worker parity test iterated a list another function built from rglob."""
        body = 'import ast\ndef test_x():\n    for f in _unit_files():\n        tree = ast.parse(f.read_text(encoding="utf-8"))\n'
        assert _lines(tmp_path, body, mode="read") == [4]

    def test_parsing_is_still_not_an_assertion(self, tmp_path):
        body = "import ast\ndef test_x():\n    tree = ast.parse(path.read_text())\n    assert any(isinstance(n, ast.Try) for n in ast.walk(tree))\n"
        assert _lines(tmp_path, body) == []

    def test_parsing_a_string_literal_is_not_a_read(self, tmp_path):
        body = 'import ast\ndef test_x():\n    tree = ast.parse("x = 1")\n'
        assert _lines(tmp_path, body, mode="read") == []


class TestTheRatchet:
    def _tree(self, tmp_path):
        (tmp_path / "tests").mkdir()
        bad = tmp_path / "tests" / "test_bad.py"
        bad.write_text('import inspect\ndef test_x():\n    assert "x" in inspect.getsource(f)\n', encoding="utf-8")
        good = tmp_path / "tests" / "test_good.py"
        good.write_text("def test_y():\n    assert f() == 1\n", encoding="utf-8")
        return [bad, good]

    def test_a_new_claim_fails(self, tmp_path):
        with pytest.raises(pytest.fail.Exception, match=re.escape("test_bad.py::test_x")):
            assert_no_new_source_text_claims(self._tree(tmp_path), tmp_path)

    def test_an_allowlisted_file_passes_and_a_stale_one_fails(self, tmp_path):
        files = self._tree(tmp_path)
        assert_no_new_source_text_claims(files, tmp_path, allowlist={"tests/test_bad.py": "a meta-test that bans a pattern must read source"})
        with pytest.raises(pytest.fail.Exception, match="no longer read source"):
            assert_no_new_source_text_claims(files, tmp_path, allowlist={"tests/test_good.py": "this entry names a file with no claim at all"})

    def test_a_baseline_accepts_debt_and_fails_when_it_drains(self, tmp_path):
        files = self._tree(tmp_path)
        baseline = tmp_path / "baseline.json"
        baseline.write_text(json.dumps(["tests/test_bad.py::test_x::getsource()"]), encoding="utf-8")
        assert_no_new_source_text_claims(files, tmp_path, baseline_path=baseline)
        baseline.write_text(json.dumps(["tests/test_bad.py::test_x::getsource()", "tests/test_gone.py::test_z::getsource()"]), encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match=re.escape("test_gone.py")):
            assert_no_new_source_text_claims(files, tmp_path, baseline_path=baseline)

    def test_a_missing_baseline_fails_and_only_a_refresh_writes_it(self, tmp_path, monkeypatch):
        baseline = tmp_path / "baseline.json"
        files = self._tree(tmp_path)
        with pytest.raises(pytest.fail.Exception, match="does not exist"):
            assert_no_new_source_text_claims(files, tmp_path, baseline_path=baseline)
        assert not baseline.exists()
        monkeypatch.setenv("PY_CI_SHARED_REFRESH", "source-text")
        with pytest.raises(pytest.skip.Exception):
            assert_no_new_source_text_claims(files, tmp_path, baseline_path=baseline)
        monkeypatch.delenv("PY_CI_SHARED_REFRESH")
        assert sorted(Baseline(baseline, gate="source-text").load()[0].items()) == [("tests/test_bad.py::test_x::getsource()", 1)]
        assert_no_new_source_text_claims(files, tmp_path, baseline_path=baseline)

    def test_more_claims_of_the_same_key_are_new(self, tmp_path):
        files = self._tree(tmp_path)
        baseline = tmp_path / "baseline.json"
        baseline.write_text(json.dumps(["tests/test_bad.py::test_x::getsource()"]), encoding="utf-8")
        body = "import inspect\ndef test_x():\n" + "".join(f"    assert '{i}' in inspect.getsource(f)\n" for i in range(6))
        files[0].write_text(body, encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match="5 more than the 1 accepted"):
            assert_no_new_source_text_claims(files, tmp_path, baseline_path=baseline)

    def test_the_refresh_is_read_from_the_pytest_config(self, tmp_path):
        import types

        baseline = tmp_path / "baseline.json"

        class _Config:
            def getoption(self, name):
                return name == REFRESH_FLAG

        with pytest.raises(pytest.skip.Exception):
            assert_no_new_source_text_claims(self._tree(tmp_path), tmp_path, baseline_path=baseline, request=types.SimpleNamespace(config=_Config()))
        assert baseline.exists()

    def test_an_unparsable_or_undecodable_file_fails_and_the_floor_counts_checked_files(self, tmp_path):
        files = self._tree(tmp_path)
        broken = tmp_path / "tests" / "test_broken.py"
        broken.write_text("import inspect\ndef test_x(:\n    assert 'x' in inspect.getsource(f)\n", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match=r"test_broken\.py"):
            assert_no_new_source_text_claims([*files, broken], tmp_path, allowlist={"tests/test_bad.py": "a meta-test that bans a pattern must read source"})
        cp = tmp_path / "tests" / "test_cp.py"
        cp.write_bytes("# \u0442\u0435\u0441\u0442\n".encode("cp1251"))
        with pytest.raises(pytest.fail.Exception, match="lost its subject"):
            assert_no_new_source_text_claims([broken, cp], tmp_path, min_files=1)

    def test_the_floor(self, tmp_path):
        with pytest.raises(pytest.fail.Exception, match="lost its subject"):
            assert_no_new_source_text_claims(self._tree(tmp_path), tmp_path, min_files=5)

    def test_an_allowlist_reason_must_say_something(self, tmp_path):
        with pytest.raises(pytest.fail.Exception, match="no reason"):
            assert_no_new_source_text_claims(self._tree(tmp_path), tmp_path, allowlist={"tests/test_bad.py": "ok"})

    def test_the_refresh_flag_is_named(self):
        assert REFRESH_FLAG.startswith("--refresh-")


def test_source_accumulated_with_augassign_is_tainted(tmp_path):
    """``src += mod.read_text()`` binds source text as surely as ``src = mod.read_text()`` does.

    Without the AugAssign leg the accumulate-then-assert shape passed the gate: a test that read four production modules
    into one string and asserted that a comment marker was in it reported no claim at all.
    """
    f = tmp_path / "t.py"
    f.write_text(
        "\n".join(
            [
                "from pathlib import Path",
                "",
                "import mypkg",
                "",
                "",
                "def test_marker_is_present():",
                "    root = Path(mypkg.__file__).resolve().parent",
                "    src = ''",
                "    for name in ('a.py', 'b.py'):",
                "        mod = root / name",
                "        src += mod.read_text(encoding='utf-8')",
                "    assert 'XGB cat dtype coercion' in src",
                "",
            ]
        ),
        encoding="utf-8",
    )
    claims = find_source_text_claims(f)
    assert [(c.function, c.kind) for c in claims] == [("test_marker_is_present", "text held in `src`")]


class TestResolutionFixturesAndClosures:
    def test_an_aliased_getsource_is_a_claim(self, tmp_path):
        assert _lines(tmp_path, "from inspect import getsource as gs\ndef test_x():\n    assert 'x' in gs(f)\n") == [3]

    def test_dis_functions_imported_by_name(self, tmp_path):
        body = "from dis import get_instructions\ndef test_x():\n    assert 'LOAD_GLOBAL' in [i.opname for i in get_instructions(f)]\n"
        assert _lines(tmp_path, body) == [3]

    def test_a_same_file_fixture_that_returns_source_taints_the_test(self, tmp_path):
        body = (
            "import inspect\nimport pytest\n\n@pytest.fixture\ndef src():\n    return inspect.getsource(mod)\n\n"
            "def test_x(src):\n    assert 'retry' in src\n\ndef test_y(other):\n    assert 'retry' in other\n"
        )
        assert _lines(tmp_path, body) == [9]

    def test_a_yield_fixture_too(self, tmp_path):
        body = "import inspect\nimport pytest\n\n@pytest.fixture\ndef src():\n    yield inspect.getsource(mod)\n\ndef test_x(src):\n    assert 'retry' in src\n"
        assert _lines(tmp_path, body) == [9]

    def test_a_closure_sees_the_outer_source_text(self, tmp_path):
        body = "import inspect\ndef test_x():\n    src = inspect.getsource(mod)\n    def check():\n        assert 'retry' in src\n    check()\n"
        claims = _claims(tmp_path, body)
        assert [(c.line, c.function) for c in claims] == [(5, "check")]

    def test_an_unrelated_local_named_like_a_reader_alias_is_not_a_claim(self, tmp_path):
        assert _lines(tmp_path, "def gs(x):\n    return str(x)\n\ndef test_x():\n    assert 'x' in gs(f)\n") == []

    def test_a_bom_file_is_read_and_a_broken_one_raises(self, tmp_path):
        path = tmp_path / "test_bom.py"
        path.write_bytes(b"\xef\xbb\xbfimport inspect\ndef test_x():\n    assert 'x' in inspect.getsource(f)\n")
        assert [c.line for c in find_source_text_claims(path)] == [3]
        broken = tmp_path / "test_broken.py"
        broken.write_text("import inspect\ndef (:\n", encoding="utf-8")
        from py_ci_shared._core import SourceError

        with pytest.raises(SourceError):
            find_source_text_claims(broken)


def test_a_deserialised_report_keyed_by_py_paths_is_data_not_source(tmp_path):
    body = (
        "import json\nfrom pathlib import Path\n\n\n"
        "def _load(cov_json_path):\n    data = json.loads(cov_json_path.read_text(encoding='utf-8'))\n"
        "    return {k: set(v['executed_lines']) for k, v in data['files'].items()}\n\n\n"
        "def _read(rel):\n    return Path(rel).read_text()\n\n\n"
        "def test_report(tmp_path):\n    p = tmp_path / 'cov.json'\n    p.write_text(json.dumps({'files': {'src/a.py': {'executed_lines': [1]}}}))\n"
        "    covered = _load(p)\n    assert covered['src/a.py'] == {1}\n\n\n"
        "def test_source():\n    src = _read('pkg/mod.py')\n    assert 'def f' in src\n"
    )
    assert [c.function for c in _claims(tmp_path, body)] == ["test_source"]


class TestAParsedFixtureIsNotSourceText:
    """A name that the assertion itself subscripts by a string key, or calls ``.get`` / ``.items`` on, is a mapping, never text."""

    FIXTURE = "from pathlib import Path\n\n_FIXTURE = Path('pkg/mod.py').read_text()\n\n\n"

    def test_a_string_keyed_subscript_of_a_parser_result_is_not_a_text_claim(self, tmp_path):
        body = self.FIXTURE + "def test_x():\n    front = parse_jats_front(_FIXTURE)\n    assert front['pmid'] == '30535444'\n"
        assert _lines(tmp_path, body) == []

    def test_get_on_a_parser_result_is_not_a_text_claim(self, tmp_path):
        body = self.FIXTURE + "def test_x():\n    row = parse_jats_front(_FIXTURE)\n    assert row.get('doi') == '10.1/x'\n"
        assert _lines(tmp_path, body) == []

    def test_a_substring_check_on_the_same_text_is_still_a_claim(self, tmp_path):
        body = self.FIXTURE + "def test_x():\n    text = _FIXTURE\n    assert 'def f' in text\n"
        assert _lines(tmp_path, body) != []

    def test_an_integer_subscript_of_text_is_still_a_claim(self, tmp_path):
        body = self.FIXTURE + "def test_x():\n    text = _FIXTURE\n    assert text[0] == 'd'\n"
        assert _lines(tmp_path, body) != []


class TestADataFixtureIsNotSource:
    """A fixture whose path ends in a data suffix is data, however its path is built; the same read of a ``.py`` file is source."""

    HEAD = "from pathlib import Path\n_R = (Path(__file__).parent / 'fixtures' / '{name}').read_{mode}()\n\n\n"

    @pytest.mark.parametrize("name", ["sample.xml", "table.tsv", "terms.obo", "graph.ttl", "page.svg"])
    def test_a_substring_check_on_a_data_fixture_is_not_a_claim(self, tmp_path, name):
        body = self.HEAD.format(name=name, mode="text") + "def test_a():\n    assert 'Creative' in _R\n"
        assert _lines(tmp_path, body) == []

    def test_the_same_read_of_a_python_file_is_a_claim(self, tmp_path):
        body = self.HEAD.format(name="mod.py", mode="text") + "def test_a():\n    assert 'def f' in _R\n"
        assert _lines(tmp_path, body) != []


class TestAProjectsOwnJsonWrapperIsADeserialiser:
    """``from pkg import _json as json`` is still json: what ``loads`` returns is data, not the text it was given."""

    HEAD = "from pathlib import Path\nfrom pkg import _json as json\n\n\ndef _read(path: Path):\n    return json.loads(path.read_text(encoding='utf-8'))\n\n\n"

    def test_a_helper_returning_the_wrapper_result_is_not_a_reader(self, tmp_path):
        body = self.HEAD + "def test_x(tmp_path):\n    after = _read(tmp_path / 'labels.json')\n    assert 'MONDO:1' in after\n"
        assert _lines(tmp_path, body) == []

    def test_a_wrapper_named_for_another_format_is_not_special(self, tmp_path):
        body = (
            "from pathlib import Path\nfrom pkg import fileio as json\n\n\n"
            "def _read(path: Path):\n    return json.loads(path.read_text(encoding='utf-8'))\n\n\n"
            "def test_x(tmp_path):\n    after = _read(Path('pkg/mod.py'))\n    assert 'def f' in after\n"
        )
        assert _lines(tmp_path, body) != []


class TestAGoldenComparisonMeasuresTheFunction:
    """``load_record(target) == payload`` compares a function's result with a value read earlier; it says nothing about the text."""

    HEAD = "from pathlib import Path\n\n\ndef test_x(tmp_path):\n    payload = Path('pkg/mod.py').read_text()\n"

    def test_a_call_result_equal_to_the_read_value_is_not_a_claim(self, tmp_path):
        body = self.HEAD + "    assert load_record(tmp_path, 'k') == payload\n"
        assert _lines(tmp_path, body) == []

    def test_the_value_equal_to_a_call_result_is_not_a_claim(self, tmp_path):
        body = self.HEAD + "    assert payload == load_record(tmp_path, 'k')\n"
        assert _lines(tmp_path, body) == []

    def test_a_call_that_takes_the_text_is_still_a_claim(self, tmp_path):
        body = self.HEAD + "    assert normalise(payload) == payload\n"
        assert _lines(tmp_path, body) != []

    def test_a_text_method_of_the_value_is_still_a_claim(self, tmp_path):
        body = self.HEAD + "    assert payload.strip() == 'def f(): pass'\n"
        assert _lines(tmp_path, body) != []

    def test_a_comparison_with_a_literal_is_still_a_claim(self, tmp_path):
        body = self.HEAD + "    assert payload == 'def f(): pass'\n"
        assert _lines(tmp_path, body) != []


class TestArbitraryFileReads:
    """A file read through a path the detector cannot place is judged by how its text is checked."""

    @pytest.mark.parametrize(
        "body",
        [
            "def test_x(p):\n    assert p.read_text().find('token') > 10\n",
            "def test_x(p):\n    text = p.read_text()\n    assert text.index('token') == 42\n",
            "def test_x(p):\n    text = p.read_text()\n    pos = text.rfind('return')\n    assert pos > 0\n",
            "def test_x(p):\n    assert 'def helper(' in p.read_text()\n",
            "def test_x(root, name):\n    src = (root / name).read_text()\n    assert 'self._cache' in src\n",
            "def test_x(p):\n    assert open(p).read().count('import os') == 1\n",
            "def _where(p):\n    return p.read_text().find('x = 1')\n",
        ],
        ids=["inline find", "bound index", "position via a name", "code-like in", "code-like self attr", "open().read() count", "returned position"],
    )
    def test_position_and_code_like_checks_are_claims(self, tmp_path, body):
        assert _claims(tmp_path, body)

    @pytest.mark.parametrize(
        "body",
        [
            "def test_x(p):\n    content = p.read_text()\n    assert 'PROMPT TEXT' in content\n",
            "import re\ndef test_x(p):\n    text = p.read_text()\n    m = re.search(r'version = \"(.*)\"', text)\n    assert m is not None\n",
            "def test_x(tmp_path):\n    out = tmp_path / 'gen'\n    run(out)\n    assert 'def main(' in out.read_text()\n",
            "README = ROOT / 'README.md'\ndef test_x():\n    assert 'foo(' in README.read_text()\n",
            "import json\ndef test_x(p):\n    assert 'def x(' in json.loads(p.read_text())\n",
            "def test_x(p):\n    text = p.read_text()\n    assert len(text.splitlines()) < 50\n",
        ],
        ids=["prose literal", "regex extraction", "tmp_path output", "data-suffix constant", "deserialised", "line count"],
    )
    def test_data_reads_and_prose_checks_are_not(self, tmp_path, body):
        assert _claims(tmp_path, body) == []

    def test_a_name_bound_to_an_in_check_over_source_is_a_claim(self, tmp_path):
        body = "import inspect\ndef test_x():\n    found = 'x' in inspect.getsource(f)\n    assert found\n"
        assert _lines(tmp_path, body) == [4]


class TestALineMarkerExemptsOnlyItsOwnCheck:
    """A justified per-line ``audit-exempt: source_text_assertion`` on the flagged assert, the same rule the code_audit
    scanners honour. It must not exempt a line on a short reason or on a marker for another check."""

    HEAD = "from pathlib import Path\n\n\ndef test_x(tmp_path):\n    payload = Path('pkg/mod.py').read_text()\n"
    FLAGGED = "    assert payload.strip() == 'def f(): pass'"

    def test_a_justified_marker_on_the_flagged_line_exempts_it(self, tmp_path):
        body = self.HEAD + self.FLAGGED + "  # audit-exempt: source_text_assertion -- the fixture text is the subject of this check\n"
        assert _lines(tmp_path, body) == []

    def test_a_short_reason_does_not_exempt(self, tmp_path):
        body = self.HEAD + self.FLAGGED + "  # audit-exempt: source_text_assertion -- short\n"
        assert _lines(tmp_path, body) != []

    def test_a_marker_for_another_check_does_not_exempt(self, tmp_path):
        body = self.HEAD + self.FLAGGED + "  # audit-exempt: assert_in_loop -- a long enough reason for some other check\n"
        assert _lines(tmp_path, body) != []


class TestAMatchComprehensionIsStructureNotText:
    """``{m.group(1) for m in PAT.finditer(path.read_text())}`` yields the names a regex extracted, not the text. Only the
    iterator's matches reach the comprehension's result, so a claim about that set measures the extraction."""

    HEAD = "import re\nfrom pathlib import Path\nSCHEMA = Path('storage/schema.sql')\n\n\ndef test_x():\n"

    def test_a_set_of_names_matched_out_of_a_schema_is_not_a_claim(self, tmp_path):
        body = self.HEAD + "    known = {m.group(1) for m in re.finditer(r'CREATE TABLE ([a-z_]+)', SCHEMA.read_text())}\n    assert 'llm' in known\n"
        assert _lines(tmp_path, body) == []

    def test_the_names_accumulated_by_augassign_are_not_a_claim(self, tmp_path):
        body = self.HEAD + (
            "    known = set()\n    known |= {m.group(1).lower() for m in re.finditer(r'CREATE TABLE ([a-z_]+)', SCHEMA.read_text())}\n"
            "    assert 'llm' in known\n"
        )
        assert _lines(tmp_path, body) == []

    def test_the_text_itself_is_still_a_claim(self, tmp_path):
        body = self.HEAD + "    text = SCHEMA.read_text()\n    assert 'CREATE TABLE llm' in text\n"
        assert _lines(tmp_path, body) != []

    def test_lines_of_the_text_are_still_a_claim(self, tmp_path):
        body = self.HEAD + "    lines = {ln for ln in SCHEMA.read_text().splitlines()}\n    assert 'CREATE TABLE llm' in lines\n"
        assert _lines(tmp_path, body) != []


class TestAFunctionsOutputEqualToTheSourceFileIsNotAClaim:
    """``closure(p)[k] == Path("pkg/mod.py").read_bytes()`` checks what the function returns against the file's own bytes."""

    HEAD = "from pathlib import Path\n\n\ndef test_x(tmp_path):\n"

    def test_a_call_result_equal_to_a_fresh_read_of_the_source_is_not_a_claim(self, tmp_path):
        body = self.HEAD + "    assert closure(tmp_path)['pkg/mod.py'] == Path('pkg/mod.py').read_bytes()\n"
        assert _lines(tmp_path, body) == []

    def test_the_read_on_the_left_is_not_a_claim_either(self, tmp_path):
        body = self.HEAD + "    assert Path('pkg/mod.py').read_text() == closure(tmp_path)\n"
        assert _lines(tmp_path, body) == []

    def test_a_call_that_takes_the_read_text_is_still_a_claim(self, tmp_path):
        body = self.HEAD + "    assert normalise(Path('pkg/mod.py').read_bytes()) == b'x'\n"
        assert _lines(tmp_path, body) != []

    def test_a_literal_against_a_read_is_still_a_claim(self, tmp_path):
        body = self.HEAD + "    assert 'def f' == Path('pkg/mod.py').read_text()\n"
        assert _lines(tmp_path, body) != []

    def test_a_key_of_a_mapping_a_call_returned_is_not_a_claim(self, tmp_path):
        body = self.HEAD + "    contents = closure(tmp_path)\n    assert contents['pkg/mod.py'] == Path('pkg/mod.py').read_bytes()\n"
        assert _lines(tmp_path, body) == []


class TestAParsedArgumentDoesNotCarryTheText:
    """A text argument that a same-file function only hands to an AST parser does not make the call's result source text."""

    HELPER = (
        "import ast\n"
        "from pathlib import Path\n"
        "def orm_reads(source, table_of):\n"
        "    tree = ast.parse(source)\n"
        "    return {table_of[n.id] for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id in table_of}\n"
    )

    def test_a_table_name_found_by_parsing_a_file_is_not_a_source_text_claim(self, tmp_path):
        body = self.HELPER + (
            "def _scan():\n"
            "    read = set()\n"
            "    for py in Path('pkg').rglob('*.py'):\n"
            "        src = py.read_text(encoding='utf-8')\n"
            "        read |= orm_reads(src, {})\n"
            "    return read\n"
            "def test_x():\n"
            "    read = _scan()\n"
            "    assert 'sense_frames' in read\n"
        )
        assert _lines(tmp_path, body) == []

    def test_a_real_read_through_the_same_helper_is_still_a_claim(self, tmp_path):
        body = self.HELPER + "def test_x():\n    read = orm_reads(Path('mod.py').read_text(encoding='utf-8'), {})\n    assert 'sense_frames' in read\n"
        assert _lines(tmp_path, body) != []

    def test_a_helper_that_returns_a_slice_of_its_text_still_carries_it(self, tmp_path):
        body = (
            "from pathlib import Path\n"
            "def head(src):\n"
            "    return src[:3]\n"
            "def test_x():\n"
            "    chunk = head(Path('mod.py').read_text(encoding='utf-8'))\n"
            "    assert 'x' in chunk\n"
        )
        assert _lines(tmp_path, body) != []


def test_no_statement_and_no_body_is_walked_twice_for_one_file(tmp_path, monkeypatch):
    """``_path_names`` runs once per scope for each of its callers (module, helpers, fixtures, nested scopes) and every name analysis re-reads the same body: each statement is walked once per detector."""
    from py_ci_shared import source_text_claims as module

    seen: "list[tuple[int, ...]]" = []
    real = module._walk_scope

    def recording(body):
        body = list(body)
        seen.append(tuple(id(stmt) for stmt in body))
        return real(body)

    monkeypatch.setattr(module, "_walk_scope", recording)
    body = """
from pathlib import Path

ROOT = Path(__file__).parent
SRC = ROOT / "mod.py"


def _read(name):
    path = ROOT / name
    return path.read_text()


@pytest.fixture
def text():
    return SRC.read_text()


def test_a(text):
    src = _read("mod.py")
    other = src.upper()
    assert "def f" in other
    assert "class C" in text


def test_b():
    path = SRC
    data = path.read_text()
    assert "x" in data
"""
    assert [c.function for c in _claims(tmp_path, body)] == ["test_a", "test_a", "test_b"]
    assert len(seen) == len(set(seen))
    assert all(len(key) == 1 for key in seen)  # statements are walked one at a time; a body's list is their concatenation


def test_a_bodys_scope_nodes_equal_the_walk_of_the_body(tmp_path):
    import ast

    from py_ci_shared import source_text_claims as module

    tree = ast.parse(
        "\n".join(
            [
                "import os",
                "class C:",
                "    x = 1",
                "def f(a):",
                "    b = a",
                "    if b:",
                "        c = [i for i in b]",
                "    return c",
                "with open('p') as h:",
                "    h.read()",
            ]
        )
    )
    det = module._Detector(tree, readers=frozenset({"read_text"}), treat_sql_as_source=True, follow_helpers=False)
    for body in (tree.body, tree.body[2].body, tree.body[1].body, tree.body[:1], []):
        assert det._scope_nodes(body) == list(module._walk_scope(body))
