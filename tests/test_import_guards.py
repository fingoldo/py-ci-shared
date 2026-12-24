"""_import_guards: which imports of a file run in a given environment, and which of them the file can do without."""

from __future__ import annotations

import ast
import importlib
import importlib.util
import sys
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Optional

import _pytest.config
import pytest

from py_ci_shared._import_guards import _OWN_PLUGINS, COVERED, DEAD, RUNS, Env, ModuleImport, ModuleReader, plugin_module, read_module

_STANDARD = {"contextlib", "importlib", "json", "os", "platform", "pytest", "sys", "typing", "unittest"}

#: A file, and what becomes of its import of ``pywt`` on Python 3.11 under Linux, where neither ``pywt`` nor ``zst`` is installed: it runs and fails, the file
#: can do without it, it does not run at all, or the file has no such import that runs with it.
def _match_samples() -> "list[tuple[str, str, Optional[int]]]":
    if sys.version_info < (3, 10):
        return []  # no ``match`` to read
    return [("match", "import sys\nmatch sys.argv:\n    case []:\n        import pywt", RUNS)]


_SAMPLES: "list[tuple[str, str, Optional[int]]]" = [
    ("plain", "import pywt", RUNS),
    ("try pass", "try:\n    import pywt\nexcept ImportError:\n    pywt = None", COVERED),
    ("try raise", "try:\n    import pywt\nexcept ImportError:\n    raise", RUNS),
    ("try raise from", "try:\n    import pywt\nexcept ImportError as e:\n    raise RuntimeError('install x') from e", RUNS),
    ("try sys.exit text", "import sys\ntry:\n    import pywt\nexcept ImportError:\n    sys.exit('install the signal extra')", RUNS),
    ("try sys.exit 1", "import sys\ntry:\n    import pywt\nexcept ImportError:\n    print('x')\n    sys.exit(1)", RUNS),
    ("try sys.exit 0", "import sys\ntry:\n    import pywt\nexcept ImportError:\n    sys.exit(0)", COVERED),
    ("try SystemExit text", "try:\n    import pywt\nexcept ImportError:\n    raise SystemExit('install x')", RUNS),
    ("try pytest.skip", "import pytest\ntry:\n    import pywt\nexcept ImportError:\n    pytest.skip('x', allow_module_level=True)", COVERED),
    ("try wrong exc", "try:\n    import pywt\nexcept ValueError:\n    pass", RUNS),
    ("errors tuple name", "ERR = (ImportError, OSError)\ntry:\n    import pywt\nexcept ERR:\n    pywt = None", COVERED),
    ("TYPE_CHECKING", "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import pywt", DEAD),
    ("TYPE_CHECKING as TC", "from typing import TYPE_CHECKING as TC\nif TC:\n    import pywt", DEAD),
    ("typing as t", "import typing as t\nif t.TYPE_CHECKING:\n    import pywt", DEAD),
    ("not TYPE_CHECKING", "from typing import TYPE_CHECKING\nif not TYPE_CHECKING:\n    import pywt", RUNS),
    ("TYPE_CHECKING else", "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    pass\nelse:\n    import pywt", RUNS),
    ("suppress as s", "from contextlib import suppress as s\nwith s(ImportError):\n    import pywt", COVERED),
    ("suppress wrong", "from contextlib import suppress\nwith suppress(ValueError):\n    import pywt", RUNS),
    ("flag", "try:\n    import pywt\n    HAS = True\nexcept ImportError:\n    HAS = False\nif HAS:\n    import pywt.data", COVERED),
    ("flag else", "try:\n    import zst\n    HAS = True\nexcept ImportError:\n    HAS = False\nif HAS:\n    pass\nelse:\n    import pywt", RUNS),
    ("flag not", "try:\n    import zst\n    HAS = True\nexcept ImportError:\n    HAS = False\nif not HAS:\n    import pywt", RUNS),
    ("missing flag", "MISSING = False\ntry:\n    import pywt\nexcept ImportError:\n    MISSING = True\nif not MISSING:\n    import pywt.data", COVERED),
    ("err is None", "_err = None\ntry:\n    import pywt\nexcept ImportError as e:\n    _err = e\nif _err is None:\n    import pywt.data", COVERED),
    ("name is not None", "try:\n    import pywt\nexcept ImportError:\n    pywt = None\nif pywt is not None:\n    import pywt.data", COVERED),
    ("name is None pass", "try:\n    import pywt\nexcept ImportError:\n    pywt = None\nif pywt is None:\n    pass\nelse:\n    import pywt.data", COVERED),
    ("find_spec", "import importlib.util\nif importlib.util.find_spec('pywt'):\n    import pywt", DEAD),
    ("find_spec is not None", "from importlib.util import find_spec\nif find_spec('pywt') is not None:\n    import pywt", DEAD),
    ("find_spec is None", "from importlib.util import find_spec\nif find_spec('pywt') is None:\n    import pywt", RUNS),
    ("find_spec as fs", "from importlib.util import find_spec as fs\nif fs('pywt') is not None:\n    import pywt", DEAD),
    ("HAS = find_spec", "import importlib.util\nHAS = importlib.util.find_spec('pywt') is not None\nif HAS:\n    import pywt", DEAD),
    ("HAS = bool find_spec", "import importlib.util\nHAS = bool(importlib.util.find_spec('pywt'))\nif HAS:\n    import pywt", DEAD),
    (
        "_has function",
        "import importlib.util\ndef _has(n):\n    return importlib.util.find_spec(n) is not None\nHAS = _has('pywt')\nif HAS:\n    import pywt",
        DEAD,
    ),
    (
        "_has try function",
        (
            "import importlib\n"
            "def _has(n):\n"
            "    try:\n"
            "        importlib.import_module(n)\n"
            "    except ImportError:\n"
            "        return False\n"
            "    return True\n"
            "if _has('pywt'):\n"
            "    import pywt"
        ),
        DEAD,
    ),
    (
        "_has try else function",
        (
            "import importlib\n"
            "def _has(n):\n"
            "    try:\n"
            "        importlib.import_module(n)\n"
            "        return True\n"
            "    except ImportError:\n"
            "        return False\n"
            "if _has('pywt'):\n"
            "    import pywt"
        ),
        DEAD,
    ),
    (
        "_missing function",
        "import importlib.util\ndef _missing(n):\n    return importlib.util.find_spec(n) is None\nif not _missing('pywt'):\n    import pywt",
        DEAD,
    ),
    (
        "_missing function on",
        "import importlib.util\ndef _missing(n):\n    return importlib.util.find_spec(n) is None\nif _missing('zst'):\n    import pywt",
        RUNS,
    ),
    (
        "no arg function",
        "def have():\n    try:\n        import pywt\n    except ImportError:\n        return False\n    return True\nif have():\n    import pywt.data",
        DEAD,
    ),
    ("version old", "import sys\nif sys.version_info < (3, 9):\n    import pywt", DEAD),
    ("version new", "import sys\nif sys.version_info >= (3, 9):\n    import pywt", RUNS),
    ("version >3.11", "import sys\nif sys.version_info > (3, 11):\n    import pywt", RUNS),
    ("version <=3.11", "import sys\nif sys.version_info <= (3, 11):\n    import pywt", DEAD),
    ("version [:2]<=3.11", "import sys\nif sys.version_info[:2] <= (3, 11):\n    import pywt", RUNS),
    ("version [0]==2", "import sys\nif sys.version_info[0] == 2:\n    import pywt", DEAD),
    ("version major", "import sys\nif sys.version_info.major < 3:\n    import pywt", DEAD),
    ("version minor", "import sys\nif sys.version_info.minor >= 12:\n    import pywt", DEAD),
    ("version chain", "import sys\nif (3, 8) <= sys.version_info < (3, 11):\n    import pywt", DEAD),
    ("version micro", "import sys\nif sys.version_info >= (3, 11, 4):\n    import pywt", RUNS),
    ("version flag", "import sys\nPY312 = sys.version_info >= (3, 12)\nif PY312:\n    import pywt", DEAD),
    ("platform win32", "import sys\nif sys.platform == 'win32':\n    import pywt", DEAD),
    ("platform linux", "import sys\nif sys.platform == 'linux':\n    import pywt", RUNS),
    ("platform startswith", "import sys\nif sys.platform.startswith('win'):\n    import pywt", DEAD),
    ("platform in", "import sys\nif sys.platform in ('win32', 'cygwin'):\n    import pywt", DEAD),
    ("os.name", "import os\nif os.name == 'nt':\n    import pywt", DEAD),
    ("os.name flag", "import os\nWIN = os.name == 'nt'\nif not WIN:\n    import pywt", RUNS),
    ("platform.system", "import platform\nif platform.system() == 'Windows':\n    import pywt", DEAD),
    ("platform.system lower", "import platform\nif platform.system().lower() == 'windows':\n    import pywt", DEAD),
    ("if False", "if False:\n    import pywt", DEAD),
    ("if 0", "if 0:\n    import pywt", DEAD),
    ("DEBUG const", "DEBUG = False\nif DEBUG:\n    import pywt", DEAD),
    ("HAS True const", "HAS = True\nif HAS:\n    import pywt", RUNS),
    ("main block, imported", "if __name__ == '__main__':\n    import pywt", DEAD),
    ("importorskip", "import pytest\npytest.importorskip('pywt')\nimport pywt", DEAD),
    ("importorskip assigned", "import pytest\nx = pytest.importorskip('pywt', reason='x')\nimport pywt", DEAD),
    ("importorskip other absent", "import pytest\npytest.importorskip('zst')\nimport pywt", DEAD),
    ("importorskip other there", "import pytest\npytest.importorskip('json')\nimport pywt", RUNS),
    ("importorskip after", "import pytest\nimport pywt\npytest.importorskip('pywt')", RUNS),
    ("importorskip loop", "import pytest\nfor m in ('zst', 'pywt'):\n    pytest.importorskip(m)\nimport pywt", DEAD),
    (
        "skip if not has",
        "import pytest\nfrom importlib.util import find_spec\nif find_spec('pywt') is None:\n    pytest.skip('x', allow_module_level=True)\nimport pywt",
        DEAD,
    ),
    ("raise if not has", "from importlib.util import find_spec\nif find_spec('pywt') is None:\n    raise SystemExit('install signal')\nimport pywt", RUNS),
    ("skip on linux", "import pytest, sys\nif sys.platform != 'win32':\n    pytest.skip('x', allow_module_level=True)\nimport pywt", DEAD),
    ("SkipTest", "import unittest\ntry:\n    import zst\nexcept ImportError:\n    raise unittest.SkipTest('x')\nimport pywt", DEAD),
    ("raise on old python", "import sys\nif sys.version_info < (3, 12):\n    raise RuntimeError('3.12')\nimport pywt", DEAD),
    ("sys.modules stub", "import sys\nsys.modules['pywt'] = object()\nimport pywt", COVERED),
    ("sys.modules setdefault", "import sys\nsys.modules.setdefault('pywt', object())\nimport pywt", COVERED),
    ("in sys.modules", "import sys\nif 'pywt' in sys.modules:\n    import pywt", COVERED),
    ("import_module literal", "import importlib\nw = importlib.import_module('pywt')", RUNS),
    ("__import__ literal", "w = __import__('pywt.data')", RUNS),
    ("import_module in try", "import importlib\ntry:\n    w = importlib.import_module('pywt')\nexcept ImportError:\n    w = None", COVERED),
    ("class body", "class A:\n    import pywt", RUNS),
    ("function body", "def f():\n    import pywt", None),
    ("with open", "with open('f') as fh:\n    import pywt", RUNS),
    ("loop", "for i in range(3):\n    import pywt", RUNS),
    ("while True", "while True:\n    import pywt\n    break", RUNS),
    *_match_samples(),
    ("handler fallback, first absent", "try:\n    import zst\nexcept ImportError:\n    import pywt", RUNS),
    ("handler fallback, first there", "try:\n    import json\nexcept ImportError:\n    import pywt", DEAD),
    ("handler, nothing imported", "try:\n    pass\nexcept ImportError:\n    import pywt", RUNS),
    ("try else", "try:\n    import json\nexcept ImportError:\n    pass\nelse:\n    import pywt", RUNS),
    ("try else absent", "try:\n    import zst\nexcept ImportError:\n    pass\nelse:\n    import pywt", DEAD),
    ("finally", "try:\n    pass\nfinally:\n    import pywt", RUNS),
    ("tomllib", "try:\n    import tomllib\nexcept ImportError:\n    import pywt", DEAD),
    ("nested try", "try:\n    import zst\nexcept ImportError:\n    try:\n        import pywt\n    except ImportError:\n        pywt = None", COVERED),
    ("walrus", "from importlib.util import find_spec\nif (spec := find_spec('pywt')) is not None:\n    import pywt", DEAD),
    ("and", "from importlib.util import find_spec\nimport sys\nif sys.platform == 'linux' and find_spec('pywt'):\n    import pywt", DEAD),
    ("or", "from importlib.util import find_spec\nif find_spec('pywt') or find_spec('zst'):\n    import pywt", DEAD),
    ("or there", "from importlib.util import find_spec\nif find_spec('json') or find_spec('zst'):\n    import pywt", RUNS),
    ("all gen", "from importlib.util import find_spec\nif all(find_spec(n) for n in ('json', 'pywt')):\n    import pywt", DEAD),
    ("any gen", "from importlib.util import find_spec\nif any(find_spec(n) for n in ('json', 'pywt')):\n    import pywt", RUNS),
    ("all list", "from importlib.util import find_spec\nA = find_spec('json')\nB = find_spec('pywt')\nif all([A, B]):\n    import pywt", DEAD),
    ("mention", "from importlib.util import find_spec\nif check(find_spec('pywt')):\n    import pywt", COVERED),
    ("unknown test", "import os\nif os.environ.get('CI'):\n    import pywt", RUNS),
    ("both branches", "import sys\nif sys.platform == 'win32':\n    HAS = True\nelse:\n    HAS = False\nif HAS:\n    import pywt", DEAD),
    ("gpu available", "try:\n    import json\n    GPU = json.cuda.is_available()\nexcept ImportError:\n    GPU = False\nif GPU:\n    import pywt", COVERED),
    ("ifexp", "from importlib.util import find_spec\nHAS = True if find_spec('pywt') else False\nif HAS:\n    import pywt", DEAD),
    ("flag no handler assign", "HAS = False\ntry:\n    import pywt\n    HAS = True\nexcept ImportError:\n    pass\nif HAS:\n    import pywt.data", COVERED),
    (
        "suppress flag",
        "from contextlib import suppress\nHAS = False\nwith suppress(ImportError):\n    import pywt\n    HAS = True\nif HAS:\n    import pywt.data",
        COVERED,
    ),
    ("else flag", "try:\n    import pywt\nexcept ImportError:\n    HAS = False\nelse:\n    HAS = True\nif HAS:\n    import pywt.data", COVERED),
    ("except as deleted", "try:\n    import pywt\nexcept ImportError as e:\n    err = str(e)\nelse:\n    err = ''\nif not err:\n    import pywt.data", COVERED),
]
_BY_NAME = {name: (source, level) for name, source, level in _SAMPLES}


