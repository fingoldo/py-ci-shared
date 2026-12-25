"""``_real_functions`` finds the ``def`` that a dotted name leads to. Python is the judge: it imports the same project and says which function it got."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from py_ci_shared._core import UnparsedFilesError, scan_python
from py_ci_shared._real_functions import Call, Function, Project, project_top

_PROJECT = {
    "pyproject.toml": "",
    "tests/test_any.py": "import pkg\n",
    "src/pkg/__init__.py": "from . import deep\nfrom .plain import *\nfrom .store import save\n",
    "src/pkg/deep/__init__.py": "from . import inner\n",
    "src/pkg/deep/inner.py": "def find(a): ...\n",
    "src/pkg/plain.py": "def exported(a): ...\n\n\ndef _hidden(a): ...\n",
    "src/pkg/listed.py": "__all__ = ['_private']\n\n\ndef _private(a): ...\n\n\ndef other(a): ...\n",
    "src/pkg/computed.py": "__all__ = [name for name in ['later']]\n\n\ndef later(a): ...\n",
    "src/pkg/facade.py": "import pkg.store as store\nfrom pkg.store import Store as Renamed, save as keep\nfrom .listed import *\nfrom .computed import *\n",
    "src/pkg/outside.py": "from .listed import *\nfrom os.path import *\n",
    "src/pkg/store.py": """
import collections
from typing import Generic, TypeVar

T = TypeVar("T")


def save(row, *, fast=False): ...


alias = save
LIMIT = 3
looked_up = {"save": save}["save"]


class Store:
    def load(self, key, *, fresh=False): ...

    fetch = load

    @staticmethod
    def make(key): ...

    @classmethod
    def build(cls, key): ...

    @property
    def size(self): ...

    class Inner:
        def step(self): ...


class Cached(Store):
    pass


class Own(Store):
    def load(self, key): ...


class Both(Cached, Own):
    pass


class Typed(Store, Generic[T]):
    pass


class Outside(collections.UserDict):
    def own(self): ...
""",
    "src/pkg/branch.py": """
import functools
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pkg.plain import exported as typed
else:

    def typed(a, b): ...


if sys.version_info >= (3, 0):

    def either(a): ...

else:

    def either(a, b): ...


try:
    from pkg.plain import exported as tried
except ImportError:

    def tried(a, b): ...


try:
    from no_such_package import missing
except ImportError:

    def missing(a, b): ...


def twice(a): ...


def twice(a, b): ...


def cached(a): ...


cached = functools.lru_cache(maxsize=None)(cached)


@functools.lru_cache(maxsize=None)
def decorated(a): ...


if __name__ == "__main__":

    def twice(a, b, c): ...
""",
    "src/pkg/one.py": "from .two import lost\n",
    "src/pkg/two.py": "from .one import lost\n",
}

#: Each name with the number of ``def`` that it can be; 0 where nobody can tell from the source, or where it is no function.
_NAMES = {
    "pkg.store.save": 1,
    "pkg.save": 1,
    "pkg.store.alias": 1,
    "pkg.facade.keep": 1,
    "pkg.facade.store.save": 1,
    "pkg.facade.store.Store.load": 1,
    "pkg.facade.Renamed.load": 1,
    "pkg.exported": 1,
    "pkg._hidden": 0,
    "pkg.facade._private": 1,
    "pkg.facade.later": 1,
    "pkg.facade.other": 0,
    "pkg.outside._private": 0,  # the star of ``os.path``, which stands below it, may bring the name too
    "pkg.deep.inner.find": 1,
    "pkg.plain.exported": 1,
    "pkg.listed.other": 1,
    "pkg.store.Store.load": 1,
    "pkg.store.Store.fetch": 1,
    "pkg.store.Store.Inner.step": 1,
    "pkg.store.Store.make": 0,
    "pkg.store.Store.build": 0,
    "pkg.store.Store.size": 0,
    "pkg.store.Cached.load": 1,
    "pkg.store.Own.load": 1,
    "pkg.store.Both.load": 2,
    "pkg.store.Typed.load": 1,
    "pkg.store.Outside.own": 1,
    "pkg.store.Outside.get": 0,
    "pkg.store.LIMIT": 0,
    "pkg.store.looked_up": 0,
    "pkg.store.Store": 0,
    "pkg.store": 0,
    "pkg.store.nothing": 0,
    "pkg.branch.typed": 1,
    "pkg.branch.either": 2,
    "pkg.branch.tried": 2,
    "pkg.branch.missing": 0,  # the package from outside may be there
    "pkg.branch.twice": 1,
    "pkg.branch.cached": 1,
    "pkg.branch.decorated": 1,
    "pkg.one.lost": 0,
    "os.path.join": 0,
    "no_such_package.find": 0,
}

_JUDGE = """
import inspect, json, pkgutil, sys

