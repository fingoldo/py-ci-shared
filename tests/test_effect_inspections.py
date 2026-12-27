"""What counts as looking at an effect, for ``effect_assertion_parity``: how mocks and inspections are spelled, helpers, real databases, and which modules
are judged."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from _effect_parity_forms import assert_one_walk_judges_the_same
from py_ci_shared.effect_assertion_parity import assert_effects_are_asserted, build_import_map, find_unasserted_effects

_METHOD = "def save(conn, ok=True):\n    if ok:\n        conn.commit()\n"
_FUNCTION = "from driver import commit\n\n\ndef save(conn):\n    commit(conn)\n"
_IMPORTS = (
    "from typing import cast\nfrom unittest import TestCase, mock\nfrom unittest.mock import DEFAULT, MagicMock, Mock, call, patch\n"
    "from unittest.mock import patch as p\n\nimport pytest\n\nimport store\n\n\n"
)


@pytest.fixture(autouse=True)
def _one_walk_judges_the_same(tmp_path):
    """Whatever repository a test wrote, the gate that reads it in one walk says what the import map and the check say one after the other."""
    yield
    assert_one_walk_judges_the_same(tmp_path)


def _write(root: Path, files: "dict[str, str]") -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _found(root: Path, files: "dict[str, str]") -> "list[str]":
    """The findings of the gate for a repository that consists of *files*."""
    return sorted(find_unasserted_effects(_write(root, files), build_import_map(root)))


def _test(*lines: str, arguments: str = "conn") -> str:
    """A test file with one test, which saves and then runs *lines*."""
    return _IMPORTS + f"def test_it({arguments}):\n    store.save(conn)\n" + "".join(f"    {line}\n" for line in lines)


@pytest.mark.parametrize(
    "lines",
    [
        ["conn.commit.assert_called_once()"],
        ["assert conn.commit.called"],
        ["assert conn.commit.call_count == 1"],
        ["assert 1 == conn.commit.call_count"],
        ["assert conn.commit.call_count"],
        ["assert len(conn.commit.call_args_list) == 1"],
        ["assert conn.commit.call_args is not None"],
        ["assert conn.commit.mock_calls == [call()]"],
        ["args, _ = conn.commit.call_args", "assert args == ()"],
        ["c = conn.commit", "c.assert_called_once()"],
        ["getattr(conn, 'commit').assert_called_once()"],
        ["cast(Mock, conn.commit).assert_called_once()"],
        ["conn.commit.return_value.result.assert_called_once()"],
        ["for m in (conn.commit, conn.close):", "    m.assert_called_once()"],
        ["for m, times in ((conn.commit, 1), (conn.close, 0)):", "    assert m.call_count == times"],
        ["assert conn.mock_calls == [call.commit()]"],
        ["assert conn.method_calls == [mock.call.execute('x'), mock.call.commit()]"],
        ["assert call.commit() in conn.mock_calls"],
        ["assert conn.mock_calls.count(call.commit()) == 1"],
        ["conn.assert_has_calls([call.commit()])"],
        ["assert [c[0] for c in conn.method_calls] == ['execute', 'commit']"],
        ["assert 'commit' in [c[0] for c in conn.method_calls]"],
        ["names = [name for name, _, _ in conn.mock_calls]", "assert 'cursor().execute' in names", "assert 'commit' in names"],
        ["assert conn.mock_calls[-1][0] == 'commit'"],
        ["TestCase().assertEqual([c[0] for c in conn.method_calls], ['execute', 'commit'])"],
        ["assert conn.rollback.called or conn.commit.called"],
        ["assert conn.result and conn.commit.called"],
    ],
    ids=lambda lines: " ".join(lines),
)
def test_an_assertion_that_needs_the_call_is_an_inspection(tmp_path: Path, lines: "list[str]"):
    assert _found(tmp_path, {"store.py": _METHOD, "tests/test_store.py": _test(*lines)}) == []


@pytest.mark.parametrize(
    "lines",
    [
        ["conn.commit.assert_not_called()"],
        ["conn.commit.assert_not_awaited()"],
        ["assert not conn.commit.called"],
        ["assert conn.commit.called is False"],
        ["assert conn.commit.call_count == 0"],
        ["assert conn.commit.call_count < 1"],
        ["assert not conn.commit.call_count"],
        ["assert conn.commit.call_args is None"],
        ["assert conn.commit.call_args_list == []"],
        ["assert len(conn.commit.call_args_list) == 0"],
        ["assert not any(c.args for c in conn.commit.call_args_list)"],
        ["assert conn.result and not conn.commit.called"],
        ["assert not (conn.rollback.called or conn.commit.called)"],
        ["assert conn.mock_calls != [call.commit()]"],
        ["assert call.commit() not in conn.mock_calls"],
        ["assert conn.mock_calls.count(call.commit()) == 0"],
        ["assert 'commit' not in [c[0] for c in conn.method_calls]"],
        ["assert len(conn.method_calls) == 2, 'commit'"],
        ["print('commit', conn.mock_calls)"],
        ["assert conn.name == 'commit'"],
        ["never = conn.commit", "never.assert_not_called()"],
        ["assert conn.result, conn.commit.call_args_list"],
        ["conn.commit.called"],
        ["conn.commit.assert_called_once"],
    ],
    ids=lambda lines: " ".join(lines),
)
def test_an_assertion_that_holds_without_the_call_is_none(tmp_path: Path, lines: "list[str]"):
    """The test passes as well with ``conn.commit()`` deleted, which is what the gate says of the module."""
    assert _found(tmp_path, {"store.py": _METHOD, "tests/test_store.py": _test(*lines)}) == ["store.py::commit"]


@pytest.mark.parametrize(
    ("line", "looks"),
    [
        ("self.assertTrue(conn.commit.called)", True),
        ("self.assertEqual(conn.commit.call_count, 1, 'one commit')", True),
        ("self.assertIsNotNone(conn.commit.call_args)", True),
        ("self.assertIn(call.commit(), conn.mock_calls)", True),
        ("self.assertFalse(conn.commit.called, 'no commit')", False),
        ("self.assertEqual(conn.commit.call_count, 0)", False),
        ("self.assertEqual(0, len(conn.commit.call_args_list))", False),
        ("self.assertIsNone(conn.commit.call_args)", False),
        ("self.assertNotIn(call.commit(), conn.mock_calls)", False),
    ],
)
def test_the_assertions_of_unittest_are_read_the_same_way(tmp_path: Path, line: str, looks: bool):
    test = _IMPORTS + f"class StoreTest(TestCase):\n    def test_it(self):\n        conn = MagicMock()\n        store.save(conn)\n        {line}\n"
    assert _found(tmp_path, {"store.py": _METHOD, "tests/test_store.py": test}) == ([] if looks else ["store.py::commit"])


def _samples(text: str) -> "dict[str, str]":
    """The code below each line ``## name``."""
    parts = re.split(r"^## (.+)\n", text, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


_BOUND = _samples(
    """
## with patch as
def test_it(conn):
    with patch('store.commit') as m:
        store.save(conn)
    m.assert_called_once()
## with patch, target by keyword
def test_it(conn):
    with patch(target='store.commit') as m:
        store.save(conn)
    m.assert_called_once()
## with a renamed patch
def test_it(conn):
    with p('store.commit') as m:
        store.save(conn)
    m.assert_called_once()
## with patch.object
def test_it(conn):
    with mock.patch.object(store, 'commit') as m:
        store.save(conn)
    m.assert_called_once()
## with patch.multiple
def test_it(conn):
    with patch.multiple(store, commit=DEFAULT) as made:
        store.save(conn)
    made['commit'].assert_called_once()
## a decorator
@patch('store.close')
@patch('store.commit')
def test_it(m, closed, conn):
    store.save(conn)
    m.assert_called_once()
## a decorator of the class
@patch('store.commit')
class TestStore:
    @patch('store.close')
    def test_it(self, closed, m):
        store.save(1)
        m.assert_called_once()
## mocker.patch
def test_it(mocker, conn):
    m = mocker.patch('store.commit')
    store.save(conn)
    m.assert_called_once()
## mocker.patch.object
def test_it(mocker, conn):
    m = mocker.patch.object(store, 'commit')
    store.save(conn)
    m.assert_called_once()
## mocker.spy
def test_it(mocker, conn):
    m = mocker.spy(store, 'commit')
    store.save(conn)
    m.assert_called_once()
## a patcher that is started
def test_it(conn):
    patcher = patch('store.commit')
    m = patcher.start()
    store.save(conn)
    m.assert_called_once()
## a patcher in setUp
class StoreTest(TestCase):
    def setUp(self):
        patcher = patch('store.commit')
        self.m = patcher.start()
        self.addCleanup(patcher.stop)

    def test_it(self):
        store.save(1)
        self.m.assert_called_once()
## enterContext
class StoreTest(TestCase):
    def test_it(self):
        m = self.enterContext(patch('store.commit'))
        store.save(1)
        m.assert_called_once()
## a mock that is handed in
def test_it(monkeypatch):
    m = MagicMock()
    monkeypatch.setattr(store, 'commit', m)
    store.save(1)
    m.assert_called_once()
## a mock handed in by its dotted name
def test_it(monkeypatch):
    m = MagicMock()
    monkeypatch.setattr('store.commit', m)
    store.save(1)
    m.assert_called_once()
## patch with new
def test_it():
    m = MagicMock()
    with patch('store.commit', new=m):
        store.save(1)
    m.assert_called_once()
## a mock that is assigned
def test_it():
    m = MagicMock()
    store.commit = m
    store.save(1)
    m.assert_called_once()
## two targets of one assignment
def test_it():
    store.commit = m = MagicMock()
    store.save(1)
    m.assert_called_once()
## a mock given to the constructor
def test_it():
    m = MagicMock()
    conn = Mock(commit=m)
    store.save(conn)
    m.assert_called_once()
## an attached mock
def test_it():
    m, conn = MagicMock(), MagicMock()
    conn.attach_mock(m, 'commit')
    store.save(conn)
    m.assert_called_once()
## a fixture that yields it
@pytest.fixture
def m():
    with patch('store.commit') as made:
        yield made


def test_it(m):
    store.save(1)
    m.assert_called_once()
## a fixture with a name of its own
@pytest.fixture(name='m')
def _m(mocker):
    return mocker.patch('store.commit')


def test_it(m):
    store.save(1)
    m.assert_called_once()
"""
)


@pytest.mark.parametrize("test", _BOUND.values(), ids=_BOUND.keys())
def test_a_mock_is_known_under_the_name_that_the_test_gives_it(tmp_path: Path, test: str):
    files = {"driver.py": "commit = close = None\n", "store.py": _FUNCTION, "tests/test_store.py": _IMPORTS + test}
    assert _found(tmp_path, files) == []
    silent = {"tests/test_store.py": files["tests/test_store.py"].replace(".assert_called_once()", ".assert_not_called()")}
    assert _found(tmp_path, silent) == ["store.py::commit"]


def test_a_name_belongs_to_the_test_that_binds_it(tmp_path: Path):
    """The same letter stands for another mock in the next test."""
    code = "def save(conn):\n    conn.commit()\n    conn.rollback()\n"
    first = "def test_a(conn):\n    m = conn.commit\n    store.save(m)\n\n\n"
    second = "def test_b(conn):\n    m = conn.rollback\n    store.save(conn)\n    m.assert_called_once()\n"
    assert _found(tmp_path, {"store.py": code, "tests/test_store.py": _IMPORTS + first + second}) == ["store.py::commit"]


def test_a_name_defined_by_itself_ends(tmp_path: Path):
    names = "m = m.start()\na = b\nb = a\n\n\n@pytest.fixture\ndef conn(conn):\n    yield conn\n\n\n"
    test = "def test_it(conn):\n    store.save(conn)\n    m.assert_called_once()\n    a.assert_called()\n"
    assert _found(tmp_path, {"store.py": _METHOD, "tests/test_store.py": _IMPORTS + names + test}) == ["store.py::commit"]


_CHECK = "def check(conn):\n    conn.commit.assert_called_once()\n"
_HELPERS = {
    "imported by name": (_CHECK, "from tests._d import check\n", "def test_it(conn):\n    store.save(conn)\n    check(conn)\n"),
    "imported under another name": (_CHECK, "from tests._d import check as ck\n", "def test_it(conn):\n    store.save(conn)\n    ck(conn)\n"),
    "through its module": (_CHECK, "from tests import _d\n", "def test_it(conn):\n    store.save(conn)\n    _d.check(conn)\n"),
    "through a renamed module": (_CHECK, "import tests._d as d\n", "def test_it(conn):\n    store.save(conn)\n    d.check(conn)\n"),
    "a method of an imported base class": (
        "class Checks:\n    def check(self, conn):\n        conn.commit.assert_called_once()\n",
        "from tests._d import Checks\n",
        "class TestStore(Checks):\n    def test_it(self, conn):\n        store.save(conn)\n        self.check(conn)\n",
    ),
    "a method of an imported double": (
        "class Db:\n    def check(self):\n        self.conn.commit.assert_called_once()\n",
        "from tests._d import Db\n",
        "def test_it():\n    db = Db()\n    store.save(db.conn)\n    db.check()\n",
    ),
    "one that calls another": (
        "def _one(m):\n    m.assert_called_once()\n\n\ndef check(conn):\n    _one(conn.commit)\n",
        "from tests._d import check\n",
        "def test_it(conn):\n    store.save(conn)\n    check(conn)\n",
    ),
    "one that is given the mock": (
        "def check(m):\n    return m.call_args_list\n",
        "from tests._d import check\n",
        "def test_it(conn):\n    store.save(conn)\n    assert len(check(conn.commit)) == 1\n",
    ),
    "one that is given the mock by name": (
        "def check(what, m):\n    m.assert_called_once()\n",
        "from tests._d import check\n",
        "def test_it(conn):\n    store.save(conn)\n    check('saved', m=conn.commit)\n",
    ),
}


@pytest.mark.parametrize(("helper", "how", "test"), _HELPERS.values(), ids=_HELPERS.keys())
def test_a_helper_inspects_for_the_test_that_calls_it(tmp_path: Path, helper: str, how: str, test: str):
    files = {"store.py": _METHOD, "tests/__init__.py": "", "tests/_d.py": helper, "tests/test_store.py": f"import store\n{how}\n\n{test}"}
    assert _found(tmp_path, files) == []
    blind = helper.replace("assert_called_once()", "assert_not_called()").replace("call_args_list", "name")
    assert _found(tmp_path, {"tests/_d.py": blind}) == ["store.py::commit"]


def test_a_helper_of_the_same_name_that_is_not_imported_says_nothing(tmp_path: Path):
    test = "import store\n\n\ndef test_it(conn):\n    store.save(conn)\n    other = object()\n    other.check(conn)\n"
    assert _found(tmp_path, {"store.py": _METHOD, "tests/_d.py": _CHECK, "tests/test_store.py": test}) == ["store.py::commit"]


def test_a_helper_that_looks_at_another_mock_says_nothing(tmp_path: Path):
    helper = "def check(m):\n    m.assert_called_once()\n"
    test = "import store\nfrom tests._d import check\n\n\ndef test_it(conn):\n    store.save(conn)\n    check(conn.close)\n"
    assert _found(tmp_path, {"store.py": _METHOD, "tests/_d.py": helper, "tests/test_store.py": test}) == ["store.py::commit"]


@pytest.mark.parametrize("asks", ["def test_it(conn):\n", "@pytest.mark.usefixtures('conn')\ndef test_it():\n    conn = store\n"])
def test_a_fixture_inspects_for_the_test_that_asks_for_it(tmp_path: Path, asks: str):
    conftest = "import pytest\n\n\n@pytest.fixture\ndef conn():\n    made = object()\n    yield made\n    made.commit.assert_called_once()\n"
    files = {"store.py": _METHOD, "tests/conftest.py": conftest, "tests/test_store.py": f"import pytest\nimport store\n\n\n{asks}    store.save(conn)\n"}
    assert _found(tmp_path, files) == []
    assert _found(tmp_path, {"tests/test_store.py": "import store\n\n\ndef test_it():\n    store.save(1)\n"}) == ["store.py::commit"]


def test_a_conftest_fixture_hands_out_the_mock(tmp_path: Path):
    conftest = "import pytest\n\n\n@pytest.fixture\ndef committed(mocker):\n    return mocker.patch('store.commit')\n"
    test = "import store\n\n\ndef test_it(committed):\n    store.save(1)\n    committed.assert_called_once()\n"
    assert _found(tmp_path, {"driver.py": "commit = None\n", "store.py": _FUNCTION, "tests/conftest.py": conftest, "tests/test_store.py": test}) == []


_PG = "import sqlite3\n\n\ndef make():\n    return sqlite3.connect(':memory:')\n\n\ndef see(conn):\n    conn.rollback.assert_called_once()\n"
_CONFTEST = (
    "import pytest\nfrom tests.helpers.pg import make, see\n\n\n@pytest.fixture\ndef db():\n    return make()\n\n\n"
    "@pytest.fixture\ndef watched(conn):\n    yield conn\n    see(conn)\n"
)


def test_the_order_of_the_files_is_no_order_of_the_calls(tmp_path: Path):
    """``conftest.py`` is read before ``helpers/pg.py``, which its fixtures call."""
    files = {
        "store.py": _METHOD,
        "tests/__init__.py": "",
        "tests/helpers/__init__.py": "",
        "tests/helpers/pg.py": _PG,
        "tests/conftest.py": _CONFTEST,
    }
    assert _found(tmp_path, {**files, "tests/test_store.py": "import store\n\n\ndef test_it(db):\n    store.save(db)\n"}) == []
    files["store.py"] = _METHOD.replace("commit", "rollback")
    assert _found(tmp_path, {**files, "tests/test_store.py": "import store\n\n\ndef test_it(watched):\n    store.save(watched)\n"}) == []
    assert _found(tmp_path, {**files, "tests/test_store.py": "import store\n\n\ndef test_it(conn):\n    store.save(conn)\n"}) == ["store.py::rollback"]


_DATABASES = _samples(
    """
## renamed driver
import sqlite3 as sq


def test_it():
    conn = sq.connect(':memory:')
    store.save(conn)
## connect by name
from sqlite3 import connect


def test_it():
    conn = connect(':memory:')
    store.save(conn)
## psycopg
import psycopg


def test_it(dsn):
    with psycopg.connect(dsn) as conn:
        store.save(conn)
## asyncpg
import asyncpg


async def test_it(dsn):
    conn = await asyncpg.connect(dsn)
    store.save(conn)
## an asynchronous connection
import psycopg


async def test_it(dsn):
    conn = await psycopg.AsyncConnection.connect(dsn)
    store.save(conn)
## a pool
import asyncpg


async def test_it(dsn):
    async with asyncpg.create_pool(dsn) as pool:
        store.save(pool)
## an engine in the test
from sqlalchemy import create_engine


def test_it():
    store.save(create_engine('sqlite://').connect())
## a function of the file
import sqlite3


def _db():
    return sqlite3.connect(':memory:')


def test_it():
    store.save(_db())
## a fixture behind a fixture
import sqlite3
import pytest


@pytest.fixture
def db():
    return sqlite3.connect(':memory:')


@pytest.fixture
def one(db):
    return db


@pytest.fixture
def two(one):
    return one


def test_it(two):
    store.save(two)
## setUp
import sqlite3
from unittest import TestCase


class StoreTest(TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')

    def test_it(self):
        store.save(self.conn)
"""
)


@pytest.mark.parametrize("test", _DATABASES.values(), ids=_DATABASES.keys())
def test_a_real_database_is_known_in_every_spelling(tmp_path: Path, test: str):
    files = {"store.py": _METHOD, "tests/test_store.py": f"import store\n{test}"}
    assert _found(tmp_path, files) == []
    for opener, other in (("sqlite3", "socket"), ("psycopg", "socket"), ("asyncpg", "socket"), ("create_engine", "create_mock")):
        files["tests/test_store.py"] = files["tests/test_store.py"].replace(opener, other)
    assert _found(tmp_path, files) == ["store.py::commit"]


_TWO_CLASSES = """
import sqlite3
from unittest import TestCase

import store


class A(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')

    def test_a(self):
        assert self.db


class B(TestCase):
    def setUp(self):
        self.db = None

    def test_b(self):
        store.save(self.db)
"""


def test_the_set_up_of_another_class_is_no_database_of_this_one(tmp_path: Path):
    assert _found(tmp_path, {"store.py": _METHOD, "tests/test_store.py": _TWO_CLASSES}) == ["store.py::commit"]


_OWNER = "import sqlite3\n\n\ndef save(path):\n    db = sqlite3.connect(path)\n    db.commit()\n"
_OWNER_BY_NAME = "from sqlite3 import connect\n\n\ndef save(path):\n    db = connect(path)\n    db.commit()\n"


@pytest.mark.parametrize("code", [_OWNER, _OWNER_BY_NAME])
def test_a_module_that_opens_its_database_is_run_for_real(tmp_path: Path, code: str):
    assert _found(tmp_path, {"store.py": code, "tests/test_store.py": "import store\n\n\ndef test_it(tmp_path):\n    store.save(tmp_path / 'x.db')\n"}) == []


@pytest.mark.parametrize(
    ("code", "replaces"),
    [
        (_OWNER, "with patch('sqlite3.connect'):"),
        (_OWNER, "with patch('store.sqlite3.connect'):"),
        (_OWNER, "with patch('store.sqlite3'):"),
        (_OWNER, "with patch.object(sqlite3, 'connect'):"),
        (_OWNER, "with patch.object(store, 'sqlite3'):"),
        (_OWNER, "if monkeypatch.setattr(sqlite3, 'connect', fake) is None:"),
        (_OWNER, "if monkeypatch.setattr(store.sqlite3, 'connect', fake) is None:"),
        (_OWNER, "if monkeypatch.setitem(sys.modules, 'sqlite3', fake) is None:"),
        (_OWNER, "with patch.dict(sys.modules, {'sqlite3': fake}):"),
        (_OWNER_BY_NAME, "with patch('store.connect'):"),
        (_OWNER_BY_NAME, "with patch.object(store, 'connect'):"),
    ],
)
def test_a_test_that_replaces_the_driver_runs_nothing_for_real(tmp_path: Path, code: str, replaces: str):
    imports = "import sqlite3\nimport sys\nfrom unittest.mock import patch\n\nimport store\n\n\n"
    test = f"{imports}def test_it(monkeypatch, fake):\n    {replaces}\n        store.save('x')\n"
    assert _found(tmp_path, {"store.py": code, "tests/test_store.py": test}) == ["store.py::commit"]


def test_a_connect_of_something_else_is_no_driver(tmp_path: Path):
    test = "from unittest.mock import patch\nimport store\n\n\ndef test_it(path):\n    with patch('websockets.connect'):\n        store.save(path)\n"
    assert _found(tmp_path, {"store.py": _OWNER, "tests/test_store.py": test}) == []


_OTHER = {"other.py": "X = 1\n", "tests/test_other.py": "import other\n\n\ndef test_it():\n    assert other.X == 1\n"}


class TestWhichModulesAreJudged:
    def test_one_that_no_test_imports_is_reported(self, tmp_path: Path):
        import_map = build_import_map(_write(tmp_path, {**_OTHER, "store.py": _METHOD}))
        assert import_map == {"other.py": ["tests/test_other.py"]}
        assert find_unasserted_effects(tmp_path, import_map) == {
            "store.py::commit": "store.py calls `commit(...)` and no test imports it, so deleting it would not fail a single one"
        }
        with pytest.raises(pytest.fail.Exception, match="no test imports it"):
            assert_effects_are_asserted(tmp_path, import_map)

    def test_a_plain_dict_is_judged_as_it_is_given(self, tmp_path: Path):
        import_map = build_import_map(_write(tmp_path, {**_OTHER, "store.py": _METHOD}))
        assert find_unasserted_effects(tmp_path, dict(import_map)) == {}

    def test_the_floor_counts_the_modules_with_a_test(self, tmp_path: Path):
        import_map = build_import_map(_write(tmp_path, {"store.py": _METHOD, "tests/test_none.py": "def test_it():\n    assert True\n"}))
        with pytest.raises(pytest.fail.Exception, match=r"holds 0 module\(s\)"):
            assert_effects_are_asserted(tmp_path, import_map)

    def test_the_files_beside_the_tests_are_not_judged(self, tmp_path: Path):
        beside = {"conftest.py": _METHOD, "tests/_db.py": _METHOD, "test/helper.py": _METHOD, "test_flat.py": _METHOD}
        assert _found(tmp_path, {**_OTHER, **beside}) == []

    def test_a_program_called_like_a_test_is_judged_and_vouches_for_nothing(self, tmp_path: Path):
        program = "import store\n\n\ndef main(conn):\n    store.save(conn)\n    conn.commit.assert_called_once()\n    conn.rollback()\n"
        assert _found(tmp_path, {**_OTHER, "store.py": _METHOD, "bench/floor_test.py": program}) == ["bench/floor_test.py::rollback", "store.py::commit"]

    @pytest.mark.parametrize("looks", [True, False])
    def test_a_test_file_with_the_name_behind(self, tmp_path: Path, looks: bool):
        test = "import store\n\n\ndef test_it(conn):\n    store.save(conn)\n" + ("    conn.commit.assert_called_once()\n" if looks else "")
        assert _found(tmp_path, {"store.py": _METHOD, "store_test.py": test}) == ([] if looks else ["store.py::commit"])

    def test_one_that_is_not_there_is_reported(self, tmp_path: Path):
        root = _write(tmp_path, {"pkg/store.py": "X = 1\n", "pkg/tests/test_store.py": "import store\n"})
        import_map = build_import_map(root / "pkg")
        assert list(find_unasserted_effects(root / "pkg", import_map)) == []
        assert list(find_unasserted_effects(root, import_map)) == ["store.py::<missing>"]
        with pytest.raises(pytest.fail.Exception, match=r"is no file below"):
            assert_effects_are_asserted(root, import_map)


@pytest.mark.parametrize("imports", ["from ..store import save", "from ..store import save as s\nsave = s", "from .. import store\nsave = store.save"])
@pytest.mark.parametrize("below", ["", "src/"])
def test_a_relative_import_in_a_test_reaches_the_module(tmp_path: Path, below: str, imports: str):
    files = {f"{below}pkg/__init__.py": "", f"{below}pkg/store.py": _METHOD, f"{below}pkg/tests/__init__.py": ""}
    test = f"import sqlite3\n{imports}\n\n\ndef test_it(conn):\n    save(conn)\n"
    assert build_import_map(_write(tmp_path, {**files, f"{below}pkg/tests/test_store.py": test}))[f"{below}pkg/store.py"] == [f"{below}pkg/tests/test_store.py"]
    assert _found(tmp_path, {}) == [f"{below}pkg/store.py::commit"]


def test_a_relative_import_in_a_repository_that_is_a_package(tmp_path: Path):
    test = "import sqlite3\nfrom .. import store\n\n\ndef test_it():\n    store.save(sqlite3.connect(':memory:'))\n"
    files = {"__init__.py": "", "store.py": _METHOD, "tests/__init__.py": "", "tests/test_store.py": test}
    assert build_import_map(_write(tmp_path, files))["store.py"] == ["tests/test_store.py"]
    assert _found(tmp_path, {}) == []


_SILENT = "import store\n\n\ndef test_it(conn):\n    assert store.save(conn) is None\n"


@pytest.mark.parametrize(
    ("code", "effect"),
    [
        ("def save(conn):\n    done = conn.commit\n    done()\n", "commit"),
        ("def save(conn):\n    getattr(conn, 'commit')()\n", "commit"),
        ("import asyncio\n\n\nasync def save(conn):\n    await asyncio.to_thread(conn.commit)\n", "commit"),
        ("def save(conn, pool):\n    pool.submit(conn.execute, 'DELETE FROM t')\n", "execute"),
        ("from threading import Thread\n\n\ndef save(conn):\n    Thread(target=conn.commit).start()\n", "commit"),
        ("from .retry import with_retry\n\n\ndef save(conn):\n    with_retry(conn.commit)\n", "commit"),
        ("from psycopg2.extras import execute_values as ev\n\n\ndef save(cur):\n    ev(cur, 'INSERT INTO t VALUES %s', [])\n", "execute_values"),
        ("SQL = 'DELETE FROM t'\n\n\ndef save(cur):\n    run = cur.execute\n    run(SQL)\n", "execute"),
        ("from pkg import db\n\n\ndef save(cur):\n    db.conn.commit()\n", "commit"),
        ("class Log(Cursor):\n    def execute(self, sql):\n        super().execute(sql)\n", "execute"),
        ("class Db:\n    def execute(self, sql):\n        self.cur.execute(sql)\n", "execute"),
    ],
)
def test_an_effect_under_another_name_is_one(tmp_path: Path, code: str, effect: str):
    assert _found(tmp_path, {"store.py": code, "tests/test_store.py": _SILENT}) == [f"store.py::{effect}"]


@pytest.mark.parametrize(
    "code",
    [
        "class Db:\n    def execute(self, sql):\n        return sql\n\n    def save(self, sql):\n        return self.execute(sql)\n",
        "class Db:\n    def execute(self, q): ...\n\n\nclass Sub(Db):\n    def save(self, q):\n        self.execute(q)\n        super().execute(q)\n",
        "class Db:\n    def execute(self, sql):\n        return sql\n\n\ndef save(sql):\n    db = Db()\n    return db.execute(sql) or Db().execute(sql)\n",
        "from own import execute\n\n\ndef save(sql):\n    return execute(sql)\n",
        "from own import execute as run\n\n\ndef save(sql):\n    return run(sql)\n",
        "def save(row, show):\n    show(row.commit)\n",
        "def save(cur, pool):\n    pool.submit(cur.execute, 'SELECT 1')\n",
        "ALL = 'SELECT a FROM t'\n\n\ndef save(cur):\n    cur.execute(ALL + ' WHERE x')\n",
        "def save(cur, name):\n    run = cur.execute\n    run('SELECT %s' % name)\n",
    ],
)
def test_what_is_no_effect(tmp_path: Path, code: str):
    assert _found(tmp_path, {"own.py": "def execute(sql):\n    return sql\n", "store.py": code, "tests/test_store.py": _SILENT}) == []


def test_a_function_that_a_module_only_passes_on_is_the_drivers(tmp_path: Path):
    code = "from own import execute_values\n\n\ndef save(cur):\n    execute_values(cur, 'INSERT', [])\n"
    files = {"own.py": "from psycopg2.extras import execute_values\n", "store.py": code, "tests/test_store.py": _SILENT}
    assert _found(tmp_path, files) == ["store.py::execute_values"]
