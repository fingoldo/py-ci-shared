"""_pytest_config: which configuration, conftests and test files a pytest command line loads, held against pytest itself."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from py_ci_shared._ci_install_parts import Repo
from py_ci_shared._core import Finding, parse_source
from py_ci_shared._import_guards import Env, ModuleReader, read_module
from py_ci_shared._pytest_config import Collection, PytestReader, read_arguments
from py_ci_shared._shell_words import unknown

pytestmark = pytest.mark.xdist_group("pytest_config")  # the fixture that runs pytest on every case takes half a minute: once, not in each worker

_TREE = (
    "tests/conftest.py tests/test_a.py tests/helper.py tests/unit/conftest.py tests/unit/test_b.py tests/unit/later_test.py tests/unit/my_conftest.py"
    " tests/unit/deep/conftest.py tests/unit/deep/test_c.py tests/live/conftest.py tests/live/test_live.py src/pkg/__init__.py src/pkg/mod.py"
    " src/pkg/test_inside.py other/test_o.py other/check_x.py perf/conftest.py perf/bench_a.py perf/test_p.py"
).split()


@dataclass(frozen=True)
class _Case:
    name: str
    args: str
    files: "dict[str, str]" = field(default_factory=dict)  # beside the empty ones of _TREE
    cwd: str = "."
    addopts: str = ""  # PYTEST_ADDOPTS
    unregistered: "tuple[str, ...]" = ()  # conftests that run and skip: pytest keeps no plugin of them, so its own list lacks them


_CASES = [
    _Case("bare", ""),
    _Case("bare, testpaths", "", files={"pytest.ini": "[pytest]\ntestpaths = tests\n"}),
    _Case("bare, two testpaths", "", files={"pytest.ini": "[pytest]\ntestpaths = tests/unit other\n"}),
    _Case("bare, testpaths by glob", "", files={"pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests/*/deep", "oth*"]\n'}),
    _Case("bare, testpaths match nothing", "", files={"pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["nowhere"]\n'}),
    _Case("bare in a folder below", "", files={"pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["other"]\n'}, cwd="tests"),
    _Case(
        "bare in a folder with its own ini",
        "",
        files={"pytest.ini": "[pytest]\ntestpaths = other\n", "tests/pytest.ini": "[pytest]\ntestpaths = unit\n"},
        cwd="tests",
    ),
    _Case("a folder", "tests"),
    _Case("a file", "tests/unit/test_b.py"),
    _Case("a node", "tests/unit/test_b.py::test_x", files={"tests/unit/test_b.py": "def test_x():\n    pass\n"}),
    _Case("a file with another name", "other/check_x.py"),
    _Case("two paths", "tests/unit other"),
    _Case("options with values", "-q -k tests -m 'not slow' --tb short --maxfail 2 other", files={"pytest.ini": "[pytest]\nmarkers = slow: x\n"}),
    _Case("a value that is a folder", "-k other tests/unit"),
    _Case("ignore a folder", "tests --ignore=tests/live"),
    _Case("ignore a folder, two words", "tests --ignore tests/live"),
    _Case("ignore a file", "tests --ignore=tests/unit/test_b.py"),
    _Case("ignore a conftest", "tests --ignore=tests/conftest.py"),
    _Case("ignore the folder that is given", "tests/unit --ignore=tests/unit"),
    _Case("ignore one of the given folders", "tests/unit/test_b.py --ignore=tests/live tests/live"),
    _Case("ignore the file that is given", "tests/unit/test_b.py --ignore=tests/unit/test_b.py"),
    _Case("ignore above the given folder", "tests/unit/deep --ignore=tests/unit"),
    _Case("ignore above the given file", "tests/unit/test_b.py --ignore=tests/unit"),
    _Case("ignore-glob files", "tests --ignore-glob=tests/*/test_*.py"),
    _Case("ignore-glob a folder", "tests --ignore-glob='*/live'"),
    _Case("ignore-glob names", "tests --ignore-glob='**/test_b.py'"),
    _Case("ignore-glob relative to the folder", "unit --ignore-glob='unit/deep*'", cwd="tests"),
    _Case("deselect loads the file", "tests/unit --deselect tests/unit/test_b.py"),
    _Case("addopts ignore", "", files={"pytest.ini": "[pytest]\ntestpaths = tests\naddopts = -q --ignore=tests/live\n"}),
    _Case("addopts as list", "", files={"pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\naddopts = ["-q", "--ignore=tests/live"]\n'}),
    _Case("addopts with a path", "", files={"pytest.ini": "[pytest]\ntestpaths = tests\naddopts = other\n"}),
    _Case("addopts with a path and an argument", "tests/unit", files={"pytest.ini": "[pytest]\naddopts = other\n"}),
    _Case("environment ignore", "tests", addopts="--ignore=tests/live"),
    _Case("environment path", "", files={"pytest.ini": "[pytest]\ntestpaths = tests\n"}, addopts="other"),
    _Case("python_files", "", files={"pytest.ini": "[pytest]\npython_files = check_*.py\n"}),
    _Case("python_files, two", "", files={"pyproject.toml": '[tool.pytest.ini_options]\npython_files = ["check_*.py", "bench_*.py"]\n'}),
    _Case("python_files with a path", "", files={"pytest.ini": "[pytest]\npython_files = unit/*.py\n"}),
    _Case("norecursedirs", "", files={"pytest.ini": "[pytest]\nnorecursedirs = live perf\n"}),
    _Case("norecursedirs, the folder given", "tests/live", files={"pytest.ini": "[pytest]\nnorecursedirs = live perf\n"}),
    _Case("norecursedirs with a path", "", files={"pytest.ini": "[pytest]\nnorecursedirs = tests/live\n"}),
    _Case("build is not entered", "", files={"build/test_bb.py": "", "tests/dist/test_dd.py": "", "tests/x.egg/test_ee.py": "", ".hid/test_hh.py": ""}),
    _Case("a virtual environment", "", files={"myenv/pyvenv.cfg": "", "myenv/test_vv.py": "", "myenv/conftest.py": ""}),
    _Case("collect_ignore", "tests", files={"tests/conftest.py": "collect_ignore = ['live', 'unit/test_b.py']\n"}),
    _Case("collect_ignore_glob", "tests", files={"tests/conftest.py": "collect_ignore_glob = ['*/deep', 'test_a*']\n"}),
    _Case("collect_ignore below", "tests", files={"tests/unit/conftest.py": "collect_ignore = ['deep']\n"}),
    _Case(
        "collect_ignore below replaces nothing above",
        "tests",
        files={"tests/conftest.py": "collect_ignore = ['live']\n", "tests/unit/conftest.py": "collect_ignore = ['deep']\n"},
    ),
    _Case("collect_ignore hits only its folder", "tests perf", files={"perf/conftest.py": "collect_ignore_glob = ['test_*.py']\n"}),
    _Case("collect_ignore against the given file", "tests/unit/test_b.py", files={"tests/conftest.py": "collect_ignore = ['unit/test_b.py']\n"}),
    _Case("collect_ignore against the given folder", "tests/unit", files={"tests/conftest.py": "collect_ignore = ['unit']\n"}),
    _Case(
        "a conftest that skips its folder",
        "tests",
        files={"tests/unit/conftest.py": "import pytest\npytest.skip('not here', allow_module_level=True)\n"},
        unregistered=("tests/unit/conftest.py",),
    ),
    _Case(
        "collect_ignore by version, now",
        "tests",
        files={"tests/conftest.py": "import sys\ncollect_ignore = []\nif sys.version_info >= (3, 9):\n    collect_ignore.append('live')\n"},
    ),
    _Case(
        "collect_ignore by version, never",
        "tests",
        files={"tests/conftest.py": "import sys\ncollect_ignore = []\nif sys.version_info < (3, 9):\n    collect_ignore.append('live')\n"},
    ),
    _Case("collect_ignore_glob does not cross the conftest", "tests", files={"tests/unit/conftest.py": "collect_ignore_glob = ['*.py']\n"}),
    _Case("confcutdir", "tests/unit", files={"pytest.ini": "[pytest]\n"}, addopts="--confcutdir=tests/unit"),
    _Case("no conftest", "tests --noconftest"),
    _Case("conftest above the ini file", "", files={"conftest.py": "", "tests/pytest.ini": "[pytest]\n"}, cwd="tests"),
    _Case("conftest above, no ini file", "", files={"conftest.py": ""}, cwd="tests"),
    _Case("conftest above, root by pyproject", "", files={"conftest.py": "", "pyproject.toml": "[project]\nname='x'\n"}, cwd="tests"),
    _Case("conftest above, a path below", "tests/unit", files={"conftest.py": ""}),
    _Case("conftest above, setup.py", "tests/unit/deep", files={"conftest.py": "", "setup.py": ""}),
    _Case(
        "-c with a file elsewhere",
        "-c ci/pytest.ini tests",
        files={"ci/pytest.ini": "[pytest]\npython_files = check_*.py helper.py\n", "ci/conftest.py": ""},
    ),
    _Case("-c, bare", "-c ci/pytest.ini", files={"ci/pytest.ini": "[pytest]\ntestpaths = tests\n"}),
    _Case("rootdir", "--rootdir=. unit", files={"conftest.py": "", "pytest.ini": "[pytest]\n"}, cwd="tests"),
    _Case("rootdir elsewhere, bare", "--rootdir=tests", files={"pytest.ini": "[pytest]\ntestpaths = other\n"}),
    _Case("override-ini", "-o testpaths=other", files={"pytest.ini": "[pytest]\ntestpaths = tests\n"}),
    _Case("override-ini python_files", "-o python_files=check_*.py other", files={"pytest.ini": "[pytest]\ntestpaths = tests\n"}),
    _Case("tox.ini", "", files={"tox.ini": "[pytest]\ntestpaths = other\n"}),
    _Case("setup.cfg", "", files={"setup.cfg": "[tool:pytest]\ntestpaths = other\n"}),
    _Case("setup.cfg, the wrong section is an error", "", files={"tox.ini": "[tox]\n", "setup.cfg": "[tool:pytest]\ntestpaths = other\n"}),
    _Case("empty pytest.ini wins", "", files={"pytest.ini": "", "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["other"]\n'}),
    _Case("pytest.toml", "", files={"pytest.toml": '[pytest]\ntestpaths = ["other"]\n', "pytest.ini": "[pytest]\ntestpaths = tests\n"}),
    _Case(".pytest.ini", "", files={".pytest.ini": "[pytest]\ntestpaths = other\n", "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'}),
    _Case("native pyproject", "", files={"pyproject.toml": '[tool.pytest]\ntestpaths = ["other"]\n'}),
    _Case("pyproject without pytest", "", files={"pyproject.toml": "[project]\nname='x'\n", "setup.cfg": "[tool:pytest]\ntestpaths = other\n"}),
    _Case(
        "configuration of the common folder",
        "tests/unit tests/live",
        files={"tests/pytest.ini": "[pytest]\npython_files = later_*.py test_live.py\n", "pytest.ini": "[pytest]\n"},
    ),
    _Case("doctest modules", "--doctest-modules src"),
    _Case("doctest modules and a test folder", "--doctest-modules src/pkg other"),
    _Case("doctest modules leave setup.py", "--doctest-modules src", files={"src/setup.py": "from setuptools import setup\n", "src/pkg/__main__.py": ""}),
    _Case("windows separators", "tests\\\\unit"),
    _Case("a trailing slash", "tests/unit/"),
    _Case("dot", ".", cwd="tests/unit"),
    _Case("dots", "../live", cwd="tests/unit"),
    _Case("a package with tests", "tests", files={"tests/__init__.py": "", "tests/unit/__init__.py": ""}),
    _Case("the package's own folder", "src/pkg"),
    _Case("the same folder twice", "tests/unit tests/unit"),
    _Case("a folder and a file below it", "tests/unit tests/unit/test_b.py"),
    _Case("a file named by its plain name", "test_a.py", cwd="tests"),
    _Case("a python file that is no test, below", "tests/helper.py"),
    _Case("numbers", "-n0 tests/live -p no:randomly"),
    _Case("verbosity glued", "-xvs tests/live"),
    _Case("coverage with a value", "--cov=pkg --cov-report=term tests/live"),
    _Case("coverage, next word is an option", "--cov -q tests/live"),
    _Case("an ignored test folder below the given one", ". --ignore=tests"),
    _Case("a given file in an ignored folder of a given folder", "tests tests/unit/test_b.py --ignore=tests/unit"),
    _Case("a given file in a folder that is not entered", ". tests/live/test_live.py", files={"pytest.ini": "[pytest]\nnorecursedirs = live perf\n"}),
    _Case(
        "the nearest collect_ignore counts",
        "tests",
        files={"tests/conftest.py": "collect_ignore = ['unit/deep', 'live']\n", "tests/unit/conftest.py": "collect_ignore = []\n"},
    ),
    _Case(
        "the nearest collect_ignore_glob counts",
        "tests",
        files={"tests/conftest.py": "collect_ignore_glob = ['*/test_*.py']\n", "tests/unit/conftest.py": "collect_ignore_glob = ['later*']\n"},
    ),
    _Case(
        "the nearest for each name",
        "tests",
        files={"tests/conftest.py": "collect_ignore = ['unit/deep']\n", "tests/unit/conftest.py": "collect_ignore_glob = ['later*']\n"},
    ),
    _Case("collect_ignore above the given folder", "tests/unit", files={"tests/conftest.py": "collect_ignore = ['unit/deep', 'unit/test_b.py']\n"}),
    _Case("extend", "tests", files={"tests/conftest.py": "collect_ignore = []\ncollect_ignore.extend(['live', 'test_a.py'])\n"}),
    _Case("plus", "tests", files={"tests/conftest.py": "collect_ignore = ['live']\ncollect_ignore += ['test_a.py']\n"}),
    _Case("a path in a list of options", "tests -p no:randomly", files={"pytest.ini": "[pytest]\naddopts = -ra --strict-markers\n"}),
    _Case("testpaths started elsewhere with rootdir", "--rootdir=.", files={"pytest.ini": "[pytest]\ntestpaths = other\n"}, cwd="tests"),
    _Case("a pattern in python_files, a given folder", "other", files={"pytest.ini": "[pytest]\npython_files = *.py\n"}),
    _Case("a pattern in python_files matches the conftest", "tests/unit", files={"pytest.ini": "[pytest]\npython_files = *.py\n"}),
]
#: The configuration of pytest 9; an older pytest reads past it.
_SINCE_9 = {"pytest.toml", "native pyproject"}


def _project(root: Path, files: "dict[str, str]") -> Path:
    for path, text in {**dict.fromkeys(_TREE, ""), **files}.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return root.resolve()


def _conftest(path: Path) -> ModuleReader:
    source, tree = parse_source(path)
    return read_module(path, source, tree, pytest_file=True)


def _collected(root: Path, args: "list[str]", cwd: str = ".", addopts: str = "") -> Collection:
    problems: "list[Finding]" = []
    env = Env(sys.version_info[:2], sys.platform, lambda path, imp: True, False, True)
    found = PytestReader(Repo(root, problems), _conftest).collection(root / cwd, args, addopts, env)
    assert not problems
    return found


def _shown(root: Path, paths: Any) -> "list[str]":
    return sorted(path.relative_to(root).as_posix() for path in paths)


@pytest.fixture(scope="module")
def judged(tmp_path_factory: pytest.TempPathFactory) -> "dict[str, dict[str, Any]]":
    """What pytest itself loads for each case, asked in one process."""
    base = tmp_path_factory.mktemp("projects")
    projects = []
    for number, case in enumerate(_CASES):
        root = _project(base / f"p{number}", case.files)
        projects.append({"root": str(root), "cwd": str(root / case.cwd), "args": shlex.split(case.args), "addopts": case.addopts})
    (base / "projects.json").write_text(json.dumps(projects), encoding="utf-8")
    judge = Path(__file__).with_name("_pytest_judge.py")
    # this fixture outlives a test, so conftest has not taken the coverage variables out yet: a run here with --cov would write into the data of this suite
    env = {name: value for name, value in os.environ.items() if not name.startswith(("COV_CORE_", "COVERAGE_"))}
    done = subprocess.run([sys.executable, str(judge), str(base / "projects.json")], capture_output=True, text=True, encoding="utf-8", timeout=280, env=env)
    assert done.returncode == 0, done.stderr
    answers = json.loads(done.stdout.splitlines()[-1])
    return {case.name: {**answer, "root": project["root"]} for case, answer, project in zip(_CASES, answers, projects)}


#: Arguments that name a file or folder twice over: pytest 8, the last for Python 3.9, resolves them otherwise.
_OVERLAP_AS_PYTEST_9 = frozenset(
    ("a folder and a file below it", "a given file in an ignored folder of a given folder", "a given file in a folder that is not entered")
)

@pytest.mark.parametrize("case", _CASES, ids=lambda case: case.name)
def test_the_reader_finds_the_files_that_pytest_loads(case: _Case, judged: "dict[str, dict[str, Any]]") -> None:
    if case.name in _SINCE_9 and pytest.version_tuple < (9,):
        pytest.skip("this configuration file is new in pytest 9")
    if case.name in _OVERLAP_AS_PYTEST_9 and pytest.version_tuple < (9,):
        pytest.skip("pytest 8 collects less for arguments that overlap; the reader follows pytest 9")
    if "\\" in case.args and sys.platform != "win32":
        pytest.skip("a backslash separates folders on Windows only")
    if "-n0" in case.args:
        pytest.importorskip("xdist")
    if "--cov" in case.args:
        pytest.importorskip("pytest_cov")
    real, root = judged[case.name], Path(judged[case.name]["root"])
    assert real["code"] in (0, 5), real["output"]  # 5: no test in the files
    found = _collected(root, shlex.split(case.args), case.cwd, case.addopts)
    assert (_shown(root, found.files), _shown(root, found.conftests), found.unread) == (
        real["files"],
        sorted([*real["conftests"], *case.unregistered]),
        [],
    )


# --------------------------------------------------------------------------------------------------------------------
# what cannot be told


@pytest.mark.parametrize(
    ("args", "why"),
    [
        ([unknown("$TESTS")], "$TESTS: a path that only the running job knows"),
        (["--pyargs", "pkg.tests"], "pkg.tests: a module name (--pyargs)"),
        (["tests/gone"], "tests/gone: no such path in the repository"),
    ],
)
def test_a_target_that_cannot_be_found_is_named(args: "list[str]", why: str, tmp_path: Path) -> None:
    found = _collected(_project(tmp_path, {}), args)
    assert why in found.unread and not found.files


def test_the_conftests_that_count_whatever_the_unknown_path_is_are_still_read(tmp_path: Path) -> None:
    root = _project(tmp_path, {"conftest.py": "", "pytest.ini": "[pytest]\ntestpaths = tests\n"})
    assert {"conftest.py", "tests/conftest.py"} <= set(_shown(root, _collected(root, [unknown("$TESTS")]).conftests))


@pytest.mark.parametrize(
    "conftest",
    [
        "import glob\ncollect_ignore = glob.glob('live/*')\n",
        "def pytest_ignore_collect(collection_path, config):\n    return 'live' in str(collection_path)\n",
    ],
)
def test_a_conftest_that_decides_at_run_time_leaves_the_files_below_it_unjudged(conftest: str, tmp_path: Path) -> None:
    root = _project(tmp_path, {"tests/conftest.py": conftest})
    found = _collected(root, ["tests", "other"])
    assert _shown(root, found.files) == ["other/test_o.py"] and "tests/live/conftest.py" in _shown(root, found.conftests)
    assert len(found.unread) == 1 and "tests" in found.unread[0]


def test_a_start_outside_the_checkout_is_named(tmp_path: Path) -> None:
    root = _project(tmp_path / "repo", {})
    found = PytestReader(Repo(root, []), _conftest).collection(tmp_path.resolve(), [], "", Env(None, None, lambda path, imp: True, False, True))
    assert found.unread == ["it runs in a folder outside the checkout"] and not found.files


# --------------------------------------------------------------------------------------------------------------------
# plugins, search path and options


def test_the_plugins_and_the_search_path_of_the_configuration(tmp_path: Path) -> None:
    ini = "[pytest]\naddopts = -p plug.one\npythonpath = src tools\n"
    root = _project(tmp_path, {"ci/pytest.ini": ini, "ci/tools/x.py": ""})
    found = _collected(root, ["-c", "ci/pytest.ini", "-p", "no:randomly", "-pplug.two", "tests"])
    assert {"plug.one", "plug.two"} <= set(found.plugins) and not any("randomly" in str(name) for name in found.plugins)
    assert [path.relative_to(root).as_posix() for path in found.paths] == ["ci/src", "ci/tools"]


@pytest.mark.parametrize(
    ("args", "words", "options"),
    [
        (["-xvs", "a"], ["a"], {"-x": [""], "-v": [""], "-s": [""]}),
        (["-n4", "-k", "x and y", "a"], ["a"], {"-n": ["4"], "-k": ["x and y"]}),
        (["--ignore=x", "--ignore", "y", "a"], ["a"], {"--ignore": ["x", "y"]}),
        (["--cov", "pkg", "a"], ["a"], {"--cov": ["pkg"]}),
        (["--cov", "-q", "a"], ["a"], {"--cov": [""], "-q": [""]}),
        (["a", "--", "-b"], ["a", "-b"], {}),
    ],
)
def test_the_words_and_the_options_of_a_command_line(args: "list[str]", words: "list[str]", options: "dict[str, list[str]]") -> None:
    read = read_arguments(args)
    assert ([word for word, _ in read.words], read.options) == (words, options)


def test_a_word_behind_an_option_that_is_not_known_may_be_its_value(tmp_path: Path) -> None:
    read = read_arguments(["--own-option", "value", "tests"])
    assert read.words == [("value", True), ("tests", False)]
    found = _collected(_project(tmp_path, {}), ["--own-option", "value", "other"])
    assert _shown(tmp_path.resolve(), found.files) == ["other/test_o.py"] and not found.unread


def test_the_last_of_several_options_counts() -> None:
    read = read_arguments(["-c", "a.ini", "--config-file=b.ini", "-c", "c.ini"])
    assert read.last("-c") == "c.ini" and read.values("-c", "--config-file") == ["a.ini", "c.ini", "b.ini"]
    assert read.has("-c") and not read.has("-k") and read.last("-k") == ""
