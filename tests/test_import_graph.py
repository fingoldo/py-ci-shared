"""_import_graph: what a start loads across the files of a repository, held against the interpreter that loads the same files."""

from __future__ import annotations

import ast
import gc
import json
import subprocess
import sys
import weakref
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from py_ci_shared._core import SourceError
from py_ci_shared._core.folders import Folders
from py_ci_shared._import_graph import Loader, ModuleIndex, Sources, chain
from py_ci_shared._import_guards import read_module

_HAS = "try:\n    import absent_a\n    HAS_A = True\nexcept ImportError:\n    HAS_A = False\n"


@dataclass(frozen=True)
class _Case:
    name: str
    files: "dict[str, str]"
    entry: str = "pkg.entry"  # the module that is imported
    needs: "frozenset[str]" = field(default_factory=frozenset)  # those of absent_a and absent_b without which it does not start


def _case(name: str, files: "dict[str, str]", *needs: str, entry: str = "pkg.entry") -> _Case:
    return _Case(name, files, entry, frozenset(needs))


_CASES = [
    _case(
        "a chain of modules",
        {"pkg/entry.py": "from pkg import b\n", "pkg/b.py": "from pkg.c import x\n", "pkg/c.py": "import absent_a\nx = 1\n"},
        "absent_a",
    ),
    _case("relative imports", {"pkg/entry.py": "from .sub.deep import x\n", "pkg/sub/__init__.py": "", "pkg/sub/deep.py": "from ..b import x\n"}),
    _case("the package's own init", {"pkg/__init__.py": "import absent_a\n", "pkg/entry.py": ""}, "absent_a"),
    _case(
        "the init of a package on the way",
        {"pkg/entry.py": "import pkg.sub.deep\n", "pkg/sub/__init__.py": "import absent_a\n", "pkg/sub/deep.py": ""},
        "absent_a",
    ),
    _case(
        "a name that is a submodule",
        {"pkg/entry.py": "from pkg.sub import deep\n", "pkg/sub/__init__.py": "", "pkg/sub/deep.py": "import absent_a\n"},
        "absent_a",
    ),
    _case("a name of the module", {"pkg/entry.py": "from pkg.b import x\n", "pkg/b.py": "x = 1\ndef f():\n    import absent_a\n"}),
    _case(
        "a flag of another module",
        {
            "pkg/entry.py": "from pkg.compat import HAS_A\nif HAS_A:\n    import absent_a\n",
            "pkg/compat.py": _HAS,
        },
    ),
    _case(
        "a flag behind an attribute",
        {
            "pkg/entry.py": "from pkg import compat\nif compat.HAS_A:\n    import absent_a\n",
            "pkg/compat.py": _HAS,
        },
    ),
    _case(
        "a flag behind a renamed module",
        {
            "pkg/entry.py": "import pkg.compat as c\nif not c.HAS_A:\n    import absent_b\n",
            "pkg/compat.py": _HAS,
        },
        "absent_b",
    ),
    _case(
        "a flag handed on by a third module",
        {
            "pkg/entry.py": "from pkg.b import HAS_A\nif HAS_A:\n    import absent_a\n",
            "pkg/b.py": "from pkg.compat import HAS_A\n",
            "pkg/compat.py": _HAS,
        },
    ),
    _case(
        "a function of another module",
        {
            "pkg/entry.py": "from pkg.compat import has\nif has('absent_a'):\n    import absent_a\nelse:\n    import absent_b\n",
            "pkg/compat.py": "import importlib.util\ndef has(name):\n    return importlib.util.find_spec(name) is not None\n",
        },
        "absent_b",
    ),
    _case("a module under a guard", {"pkg/entry.py": "try:\n    from pkg import b\nexcept ImportError:\n    b = None\n", "pkg/b.py": "import absent_a\n"}),
    _case(
        "a fallback for a module that does not load",
        {"pkg/entry.py": "try:\n    from pkg import b\nexcept ImportError:\n    import absent_b\n", "pkg/b.py": "import absent_a\n"},
        "absent_b",
    ),
    _case(
        "a fallback for a module that loads",
        {
            "pkg/entry.py": "try:\n    from pkg import b\nexcept ImportError:\n    import absent_b\n",
            "pkg/b.py": "try:\n    import absent_a\nexcept ImportError:\n    pass\n",
        },
    ),
    _case("a circle", {"pkg/entry.py": "import pkg.b\n", "pkg/b.py": "import pkg.entry\nimport absent_a\n"}, "absent_a"),
    _case(
        "a flag of a module that is still loading",
        {"pkg/entry.py": "HAS_A = False\nimport pkg.b\n", "pkg/b.py": "from pkg.entry import HAS_A\nif HAS_A:\n    import absent_a\n"},
    ),
    _case("a folder without an init", {"pkg/entry.py": "import plain.mod\n", "plain/mod.py": "import absent_a\n"}, "absent_a"),
    _case(
        "a folder without an init, relative",
        {"plain/entry.py": "from . import mod\n", "plain/mod.py": "import absent_a\n"},
        "absent_a",
        entry="plain.entry",
    ),
    _case("a module beside a package of the same name", {"pkg/entry.py": "import pkg.b\n", "pkg/b.py": "import absent_a\n", "pkg/b/__init__.py": ""}),
    _case(
        "a stand-in in sys.modules",
        {"pkg/entry.py": "import sys, types\nsys.modules['absent_a'] = types.ModuleType('absent_a')\nimport pkg.b\n", "pkg/b.py": "import absent_a\n"},
    ),
    _case("two packages", {"pkg/entry.py": "import absent_a\nfrom pkg import b\n", "pkg/b.py": "import absent_b\n"}, "absent_a", "absent_b"),
    _case("code of the main block", {"pkg/entry.py": "if __name__ == '__main__':\n    import absent_a\n"}),
    _case("type checking", {"pkg/entry.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from pkg import b\n", "pkg/b.py": "import absent_a\n"}),
]
_BASE = {"pkg/__init__.py": "", "pkg/b.py": "x = 1\n"}