def _env(*present: str, python: "Optional[tuple[int, int]]" = (3, 11), system: Optional[str] = "linux", main: bool = False, exact: bool = True) -> Env:
    def has(path: Path, imp: ModuleImport) -> Optional[bool]:
        top = imp.module.partition(".")[0]
        if top == "tomllib":
            return None if python is None else python >= (3, 11)
        return top in _STANDARD or top in present

    return Env(python=python, system=system, has=has, main=main, exact=exact)


def _level(reader: ModuleReader, env: Env, module: str = "pywt") -> Optional[int]:
    levels = [imp.when(env) for imp in reader.imports if imp.module.partition(".")[0] == module]
    return max(levels) if levels else None


def _read(source: str, *, pytest_file: bool = False) -> ModuleReader:
    return read_module(Path("x.py"), source, ast.parse(source), pytest_file=pytest_file)


@pytest.mark.parametrize("name", _BY_NAME)
def test_what_becomes_of_an_import_behind_a_guard(name: str) -> None:
    source, level = _BY_NAME[name]
    assert _level(_read(source), _env()) == level


# --------------------------------------------------------------------------------------------------------------------
# the interpreter as the judge

#: Samples whose answer is not the interpreter's, each with the reason.
_NOT_COMPARED = {
    "handler, nothing imported": "nothing in the try can fail, and the reader does not say so",
    "version micro": "the reader knows major and minor only",
    "match": "the reader does not know what ``sys.argv`` will hold",
}