sys.path.insert(0, sys.argv[1])
answers = {}
for name in json.load(sys.stdin):
    try:
        code = getattr(inspect.unwrap(pkgutil.resolve_name(name)), "__code__", None)
    except (AttributeError, ImportError):
        answers[name] = "nothing there"
    else:
        answers[name] = None if code is None else [code.co_filename, code.co_firstlineno]
print(json.dumps(answers))
"""


def _write(root: Path, files: "dict[str, str]") -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    return root


def _project(root: Path, scanned: str = "tests", **options) -> Project:
    return Project(scan_python(root / scanned, use_git=False), root / scanned, use_git=False, **options)


def _first_line(function: Function) -> int:
    """The line that Python calls the first one of the function: that of its first decorator."""
    return min([function.node.lineno, *(decorator.lineno for decorator in function.node.decorator_list)])


@pytest.fixture(scope="module")
def root(tmp_path_factory) -> Path:
    return _write(tmp_path_factory.mktemp("project"), _PROJECT).resolve()


@pytest.fixture(scope="module")
def judge(root) -> "dict[str, object]":
    command = [sys.executable, "-I", "-c", _JUDGE, str(root / "src")]
    return json.loads(subprocess.run(command, input=json.dumps(list(_NAMES)), capture_output=True, text=True, check=True, timeout=120).stdout)


def test_a_name_leads_to_the_def_that_python_gets(root, judge):
    project = _project(root)
    wrong = []
    for name, count in _NAMES.items():
        found = [[str(function.path), _first_line(function)] for function in project.functions(name, root / "tests")]
        answer = judge[name]
        right = not found if answer == "nothing there" or count == 0 else answer in found
        if len(found) != count or not right:
            wrong.append((name, count, found, answer))
    assert wrong == []


def test_the_judge_reaches_most_of_the_names(judge):
    """A project that does not import would make every name "nothing there", and the comparison above would hold by itself."""
    assert sum(isinstance(answer, list) for answer in judge.values()) >= sum(count > 0 for count in _NAMES.values())


def test_the_name_of_a_function_says_where_it_is_defined(root):
    project = _project(root)
    names = {name: project.functions(name, root / "tests")[0].name for name in ("pkg.save", "pkg.facade.Renamed.fetch", "pkg.store.Typed.load")}
    assert names == {"pkg.save": "pkg.store.save", "pkg.facade.Renamed.fetch": "pkg.store.Store.load", "pkg.store.Typed.load": "pkg.store.Store.load"}


def test_whether_a_name_starts_with_a_module_of_the_project(root):
    project = _project(root)
    held = {name: project.holds(name, root / "tests") for name in ("pkg.store.LIMIT", "pkg.nothing", "pkg", "os.path.join", "requests.get")}
    assert held == {"pkg.store.LIMIT": True, "pkg.nothing": True, "pkg": False, "os.path.join": False, "requests.get": False}


# ---- where a module is looked for ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("markers", "scanned", "top"),
    [
        (["repo/.git/HEAD", "repo/apps/one/pyproject.toml"], "repo/apps/one/tests", "repo"),
        (["repo/apps/one/pyproject.toml"], "repo/apps/one/tests/unit", "repo/apps/one"),
        (["repo/setup.cfg"], "repo", "repo"),
        (["repo/.git"], "repo/tests", "repo"),  # a worktree has a file there
    ],
)
def test_the_top_of_the_project(tmp_path, markers, scanned, top):
    _write(tmp_path, dict.fromkeys(markers, ""))
    (tmp_path / scanned).mkdir(parents=True, exist_ok=True)
    assert project_top(tmp_path / scanned) == tmp_path / top


@pytest.mark.parametrize(("scanned", "top"), [("app/tests", "app"), ("app/test", "app"), ("app/suite", "app/suite")])
def test_the_top_of_a_folder_without_a_marker(tmp_path, scanned, top):
    if any((folder / marker).exists() for folder in tmp_path.parents for marker in (".git", "pyproject.toml", "setup.py", "setup.cfg")):
        pytest.skip("the folder for temporary files lies in a project itself")
    (tmp_path / scanned).mkdir(parents=True)
    assert project_top(tmp_path / scanned) == tmp_path / top


@pytest.mark.parametrize(
    ("files", "folder", "name", "path"),
    [
        # a helper beside the test, and one in a folder above it
        ({"tests/helpers.py": "def find(a): ...\n"}, "tests", "helpers.find", "tests/helpers.py"),
        ({"tests/helpers.py": "def find(a): ...\n", "tests/unit/test_x.py": ""}, "tests/unit", "helpers.find", "tests/helpers.py"),
        # the nearest of two that share a name
        (
            {"apps/one/core.py": "def find(a): ...\n", "apps/two/core.py": "def find(a): ...\n", "apps/two/tests/test_x.py": ""},
            "apps/two/tests",
            "core.find",
            "apps/two/core.py",
        ),
        # the top of the project, its ``src``, and the ``src`` of a part of it
        ({"core.py": "def find(a): ...\n"}, "tests", "core.find", "core.py"),
        ({"src/core.py": "def find(a): ...\n"}, "tests", "core.find", "src/core.py"),
        ({"apps/one/src/core.py": "def find(a): ...\n", "apps/one/tests/test_x.py": ""}, "apps/one/tests", "core.find", "apps/one/src/core.py"),
        # a folder without an ``__init__.py`` on the way
        ({"scripts/run.py": "def find(a): ...\n"}, "tests", "scripts.run.find", "scripts/run.py"),
        # a sibling in a package is not the module of that name while another is there
        (
            {"pkg/__init__.py": "", "pkg/store.py": "def find(a): ...\n", "store.py": "def find(a): ...\n", "pkg/tests/test_x.py": ""},
            "pkg/tests",
            "store.find",
            "store.py",
        ),
        ({"pkg/__init__.py": "", "pkg/store.py": "def find(a): ...\n", "pkg/tests/test_x.py": ""}, "pkg/tests", "store.find", "pkg/store.py"),
        # the standard library is never looked for among the files
        ({"src/platform.py": "def system(a): ...\n"}, "tests", "platform.system", None),
        # the letters of a name count, whatever the file system says
        ({"src/Core.py": "def find(a): ...\n"}, "tests", "core.find", None),
        ({"tests/helpers.py": "def find(a): ...\n"}, "tests", ".helpers.find", None),
    ],
)
def test_where_a_module_is_looked_for(tmp_path, files, folder, name, path):
    root = _write(tmp_path / "project", {"pyproject.toml": "", "tests/test_any.py": "", **files}).resolve()
    found = _project(root).functions(name, root.joinpath(*folder.split("/")))
    assert [function.path for function in found] == ([root.joinpath(*path.split("/"))] if path else [])


def test_more_folders_that_imports_start_from(tmp_path):
    root = _write(tmp_path / "one", {"pyproject.toml": "", "tests/test_any.py": ""}).resolve()
    other = _write(tmp_path / "two", {"lib/shared/store.py": "def find(a): ...\n"}).resolve()
    assert _project(root).functions("shared.store.find", root / "tests") == []
    (function,) = _project(root, package_roots=[other / "lib"]).functions("shared.store.find", root / "tests")
    assert (function.name, function.path) == ("shared.store.find", other / "lib" / "shared" / "store.py")


def test_a_scan_that_starts_in_the_package_itself(tmp_path):
    root = _write(tmp_path / "board", {".git": "", "db.py": "def find(a): ...\n", "tests/test_any.py": ""}).resolve()
    assert [function.path for function in _project(root, ".").functions("board.db.find", root / "tests")] == [root / "db.py"]


def test_a_scanned_file_is_found_by_the_end_of_its_path(tmp_path):
    """A corpus that is no project at all: the folder that its imports start from is not known."""
    root = _write(tmp_path / "corpus", {"a/lib/pkg/store.py": "def find(a): ...\n", "a/utils/time.py": "def sleep(a): ...\n", "b/t.py": ""}).resolve()
    project = _project(root, ".")
    assert [function.name for function in project.functions("pkg.store.find", root / "b")] == ["a.lib.pkg.store.find"]
    assert project.functions("time.sleep", root / "b") == project.functions("store.find", root / "b") == []


def test_a_module_that_does_not_parse_is_an_error_unless_it_is_allowed(tmp_path):
    root = _write(tmp_path / "project", {"pyproject.toml": "", "tests/test_any.py": "", "src/pkg/bad.py": "def find(:\n"}).resolve()
    with pytest.raises(UnparsedFilesError, match=r"src/pkg/bad\.py"):
        _project(root).functions("pkg.bad.find", root / "tests")
    assert _project(root, allow_unparsed=True).functions("pkg.bad.find", root / "tests") == []


# ---- who calls it --------------------------------------------------------------------------------------------------


def _calls(tmp_path: Path, files: "dict[str, str]", name: str = "pkg.store.save") -> "list[Call] | None":
    real = "def save(row, *, fast=False): ...\n\n\nclass Store:\n    def load(self, key): ...\n"
    base = {"pyproject.toml": "", "tests/test_any.py": "from pkg.store import save\nsave(1, 2, 3)\n", "src/pkg/__init__.py": "", "src/pkg/store.py": real}
    root = _write(tmp_path / "project", {**base, **files}).resolve()
    project = _project(root)
    (function,) = project.functions(name, root / "tests")
    found = project.calls_of([function]).get(function.place)
    return None if found is None else sorted(found, key=str)


@pytest.mark.parametrize(
    ("caller", "expected"),
    [
        ("from pkg.store import save\nsave(1, fast=True)\n", [Call(1, frozenset({"fast"}))]),
        ("from pkg.store import save as keep\nkeep(row=1)\n", [Call(0, frozenset({"row"}))]),
        ("from pkg import store\nstore.save(row=1)\n", [Call(0, frozenset({"row"}))]),
        ("import pkg.store\npkg.store.save(1)\n", [Call(1, frozenset())]),
        ("from .store import save\nsave(1)\n", [Call(1, frozenset())]),
        ("from pkg.store import save\nsave(*rows)\n", [Call(None, frozenset())]),
        ("from pkg.store import save\nrun(save, 1)\n", [Call(None, frozenset())]),  # handed on: who knows what it gets
        ("from pkg.store import save\nHOOKS = {'save': save}\n", [Call(None, frozenset())]),
        ("def save(row): ...\n\n\nsave(1)\n", []),  # another one
        ("other.save(1)\n", []),
        ("save = 1\n", []),
    ],
)
def test_how_production_code_calls_a_function(tmp_path, caller, expected):
    assert _calls(tmp_path, {"src/pkg/caller.py": caller}) == expected


def test_a_call_in_its_own_module_counts_and_one_in_a_test_does_not(tmp_path):
    own = "def save(row): ...\n\n\ndef main():\n    save(row=1)\n"
    assert _calls(tmp_path, {"src/pkg/store.py": own, "src/pkg/tests/test_store.py": "from pkg.store import save\nsave(1)\n"}) == [Call(0, frozenset({"row"}))]


def test_nobody_knows_the_calls_while_a_file_that_names_the_function_does_not_parse(tmp_path):
    assert _calls(tmp_path / "a", {"src/pkg/caller.py": "save(\n"}) is None
    assert _calls(tmp_path / "b", {"src/pkg/caller.py": "other(\n"}) == []