#: Imports each entry with none of the two packages, and gives it the one it misses until it starts.
_JUDGE = """
import importlib, json, sys

def missing(root, entry, there):
    before, path = set(sys.modules), list(sys.path)
    sys.path[:0] = [root, *(root + '/stand_ins/' + name for name in there)]
    importlib.invalidate_caches()
    try:
        importlib.import_module(entry)
    except ModuleNotFoundError as exc:
        return exc.name
    finally:
        sys.path[:] = path
        for name in set(sys.modules) - before:
            if name.split('.')[0] in ('pkg', 'plain', 'absent_a', 'absent_b'):
                del sys.modules[name]

answers = []
for root, entry in json.load(open(sys.argv[1], encoding='utf-8')):
    needs = []
    while (name := missing(root, entry, needs)) and name not in needs:
        needs.append(name)
    answers.append(needs)
print(json.dumps(answers))
"""


def _project(root: Path, files: "dict[str, str]") -> Path:
    for path, text in {**_BASE, **files}.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return root.resolve()


@pytest.fixture(scope="module")
def needed(tmp_path_factory: pytest.TempPathFactory) -> "dict[str, tuple[Path, list[str]]]":
    """Each project on the disk, and the packages without which the real interpreter cannot import its entry."""
    base = tmp_path_factory.mktemp("graphs")
    roots = [_project(base / f"p{number}", case.files) for number, case in enumerate(_CASES)]
    for root in roots:
        for name in ("absent_a", "absent_b"):
            (root / "stand_ins" / name).mkdir(parents=True)
            (root / "stand_ins" / name / f"{name}.py").write_text("", encoding="utf-8")
    (base / "projects.json").write_text(json.dumps([[root.as_posix(), case.entry] for root, case in zip(roots, _CASES)]), encoding="utf-8")
    done = subprocess.run([sys.executable, "-c", _JUDGE, str(base / "projects.json")], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr
    return {case.name: (root, answer) for case, root, answer in zip(_CASES, roots, json.loads(done.stdout))}


def _loader(root: Path, *present: str) -> Loader:
    def unreadable(path: Path, exc: SourceError) -> None:
        raise AssertionError(f"{path}: {exc}")

    index = ModuleIndex([root])
    return Loader(Sources(index, unreadable), index, lambda module: module.partition(".")[0] in present, python=sys.version_info[:2], system=sys.platform)


@pytest.mark.parametrize("case", _CASES, ids=lambda case: case.name)
def test_the_packages_without_which_a_module_cannot_be_imported(case: _Case, needed: "dict[str, tuple[Path, list[str]]]") -> None:
    root, real = needed[case.name]
    loader = _loader(root)
    assert {need.module for need in loader.load(loader.index.resolve(case.entry)).needs} == case.needs
    assert set(real) == case.needs


# --------------------------------------------------------------------------------------------------------------------
# where a module is looked for


def test_a_folder_called_like_a_known_distribution_is_no_module_unless_it_is_a_package(tmp_path: Path) -> None:
    root = _project(tmp_path, {"docker/healthcheck.py": "", "tools/run.py": "import docker\n", "redis/__init__.py": ""})
    index = ModuleIndex([root], is_known=lambda name: name in ("docker", "redis"))
    assert not index.is_first_party("docker") and index.is_first_party("redis")
    assert ModuleIndex([root]).is_first_party("docker")


def test_a_script_finds_the_modules_beside_it_and_a_module_of_a_package_does_not(tmp_path: Path) -> None:
    root = _project(tmp_path, {"scripts/run.py": "import helper\n", "scripts/helper.py": "", "pkg/helper.py": ""})
    index = ModuleIndex([root])
    assert index.places.is_sibling(root / "scripts/run.py", "helper") and not index.places.is_sibling(root / "pkg/b.py", "helper")


def test_the_first_folder_of_the_search_path_wins_and_a_later_one_can_be_added(tmp_path: Path) -> None:
    root = _project(tmp_path, {"one/mod.py": "", "two/mod.py": "", "two/other.py": ""})
    index = ModuleIndex([root / "one"])
    assert not index.is_first_party("other")
    index.extend([root / "two"])
    assert index.resolve("mod") == [root / "one/mod.py"] and index.resolve("other") == [root / "two/other.py"]


def test_names_count_exactly_on_every_file_system(tmp_path: Path) -> None:
    folders = Folders()
    root = _project(tmp_path, {"pkg/Mod.py": ""})
    assert folders.below(root, "pkg.Mod")[1] == root / "pkg/Mod.py" and folders.below(root, "pkg.mod")[1] is None


def test_the_packages_around_a_file_and_the_folder_they_are_imported_from(tmp_path: Path) -> None:
    root = _project(tmp_path, {"src/a/__init__.py": "", "src/a/b/__init__.py": "", "src/a/b/c.py": "", "src/setup.py": ""})
    folders = Folders()
    assert folders.package_files(root / "src/a/b/c.py") == [root / "src/a/__init__.py", root / "src/a/b/__init__.py"]
    assert folders.package_root(root / "src/a/b/c.py") == root / "src" == folders.package_root(root / "src/setup.py")


def test_the_way_to_a_module_is_told_in_dotted_names(tmp_path: Path) -> None:
    root = _project(tmp_path, {"src/a/__init__.py": "", "src/a/b.py": "from a import c\n", "src/a/c.py": "import absent_a\n"})
    index = ModuleIndex([root, root / "src"])
    loader = Loader(Sources(index, lambda path, exc: None), index, lambda module: False)
    found = loader.load(index.resolve("a.b"))
    assert [(need.path.name, need.line, need.module) for need in found.needs] == [("c.py", 1, "absent_a")]
    assert chain(found.parents, found.needs[0].path, index) == "a.b -> a.c"


# --------------------------------------------------------------------------------------------------------------------
# answers


def test_the_file_that_is_started_runs_its_main_block(tmp_path: Path) -> None:
    root = _project(tmp_path, {"run.py": "if __name__ == '__main__':\n    import absent_a\n"})
    loader = _loader(root)
    assert not loader.load([root / "run.py"]).needs
    assert [need.module for need in loader.load([root / "run.py"], main=root / "run.py").needs] == ["absent_a"]


def test_a_marked_import_is_followed_only_when_the_marker_does_not_count(tmp_path: Path) -> None:
    root = _project(tmp_path, {"pkg/b.py": "import absent_a  # optional-import-ok: the caller installs it\n"})
    index = ModuleIndex([root])
    sources = Sources(index, lambda path, exc: None)
    assert not Loader(sources, index, lambda module: False).load([root / "pkg/b.py"]).needs
    assert Loader(sources, index, lambda module: False, marker=False).load([root / "pkg/b.py"]).needs


def test_a_file_that_is_no_python_is_reported_once_and_loads_nothing(tmp_path: Path) -> None:
    root = _project(tmp_path, {"pkg/b.py": "def (:\n", "pkg/entry.py": "import pkg.b\nfrom pkg import b\n"})
    seen: "list[str]" = []
    index = ModuleIndex([root])
    loader = Loader(Sources(index, lambda path, exc: seen.append(path.name)), index, lambda module: False)
    assert not loader.load(index.resolve("pkg.entry")).needs and seen == ["b.py"]


def test_an_answer_that_nobody_can_give_does_not_become_a_yes_or_a_no(tmp_path: Path) -> None:
    guarded = "try:\n    import absent_a\nexcept ImportError:\n    import absent_b\n"
    root = _project(tmp_path, {"pkg/b.py": guarded})
    index = ModuleIndex([root])
    loader = Loader(Sources(index, lambda path, exc: None), index, lambda module: None if module == "absent_a" else False)
    assert not loader.load([root / "pkg/b.py"]).needs


def test_a_reader_is_freed_without_the_garbage_collector_although_its_file_imports_names(tmp_path: Path) -> None:
    source = "from os import path\nfrom .flags import HAS_X\nif HAS_X:\n    import x\ndef work():\n    return path\n"
    collecting = gc.isenabled()
    gc.disable()
    try:
        tree = ast.parse(source)
        function = weakref.ref(tree.body[-1])
        reader = read_module(tmp_path / "a.py", source, tree)
        imports = reader.imports
        del tree, reader
        assert function() is None and [imp.module for imp in imports] == ["os", "flags", "x"]
    finally:
        if collecting:
            gc.enable()