@pytest.fixture
def judge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> "Iterator[Path]":
    """A folder with stand-ins for both packages, called as nothing that is installed; the samples leave no module behind."""
    for name in ("absent_wavelets", "absent_zst"):
        (tmp_path / "stand_ins" / name).mkdir(parents=True)
        for file in ("__init__.py", "data.py", "plugin.py"):
            (tmp_path / "stand_ins" / name / file).write_text("", encoding="utf-8")
    (tmp_path / "f").write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CI", "1")
    before = dict(sys.modules)
    yield tmp_path / "stand_ins"
    _forget()
    assert set(before) - set(sys.modules) == set()


def _forget() -> None:
    for name in [name for name in sys.modules if name.startswith("absent_")]:
        del sys.modules[name]
    importlib.invalidate_caches()


def _starts(source: str) -> bool:
    """Whether the code ends without an error; a skipped test file and ``sys.exit(0)`` are none."""
    _forget()
    try:
        exec(compile(source, "sample.py", "exec"), {"__name__": "sample"})
    except (pytest.skip.Exception, unittest.SkipTest):
        return True
    except SystemExit as end:
        return not end.code
    except Exception:
        return False
    return True


@pytest.mark.parametrize("name", [name for name in _BY_NAME if name not in _NOT_COMPARED])
def test_an_import_runs_unguarded_exactly_when_the_code_needs_the_package_to_start(name: str, judge: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _BY_NAME[name][0].replace("pywt", "absent_wavelets").replace("zst", "absent_zst")
    without = _starts(source)
    monkeypatch.syspath_prepend(str(judge))
    with_it = _starts(source.replace("absent_zst", "never_there"))
    env = Env(sys.version_info[:2], sys.platform, _is_installed, False, True)
    monkeypatch.undo()  # the reader is asked about an environment without the stand-ins
    _forget()
    assert (_level(_read(source), env, "absent_wavelets") == RUNS) == (with_it and not without)


def _is_installed(path: Path, imp: ModuleImport) -> bool:
    return importlib.util.find_spec(imp.module.partition(".")[0]) is not None


# --------------------------------------------------------------------------------------------------------------------
# other environments, other readings


def _sample(name: str) -> ModuleReader:
    return _read(_BY_NAME[name][0])


def test_a_flag_lets_the_import_run_where_the_package_is_there() -> None:
    assert _level(_sample("flag"), _env("pywt")) == RUNS


def test_the_main_block_runs_only_in_the_file_that_is_started() -> None:
    assert _level(_sample("main block, imported"), _env(main=True)) == RUNS


def test_an_unknown_version_or_system_leaves_the_import_running() -> None:
    assert _level(_sample("version old"), _env(python=None)) == RUNS
    assert _level(_sample("platform win32"), _env(system=None)) == RUNS
    assert _level(_sample("tomllib"), _env(python=None)) == COVERED  # it runs or it does not: nobody can tell


def test_a_fallback_for_an_older_python_is_needed_there() -> None:
    assert _level(_sample("tomllib"), _env(python=(3, 10))) == RUNS


def test_the_inexact_reading_takes_a_handler_with_a_hint_for_a_guard() -> None:
    inexact = _env(exact=False)
    assert _level(_read("try:\n    import pywt\nexcept ImportError:\n    raise RuntimeError('install signal')"), inexact) == COVERED
    assert _level(_sample("importorskip other absent"), inexact) == RUNS
    assert _level(_sample("importorskip"), inexact) == COVERED


@pytest.mark.parametrize(
    ("source", "level"),
    [
        ("def pytest_configure(config):\n    import pywt", RUNS),
        ("def pytest_configure(config):\n    if config:\n        import pywt", RUNS),
        ("import sys\ndef pytest_configure(config):\n    if sys.version_info < (3, 12):\n        return\n    import pywt", DEAD),
        ("pytest_plugins = ['json', 'pywt.plugin']", RUNS),
        ("pytest_plugins = 'json,pywt.plugin'", RUNS),
        ("pytest_plugins = ['json']\npytest_plugins += ['pywt.plugin']", RUNS),
        ("def pytest_unconfigured():\n    import pywt", None),
    ],
)
def test_a_conftest_also_loads_its_plugins_and_runs_its_session_hooks(source: str, level: Optional[int]) -> None:
    assert _level(_read(source, pytest_file=True), _env()) == level
    assert _level(_read(source), _env()) is None


def test_the_plugins_that_pytest_ships_are_named_by_their_module() -> None:
    assert plugin_module("pytester") == "_pytest.pytester" and plugin_module("randomly") == "randomly"


def test_the_list_of_pytests_own_plugins_is_the_one_of_the_installed_pytest() -> None:
    assert set(_pytest.config.builtin_plugins) <= _OWN_PLUGINS, "a newer pytest ships more plugins: add their names"


def test_the_marker_stands_with_the_import_it_excuses() -> None:
    source = "import pywt  # optional-import-ok: the job installs it from a wheel\nimport zst\n"
    assert [(imp.module, imp.line, imp.marked) for imp in _read(source).imports] == [("pywt", 1, True), ("zst", 2, False)]


def test_a_stand_in_that_the_file_puts_into_sys_modules_is_reported() -> None:
    assert _read("import sys\nsys.modules['pywt'] = object()\nimport pywt\n").stubs == {"pywt"}


def test_an_import_keeps_its_names_and_its_level() -> None:
    (imp,) = _read("from ..pkg import a, b as c\n").imports
    assert (imp.level, imp.module, tuple(imp.names)) == (2, "pkg", ("a", "b"))
