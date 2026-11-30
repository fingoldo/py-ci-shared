"""Tests for the effect/assertion pairing check.

Each one is written against the shape that motivated the check: a module that writes to a database
through a mock, and a test that runs it and looks only at what came back.
"""

from __future__ import annotations

from pathlib import Path
import pytest

from py_ci_shared.effect_assertion_parity import (
    assert_effects_are_asserted,
    build_import_map,
    find_unasserted_effects,
)


def _write(tmp_path, name, body):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


class TestItFindsTheShapeThatMotivatedIt:
    def test_a_commit_no_importing_test_inspects_is_reported(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n    return 1\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\n\n\ndef test_it_returns_one(mocker):\n    assert store.save(object()) == 1\n",
        )

        problems = find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})

        assert list(problems) == ["store.py::commit"]
        assert "deleting it would not fail a single one" in problems["store.py::commit"]

    def test_a_commit_an_importing_test_asserts_on_is_not_reported(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\nfrom unittest.mock import MagicMock\n\n\n"
            "def test_it_commits():\n    conn = MagicMock()\n    store.save(conn)\n    conn.commit.assert_called_once()\n",
        )

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    @pytest.mark.parametrize("inspection", ["called", "call_count", "call_args", "assert_called", "assert_not_called"])
    def test_every_way_of_looking_at_a_mock_counts(self, tmp_path, inspection):
        _write(tmp_path, "store.py", "def save(cur):\n    cur.execute('INSERT')\n")
        suffix = "()" if inspection.startswith("assert_") else ""
        _write(
            tmp_path,
            "tests/test_store.py",
            f"import store\n\n\ndef test_it(mock_cur):\n    store.save(mock_cur)\n    mock_cur.execute.{inspection}{suffix}\n",
        )

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}


class TestItDoesNotGuessFromText:
    def test_the_word_commit_in_a_comment_does_not_count(self, tmp_path):
        """A text search would pass this. The check walks attribute chains, so it does not."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\n\n\ndef test_it(conn):\n    # commit.assert_called_once() would go here\n    store.save(conn)\n",
        )

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]

    def test_a_local_variable_named_commit_does_not_count(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\n\n\ndef test_it(conn):\n    commit = True\n    assert commit\n    store.save(conn)\n",
        )

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]


class TestThePopulationIsTheImportingTests:
    def test_an_unrelated_test_asserting_on_commit_does_not_excuse_the_module(self, tmp_path):
        """Suite-wide "somebody asserts on commit somewhere" would be satisfied by one unrelated test
        and would gate nothing, which is why the importing tests are the population."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "other.py", "def other(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_other.py",
            "import other\n\n\ndef test_it(conn):\n    other.other(conn)\n    conn.commit.assert_called_once()\n",
        )
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(conn):\n    store.save(conn)\n")

        problems = find_unasserted_effects(
            tmp_path,
            {"store.py": ["tests/test_store.py"], "other.py": ["tests/test_other.py"]},
        )

        assert list(problems) == ["store.py::commit"]


class TestTheRatchet:
    def test_an_accepted_entry_does_not_fail(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(conn):\n    store.save(conn)\n")

        assert_effects_are_asserted(tmp_path, {"store.py": ["tests/test_store.py"]}, accepted=["store.py::commit"])

    def test_a_new_entry_fails_and_names_it(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n    conn.rollback()\n")
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(conn):\n    store.save(conn)\n")

        # `pytest.fail` raises `Failed`, which derives from BaseException rather than Exception,
        # so catching `Exception` here would let the failure through and the test would pass
        # for the wrong reason -- while reporting that the ratchet does not work.
        with pytest.raises(pytest.fail.Exception, match=r"store\.py::rollback"):
            assert_effects_are_asserted(tmp_path, {"store.py": ["tests/test_store.py"]}, accepted=["store.py::commit"])


class TestTheImportMapItBuilds:
    def test_a_direct_import_is_an_edge(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it():\n    assert store\n")

        assert build_import_map(tmp_path) == {"store.py": ["tests/test_store.py"]}

    def test_one_level_of_transitivity_is_followed(self, tmp_path):
        """A test that imports `pipeline` reaches `pipeline/replay.py` without naming it, and the
        effects live in the submodule."""
        _write(tmp_path, "pipeline/__init__.py", "from pipeline import replay\n")
        _write(tmp_path, "pipeline/replay.py", "def go(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_pipeline.py", "import pipeline\n\n\ndef test_it():\n    assert pipeline\n")

        assert build_import_map(tmp_path)["pipeline/replay.py"] == ["tests/test_pipeline.py"]

    def test_a_src_layout_module_is_reached_by_its_installed_name(self, tmp_path):
        """`src/pkg/x.py` is imported as `pkg.x`; without `src_dir` the map would be empty and the
        check would silently report nothing at all."""
        _write(tmp_path, "src/pkg/__init__.py", "")
        _write(tmp_path, "src/pkg/store.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "from pkg import store\n\n\ndef test_it():\n    assert store\n")

        assert build_import_map(tmp_path, src_dir="src")["src/pkg/store.py"] == ["tests/test_store.py"]

    def test_a_repository_imported_as_a_package_is_reached(self, tmp_path):
        _write(tmp_path, "data.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_data.py", "from dashboard import data\n\n\ndef test_it():\n    assert data\n")

        assert build_import_map(tmp_path, package_name="dashboard")["data.py"] == ["tests/test_data.py"]

    def test_tests_are_not_reported_as_modules(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/helpers.py", "import store\n")
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it():\n    assert store\n")

        assert all(not key.startswith("tests/") for key in build_import_map(tmp_path))


class TestTheOtherMockingIdiom:
    """`patch.object(...) as name` binds the mock to a BARE NAME, not to an attribute chain.

    It is the commoner idiom for a module-level function, and matching only `x.effect.assert_*`
    missed it: the check reported `execute_values` as uninspected while a three-line test was
    inspecting it. Found by running the check against a fix written for its own finding.
    """

    def test_a_patched_module_function_asserted_by_bare_name_counts(self, tmp_path):
        _write(tmp_path, "store.py", "def save(cur, rows):\n    execute_values(cur, 'INSERT', rows)\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "from unittest.mock import patch\n\nimport store\n\n\n"
            "def test_it(cur):\n"
            "    with patch.object(store, 'execute_values') as execute_values:\n"
            "        store.save(cur, [])\n"
            "    execute_values.assert_called_once()\n",
        )

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_a_mock_bound_under_a_name_of_its_own_counts(self, tmp_path):
        """`as mock_ev` is what real tests write, and the bare-name rule above cannot see it: the
        assertion reads `mock_ev.assert_called_once()`, which names no effect.

        Measured on production_scrapers: five modules were reported while five real tests were
        asserting the cursor, the SQL and the rows under a name of their own. The check has to
        follow the binding or it spends the operator's time on its own blind spot.
        """
        _write(tmp_path, "store.py", "def save(cur, rows):\n    execute_values(cur, 'INSERT', rows)\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "from unittest.mock import patch\n\nimport store\n\n\n"
            "def test_it(cur):\n"
            "    with patch('store.execute_values') as mock_ev:\n"
            "        store.save(cur, [])\n"
            "    assert mock_ev.call_args.args[2] == []\n",
        )

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_the_decorator_form_counts_too(self, tmp_path):
        """`@patch(...)` injects the mock as a PARAMETER, which is the same binding problem with a
        different syntax."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "from unittest.mock import patch\n\nimport store\n\n\n" "@patch('store.commit')\n" "def test_it(fake):\n" "    fake.assert_called_once()\n",
        )

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_a_patch_of_something_else_bound_under_a_name_does_not_count(self, tmp_path):
        """The alias is credited with the effect it PATCHES, not with being a mock at all. A patched
        unrelated collaborator asserted by bare name leaves the module reported -- otherwise the
        relaxation would excuse every test that mocks anything."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "from unittest.mock import patch\n\nimport store\n\n\n"
            "def test_it(conn):\n"
            "    with patch('store.notify') as mock_notify:\n"
            "        store.save(conn)\n"
            "    mock_notify.assert_called_once()\n",
        )

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]

    def test_a_bare_name_that_is_not_an_effect_still_does_not_count(self, tmp_path):
        """The relaxation is scoped to the effect names themselves, so an unrelated mock asserted
        by bare name does not excuse the module."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\n\n\ndef test_it(conn, notifier):\n    store.save(conn)\n    notifier.assert_called_once()\n",
        )

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]


class TestTheAsyncInspectionNames:
    """An `AsyncSession` is inspected through `await_*`, and only one of those names was listed.

    Found on glossum, whose every session is async: a test asserting on
    `session.execute.await_args_list` read as inspecting nothing, and its module stayed reported
    while eight assertions walked the awaited calls.
    """

    @pytest.mark.parametrize("reader", ["await_args", "await_args_list", "await_count"])
    def test_every_awaited_call_reader_counts(self, tmp_path, reader):
        _write(tmp_path, "store.py", "async def save(session):\n    await session.execute('INSERT')\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\n\n\nasync def test_it(session):\n" "    await store.save(session)\n" f"    assert session.execute.{reader}\n",
        )

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_an_unrelated_await_attribute_does_not_count(self, tmp_path):
        """Scoped to the effect names, like every other relaxation here: a notifier's awaited calls
        say nothing about whether the commit was looked at."""
        _write(tmp_path, "store.py", "async def save(session):\n    await session.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\n\n\nasync def test_it(session, notifier):\n" "    await store.save(session)\n    assert notifier.await_count == 1\n",
        )

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]


class TestAFixtureThatHandsOutARealSession:
    """The third shape, and the one with the best evidence behind it.

    A project whose `db_session` fixture is bound to a live server -- glossum requires `_test` in the
    URL and wraps every test in a SAVEPOINT it rolls back -- exercises its writes against Postgres
    itself. There is no mock anywhere to assert on. The session arrives by fixture, so neither the
    test nor the module ever calls `connect`, and both earlier recognitions miss it.

    Worth stating plainly: adding this did NOT move glossum's own count, because its CLI tests mock
    the session with `AsyncMock` and its 55 entries are real. It closes the false-positive class for
    the tests that do use the fixture, and for the next repository laid out this way.
    """

    _CONFTEST = (
        "import pytest\nfrom sqlalchemy.ext.asyncio import create_async_engine\n\n\n"
        "@pytest.fixture(scope='session')\ndef _db_engine():\n    return create_async_engine('postgresql+asyncpg:///x_test')\n\n\n"
        "@pytest.fixture\ndef db_session(_db_engine):\n    return _db_engine.connect()\n"
    )

    def test_a_test_asking_for_the_session_fixture_is_running_for_real(self, tmp_path):
        _write(tmp_path, "store.py", "async def save(session):\n    await session.execute('INSERT')\n    await session.commit()\n")
        _write(tmp_path, "tests/conftest.py", self._CONFTEST)
        _write(tmp_path, "tests/test_store.py", "import store\n\n\nasync def test_it(db_session):\n    await store.save(db_session)\n")

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_the_fixture_that_opens_it_counts_as_well_as_the_one_that_requests_it(self, tmp_path):
        """`_db_engine` -> `db_session` is the ordinary split, so the resolution has to follow one
        level -- but only one, rather than becoming a dependency solver."""
        _write(tmp_path, "store.py", "async def save(session):\n    await session.commit()\n")
        _write(tmp_path, "tests/conftest.py", self._CONFTEST)
        _write(tmp_path, "tests/test_store.py", "import store\n\n\nasync def test_it(_db_engine):\n    await store.save(_db_engine)\n")

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_a_test_that_mocks_the_session_instead_is_still_reported(self, tmp_path):
        """The case glossum is actually in: a fixture exists, and these tests do not use it."""
        _write(tmp_path, "store.py", "async def save(session):\n    await session.commit()\n")
        _write(tmp_path, "tests/conftest.py", self._CONFTEST)
        _write(
            tmp_path,
            "tests/test_store.py",
            "from unittest.mock import AsyncMock\n\nimport store\n\n\nasync def test_it():\n    await store.save(AsyncMock())\n",
        )

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]

    def test_a_fixture_that_touches_no_database_does_not_count(self, tmp_path):
        """A `session` fixture handing out a mock is the defect, not the excuse."""
        _write(tmp_path, "store.py", "async def save(session):\n    await session.commit()\n")
        _write(
            tmp_path,
            "tests/conftest.py",
            "from unittest.mock import AsyncMock\n\nimport pytest\n\n\n@pytest.fixture\ndef db_session():\n    return AsyncMock()\n",
        )
        _write(tmp_path, "tests/test_store.py", "import store\n\n\nasync def test_it(db_session):\n    await store.save(db_session)\n")

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]


class TestAModuleThatOpensItsOwnConnection:
    """A structural fact that decides what evidence is even POSSIBLE.

    A module handed a `conn` can be given a mock, and a test that then asserts nothing about it is
    the case this whole check exists for. A module that calls `sqlite3.connect(...)` itself offers no
    such seam: a test either patches the driver -- visibly -- or runs the real thing.

    Measured on autopsia: `loinc_ru` installs into a temp SQLite and asserts through `display_ru()`,
    its own production read path, which never touches a mock and never opens a connection of its own.
    Demanding a mock assertion there is demanding something the design does not permit.
    """

    _SELF_CONNECTING = "import sqlite3\n\n\ndef install(db_path):\n    db = sqlite3.connect(db_path)\n    db.execute('CREATE TABLE t (a)')\n    db.commit()\n\n\ndef read(db_path):\n    return sqlite3.connect(db_path).execute('SELECT a FROM t').fetchone()\n"

    def test_a_test_that_reads_back_through_the_modules_own_reader_counts(self, tmp_path):
        _write(tmp_path, "store.py", self._SELF_CONNECTING)
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\n\n\ndef test_it(tmp_path):\n    store.install(tmp_path / 'v.sqlite')\n    assert store.read(tmp_path / 'v.sqlite') is None\n",
        )

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_a_test_that_patches_the_driver_is_mocking_after_all(self, tmp_path):
        """The escape hatch has to close, or a self-connecting module would be excused by the very
        tests that mock it away."""
        _write(tmp_path, "store.py", self._SELF_CONNECTING)
        _write(
            tmp_path,
            "tests/test_store.py",
            "from unittest.mock import patch\n\nimport store\n\n\ndef test_it():\n" "    with patch('sqlite3.connect'):\n        store.install('x')\n",
        )

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == [
            "store.py::commit",
            "store.py::execute",
        ]

    def test_patch_object_on_the_driver_closes_it_too(self, tmp_path):
        _write(tmp_path, "store.py", self._SELF_CONNECTING)
        _write(
            tmp_path,
            "tests/test_store.py",
            "import sqlite3\nfrom unittest.mock import patch\n\nimport store\n\n\ndef test_it():\n"
            "    with patch.object(sqlite3, 'connect'):\n        store.install('x')\n",
        )

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == [
            "store.py::commit",
            "store.py::execute",
        ]

    def test_a_module_handed_a_connection_is_still_held_to_the_mock_assertion(self, tmp_path):
        """The relaxation is scoped to modules with no seam. One that takes `conn` HAS a seam, and a
        test that ignores it is exactly what this check was built to report."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(conn):\n    store.save(conn)\n")

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]

    def test_a_module_with_no_importing_test_at_all_is_still_reported(self, tmp_path):
        """Owning the connection is not a licence; something still has to run it."""
        _write(tmp_path, "store.py", self._SELF_CONNECTING)

        assert list(find_unasserted_effects(tmp_path, {"store.py": []})) == [
            "store.py::commit",
            "store.py::execute",
        ]


class TestATestThatRunsAgainstARealDatabase:
    """The case this module's own docstring told the operator to BASELINE by hand.

    Measured on autopsia: 22 vocabulary installers connect to SQLite themselves and each has a test
    that installs into a temp file and SELECTs the rows back -- 82 of its 93 reported effects, every
    one a false report, and every one strictly better evidence than the mock assertion the check was
    asking for.
    """

    def test_opening_a_database_counts_as_exercising_every_effect(self, tmp_path):
        _write(
            tmp_path,
            "store.py",
            "import sqlite3\n\n\ndef install(path):\n    db = sqlite3.connect(path)\n    db.execute('CREATE TABLE t (a)')\n    db.executemany('INSERT INTO t VALUES (?)', [(1,)])\n    db.commit()\n",
        )
        _write(
            tmp_path,
            "tests/test_store.py",
            "import sqlite3\n\nimport store\n\n\ndef test_it(tmp_path):\n"
            "    store.install(tmp_path / 'v.sqlite')\n"
            "    db = sqlite3.connect(tmp_path / 'v.sqlite')\n"
            "    assert db.execute('SELECT count(*) FROM t').fetchone()[0] == 1\n",
        )

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_a_postgres_driver_counts_the_same_way(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import psycopg2\n\nimport store\n\n\ndef test_it(dsn):\n    conn = psycopg2.connect(dsn)\n    store.save(conn)\n",
        )

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_patching_a_drivers_connect_is_not_running_against_one(self, tmp_path):
        """The distinction the whole relaxation rests on. `patch("sqlite3.connect")` is a call to
        `patch`, not to `connect` -- a test that mocks the driver is exactly the case this check
        exists for, and must stay reported."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "from unittest.mock import patch\n\nimport store\n\n\ndef test_it(conn):\n" "    with patch('sqlite3.connect'):\n        store.save(conn)\n",
        )

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]

    def test_an_unrelated_connect_does_not_count(self, tmp_path):
        """`self.pool.connect()` or a socket's `connect` is not a database driver, and crediting it
        would excuse a module because a test connected to something."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import socket\n\nimport store\n\n\ndef test_it(conn):\n    socket.socket().connect(('localhost', 1))\n    store.save(conn)\n",
        )

        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]


class TestAnExtractedAssertionHelperStillCounts:
    """A suite past a handful of effect tests extracts its session doubles and statement accessors.

    `duplicate_function_body` asks for exactly that, and so does every reviewer. The extraction moves
    `session.execute.await_args_list` out of the test file, and matching only the test's own
    attribute chains then reports the module as uninspected -- so the check would punish the refactor
    it should reward, and the punishment arrives later as someone inlining the helper back to silence
    a report. Measured on glossum: seven modules flipped back to reported the moment twenty copies of
    the same two accessors were collapsed into one shared module.
    """

    def test_a_helper_the_test_imports_is_credited(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.execute('INSERT INTO t VALUES (1)')\n    conn.commit()\n")
        _write(tmp_path, "tests/_doubles.py", "def statements(conn):\n    return [str(c.args[0]) for c in conn.execute.call_args_list]\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\nfrom tests._doubles import statements\n\n\ndef test_it(conn):\n"
            "    store.save(conn)\n    assert 'INSERT' in statements(conn)[0]\n    conn.commit.assert_called_once()\n",
        )

        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_a_helper_that_inspects_nothing_credits_nothing(self, tmp_path):
        """The teeth. A helper that merely BUILDS a double is not an assertion, and crediting every
        imported name would make the check pass for any test that imported anything."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.execute('INSERT INTO t VALUES (1)')\n")
        _write(tmp_path, "tests/_doubles.py", "from unittest.mock import MagicMock\n\n\ndef session_double():\n    return MagicMock()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\nfrom tests._doubles import session_double\n\n\ndef test_it():\n"
            "    conn = session_double()\n    store.save(conn)\n    assert conn is not None\n",
        )

        assert "store.py::execute" in find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})

    def test_a_same_named_local_function_is_not_the_helper(self, tmp_path):
        """Credit is scoped to names the file actually imports. A local function of the same name is
        a different function, and crediting it would let a rename satisfy the check silently."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.execute('INSERT INTO t VALUES (1)')\n")
        _write(tmp_path, "tests/_doubles.py", "def statements(conn):\n    return [str(c.args[0]) for c in conn.execute.call_args_list]\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\n\n\ndef statements(conn):\n    return []\n\n\ndef test_it(conn):\n" "    store.save(conn)\n    assert statements(conn) == []\n",
        )

        assert "store.py::execute" in find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})

    def test_a_helper_is_credited_only_for_what_it_inspects(self, tmp_path):
        """It reads `execute`, so it says nothing about `commit`. Crediting the whole effect set from
        one imported accessor would hide every unasserted commit in the suite that uses it."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.execute('INSERT INTO t VALUES (1)')\n    conn.commit()\n")
        _write(tmp_path, "tests/_doubles.py", "def statements(conn):\n    return [str(c.args[0]) for c in conn.execute.call_args_list]\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\nfrom tests._doubles import statements\n\n\ndef test_it(conn):\n"
            "    store.save(conn)\n    assert 'INSERT' in statements(conn)[0]\n",
        )

        problems = find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})
        assert "store.py::commit" in problems
        assert "store.py::execute" not in problems

    def test_a_helper_defined_in_a_test_file_is_not_collected(self, tmp_path):
        """Helpers are read from non-test modules only. A function inside another TEST file is that
        file's business, and crediting it across files would let one suite's assertions vouch for a
        different suite that merely borrowed the name."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.execute('INSERT INTO t VALUES (1)')\n")
        _write(tmp_path, "tests/test_other.py", "def statements(conn):\n    return [str(c.args[0]) for c in conn.execute.call_args_list]\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import store\nfrom tests.test_other import statements\n\n\ndef test_it(conn):\n" "    store.save(conn)\n    assert statements(conn) == []\n",
        )

        assert "store.py::execute" in find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})


class TestASrcLayoutResolvesWithoutBeingTold:
    """A src layout that nobody declared produced an EMPTY map, so the check passed vacuously.

    `build_import_map(root)` on `src/pkg/x.py` resolved no module, so no module could be reported,
    so the gate was green on a repository with seven real findings -- and green for the one reason a
    gate must never be green. Detection makes the default correct; an explicit `src_dir` still wins.
    """

    @staticmethod
    def _src_repo(tmp_path: Path) -> Path:
        _write(tmp_path, "src/pkg/__init__.py", "")
        _write(tmp_path, "src/pkg/store.py", "def save(conn):\n    conn.execute('INSERT INTO t VALUES (1)')\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "from pkg.store import save\n\n\ndef test_it(conn):\n    assert save(conn) is None\n")
        return tmp_path

    def test_the_map_is_not_empty(self, tmp_path: Path):
        root = self._src_repo(tmp_path)

        assert build_import_map(root), "a src layout resolved to no modules at all"

    def test_the_module_is_found_under_its_import_name(self, tmp_path: Path):
        root = self._src_repo(tmp_path)

        assert "src/pkg/store.py" in build_import_map(root)

    def test_its_effects_are_reported(self, tmp_path: Path):
        """The point: before detection this returned {} and read as a clean repository."""
        root = self._src_repo(tmp_path)

        problems = find_unasserted_effects(root, build_import_map(root))

        assert "src/pkg/store.py::commit" in problems
        assert "src/pkg/store.py::execute" in problems

    def test_an_explicit_src_dir_still_wins(self, tmp_path: Path):
        root = self._src_repo(tmp_path)

        assert build_import_map(root, src_dir="src", package_name="pkg") == build_import_map(root)

    def test_a_flat_layout_is_untouched(self, tmp_path: Path):
        """Detection must not change what already worked."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(conn):\n    assert store.save(conn) is None\n")

        assert "store.py" in build_import_map(tmp_path)

    def test_two_packages_under_src_are_both_mapped(self, tmp_path: Path):
        """Every package under src is importable by its own name, so every one is mapped; leaving the
        layout to the caller gave an empty map, the empty-population failure this detection exists for."""
        _write(tmp_path, "src/one/__init__.py", "")
        _write(tmp_path, "src/two/__init__.py", "")
        _write(tmp_path, "src/one/store.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "src/two/load.py", "def load(conn):\n    conn.execute('x')\n")
        _write(tmp_path, "tests/test_store.py", "from one.store import save\n\n\ndef test_it(conn):\n    assert save(conn) is None\n")
        _write(tmp_path, "tests/test_load.py", "from two import load\n\n\ndef test_it(conn):\n    assert load.load(conn) is None\n")

        import_map = build_import_map(tmp_path)
        assert import_map["src/one/store.py"] == ["tests/test_store.py"]
        assert import_map["src/two/load.py"] == ["tests/test_load.py"]
        assert set(find_unasserted_effects(tmp_path, import_map)) == {"src/one/store.py::commit", "src/two/load.py::execute"}


class TestExecuteIsAlsoAnOrdinaryWord:
    """A module that defines `execute` is not touching a database when it calls its own function.

    pyutilz's GraphQL wrapper defines `def execute(query, variables)` and a scheduler calls it as
    `graphql.execute(...)`. Both were reported, which sends the reader to write an assertion about a
    driver that is not there -- the same "fix that does not apply" this module already avoids for
    `hash()` and dict keys.
    """

    def test_a_module_calling_its_own_execute_is_not_reported(self, tmp_path: Path):
        _write(
            tmp_path,
            "client.py",
            "def execute(query):\n    return _send(query)\n\n\ndef _send(q):\n    return q\n\n\ndef run():\n    return execute('{ a }')\n",
        )
        _write(tmp_path, "tests/test_client.py", "import client\n\n\ndef test_it():\n    assert client.run() == '{ a }'\n")

        assert find_unasserted_effects(tmp_path, {"client.py": ["tests/test_client.py"]}) == {}

    def test_calling_a_sibling_modules_execute_is_not_reported(self, tmp_path: Path):
        _write(tmp_path, "client.py", "def execute(query):\n    return query\n")
        _write(tmp_path, "scheduler.py", "from . import client\n\n\ndef flows():\n    return client.execute('{ a }')\n")
        _write(tmp_path, "tests/test_scheduler.py", "import scheduler\n\n\ndef test_it():\n    assert scheduler.flows() == '{ a }'\n")

        assert find_unasserted_effects(tmp_path, {"scheduler.py": ["tests/test_scheduler.py"]}) == {}

    def test_a_real_cursor_execute_is_still_reported(self, tmp_path: Path):
        """The narrowing must not swallow the thing the check is for."""
        _write(tmp_path, "store.py", "def save(cur):\n    cur.execute('INSERT INTO t VALUES (1)')\n")
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(cur):\n    assert store.save(cur) is None\n")

        assert "store.py::execute" in find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})

    def test_a_driver_helper_imported_by_name_is_still_reported(self, tmp_path: Path):
        """`execute_values(cur, sql, rows)` from psycopg2.extras is a bare call AND a real effect."""
        _write(
            tmp_path,
            "store.py",
            "from psycopg2.extras import execute_values\n\n\ndef save(cur, rows):\n    execute_values(cur, 'INSERT INTO t VALUES %s', rows)\n",
        )
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(cur):\n    assert store.save(cur, []) is None\n")

        assert "store.py::execute_values" in find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})

    def test_a_third_party_session_execute_is_still_reported(self, tmp_path: Path):
        """The base being an imported NAME is not enough -- only a first-party module is exempt."""
        _write(tmp_path, "store.py", "import sqlalchemy\n\n\ndef save(session):\n    session.execute(sqlalchemy.text('DELETE FROM t'))\n")
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(session):\n    assert store.save(session) is None\n")

        assert "store.py::execute" in find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})


class TestARepositoryThatIsItselfAPackage:
    """`dashboard/__init__.py` at the root, tests importing `from dashboard import data`.

    Files map as bare `data.py` while every test names `dashboard.data`, so almost nothing
    matches and the map comes back nearly empty. Measured on one such repository: 2 modules
    resolved out of 250 files, and the check reported it clean. That is the same silent
    empty-population failure as the src layout, arriving through a different door.
    """

    @staticmethod
    def _repo(tmp_path: Path) -> Path:
        """A package-shaped repo whose test imports through the package name."""
        _write(tmp_path, "__init__.py", "")
        _write(tmp_path, "store.py", "def save(conn):\n    conn.execute('INSERT INTO t VALUES (1)')\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "from " + tmp_path.name + " import store\n\n\ndef test_it(conn):\n    assert store.save(conn) is None\n")
        return tmp_path

    def test_the_map_is_not_empty(self, tmp_path: Path):
        root = self._repo(tmp_path)

        assert build_import_map(root), "a package-shaped repo resolved no modules at all"

    def test_its_effects_are_reported(self, tmp_path: Path):
        """Before detection this returned {} and read as a clean repository."""
        root = self._repo(tmp_path)

        problems = find_unasserted_effects(root, build_import_map(root))

        assert "store.py::commit" in problems
        assert "store.py::execute" in problems

    def test_an_explicit_package_name_still_wins(self, tmp_path: Path):
        root = self._repo(tmp_path)

        assert build_import_map(root, package_name=root.name) == build_import_map(root)

    def test_a_repo_with_no_root_init_is_untouched(self, tmp_path: Path):
        """Detection must not change what already worked."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(conn):\n    assert store.save(conn) is None\n")

        assert "store.py" in build_import_map(tmp_path)


class TestANestedCheckoutIsNotThisRepository:
    """A worktree under `.claude/` is a full second copy, and scanning it is not free.

    Claude Code puts agent worktrees in `.claude/worktrees/`. Each is an entire checkout, so on a
    large repository the scan walks the tree once per worktree plus once for the tree itself. On
    mlframe that made 56,500 of 62,765 `.py` files copies: `build_import_map` ran past the suite's
    900-second timeout and the failure read as a hang, not as a directory that should never have
    been entered.

    The copies are not merely slow, they are WRONG: a module and its duplicate resolve to different
    flat names, so an effect can be paired with a test out of the copy rather than the real one.
    """

    def test_a_test_inside_a_nested_worktree_does_not_count_as_coverage(self, tmp_path):
        """The concrete harm, asserted where it actually lands: the map's TEST side.

        The copy's own `tests/test_store.py` matches `test_*.py`, imports `store`, and resolves to
        the REAL `store.py` -- so the effect gets paired with a test living in a throwaway checkout.
        Delete that worktree and the coverage this gate reported silently vanishes.

        Asserting on the map's KEYS instead proves nothing: a nested copy resolves to a module name
        nothing imports, so it never appears there. The first version of this test did that and
        passed against the unfixed scanner.
        """
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        copy = tmp_path / ".claude" / "worktrees" / "agent-abc"
        (copy / "tests").mkdir(parents=True)
        (copy / "store.py").write_text("def save(conn):\n    conn.commit()\n", encoding="utf-8")
        (copy / "tests" / "test_store.py").write_text("import store\n", encoding="utf-8")

        import_map = build_import_map(tmp_path)

        counted = [t for found in import_map.values() for t in found if ".claude" in t]
        assert not counted, f"a test inside a nested worktree was counted as coverage: {counted}"

    def test_the_other_nested_checkout_names_are_skipped_too(self, tmp_path):
        """`.tox`, `.eggs` and a vendored `site-packages` are the same mistake under other names."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        for junk in (".tox", "site-packages", ".eggs"):
            d = tmp_path / junk / "tests"
            d.mkdir(parents=True)
            (d / "test_store.py").write_text("import store\n", encoding="utf-8")

        import_map = build_import_map(tmp_path)

        counted = [t for found in import_map.values() for t in found if any(j in t for j in (".tox", "site-packages", ".eggs"))]
        assert not counted, f"tests from a vendored or throwaway tree were counted: {counted}"

    def test_one_file_is_parsed_once_however_many_names_reach_it(self, tmp_path, monkeypatch):
        """`by_module` holds up to three names per file; the edge pass must not re-read it each time.

        Not a timing assertion -- those are flaky. This counts the reads, which is the property the
        memoisation actually has.
        """
        import py_ci_shared.effect_assertion_parity as parity

        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "import store\n")

        reads: list = []
        real = parity._import_records
        monkeypatch.setattr(parity, "_import_records", lambda p: reads.append(p) or real(p))

        build_import_map(tmp_path, package_name="pkg", src_dir="src")

        store_reads = [p for p in reads if p.name == "store.py"]
        assert len(store_reads) == 1, f"store.py was parsed {len(store_reads)} times"


class TestAuditRegressions:
    def test_a_decorator_patch_binds_the_leading_parameter(self, tmp_path):
        """`@patch` injects into the LEADING parameters, bottom decorator first; `tmp_path` is a fixture."""
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "from unittest.mock import patch\n\nimport store\n\n\n@patch('store.commit')\ndef test_it(mock_commit, tmp_path):\n    tmp_path.assert_called_once()\n",
        )
        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]
        _write(
            tmp_path,
            "tests/test_store.py",
            "from unittest.mock import patch\n\nimport store\n\n\n@patch('store.commit')\ndef test_it(mock_commit, tmp_path):\n    mock_commit.assert_called_once()\n",
        )
        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_stacked_patches_map_bottom_up_and_new_injects_nothing(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        body = (
            "from unittest.mock import patch\n\nimport store\n\n\n"
            "@patch('store.commit')\n@patch('store.notify', new=None)\n@patch('store.log')\n"
            "def test_it(mock_log, {second}):\n    {second}.assert_called_once()\n"
        )
        _write(tmp_path, "tests/test_store.py", body.format(second="mock_commit"))
        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}
        _write(tmp_path, "tests/test_store.py", body.replace("def test_it(mock_log, {second})", "def test_it({second}, mock_commit)").format(second="mock_log"))
        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]

    def test_a_relative_import_in_a_package_init_is_an_edge(self, tmp_path):
        _write(tmp_path, "pkg/__init__.py", "from . import writer\n")
        _write(tmp_path, "pkg/writer.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_pkg.py", "import pkg\n\n\ndef test_it():\n    assert pkg\n")
        import_map = build_import_map(tmp_path)
        assert import_map.get("pkg/writer.py") == ["tests/test_pkg.py"]
        assert "pkg/writer.py::commit" in find_unasserted_effects(tmp_path, import_map)

    def test_an_object_imported_from_a_first_party_module_is_not_a_module(self, tmp_path):
        _write(tmp_path, "pkg/__init__.py", "")
        _write(tmp_path, "pkg/db.py", "conn = None\n")
        _write(tmp_path, "pkg/store.py", "from pkg.db import conn\n\n\ndef save():\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "from pkg import store\n\n\ndef test_it():\n    store.save()\n")
        assert list(find_unasserted_effects(tmp_path, {"pkg/store.py": ["tests/test_store.py"]})) == ["pkg/store.py::commit"]

    def test_an_imported_first_party_module_is_still_exempt_by_either_import_form(self, tmp_path):
        _write(tmp_path, "pkg/__init__.py", "")
        _write(tmp_path, "pkg/client.py", "def execute(q):\n    return q\n")
        _write(tmp_path, "pkg/a.py", "from pkg import client\n\n\ndef f():\n    return client.execute('x')\n")
        _write(tmp_path, "pkg/b.py", "import pkg.client as gql\n\n\ndef f():\n    return gql.execute('x')\n")
        _write(tmp_path, "tests/test_ab.py", "from pkg import a, b\n\n\ndef test_it():\n    assert a.f() == b.f()\n")
        assert find_unasserted_effects(tmp_path, {"pkg/a.py": ["tests/test_ab.py"], "pkg/b.py": ["tests/test_ab.py"]}) == {}

    def test_an_unrelated_sqlite_fixture_does_not_credit_the_module(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import sqlite3\n\nimport pytest\n\nimport store\n\n\n@pytest.fixture\ndef cache_db(tmp_path):\n    return sqlite3.connect(tmp_path / 'c.db')\n\n\n"
            "def test_cache(cache_db):\n    assert cache_db\n\n\ndef test_save(conn):\n    store.save(conn)\n",
        )
        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]

    def test_a_test_that_uses_the_database_and_the_module_is_credited(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(
            tmp_path,
            "tests/test_store.py",
            "import sqlite3\n\nimport store\n\n\ndef test_save(tmp_path):\n    conn = sqlite3.connect(tmp_path / 'c.db')\n    store.save(conn)\n",
        )
        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_importing_a_constant_does_not_excuse_a_self_connecting_module(self, tmp_path):
        _write(tmp_path, "store.py", "import sqlite3\n\nTABLE = 't'\n\n\ndef install(p):\n    db = sqlite3.connect(p)\n    db.commit()\n")
        _write(tmp_path, "tests/test_store.py", "from store import TABLE\n\n\ndef test_it():\n    assert TABLE == 't'\n")
        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]
        _write(tmp_path, "tests/test_store.py", "from store import install\n\n\ndef test_it(tmp_path):\n    install(tmp_path / 'v.db')\n")
        assert find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]}) == {}

    def test_an_edit_between_calls_is_seen(self, tmp_path):
        """A process-wide memo of a module's imports kept the first answer after the file changed."""
        import os

        pipeline = _write(tmp_path, "pipeline.py", "X = 1\n")
        _write(tmp_path, "replay.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_pipeline.py", "import pipeline\n\n\ndef test_it():\n    assert pipeline\n")
        assert "replay.py" not in build_import_map(tmp_path)
        pipeline.write_text("import replay\n", encoding="utf-8")
        st = pipeline.stat()
        os.utime(pipeline, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
        assert build_import_map(tmp_path)["replay.py"] == ["tests/test_pipeline.py"]

    def test_a_bom_module_is_read_and_an_unparsable_one_is_reported(self, tmp_path):
        (tmp_path / "store.py").write_bytes(b"\xef\xbb\xbfdef save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(conn):\n    store.save(conn)\n")
        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::commit"]
        _write(tmp_path, "broken.py", "def save(conn:\n")
        problems = find_unasserted_effects(tmp_path, {"broken.py": ["tests/test_store.py"]})
        assert list(problems) == ["broken.py::<unparsable>"]

    def test_the_ratchet_fails_on_a_stale_entry_and_an_empty_map(self, tmp_path):
        _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
        _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(conn):\n    store.save(conn)\n    conn.commit.assert_called_once()\n")
        assert_effects_are_asserted(tmp_path, {"store.py": ["tests/test_store.py"]})
        with pytest.raises(pytest.fail.Exception, match="no longer found"):
            assert_effects_are_asserted(tmp_path, {"store.py": ["tests/test_store.py"]}, accepted=["store.py::commit"])
        with pytest.raises(pytest.fail.Exception, match="0 module"):
            assert_effects_are_asserted(tmp_path, {})


class TestAReadIsNotAnEffect:
    _TEST = "import store\n\n\ndef test_it(cur):\n    store.run(cur)\n"

    @pytest.mark.parametrize(
        ("statement", "reported"),
        [
            ('"SELECT id FROM t WHERE x = %s"', False),
            ('"  -- lookup\\n/* hint */ select 1"', False),
            ('"WITH r AS (SELECT 1) SELECT * FROM r"', False),
            ('"SELECT * FROM t FOR UPDATE"', False),
            ('text("SELECT 1")', False),
            ("select(Model)", False),
            ('"WITH r AS (SELECT 1) INSERT INTO t SELECT * FROM r"', True),
            ('"WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d"', True),
            ('"SELECT * INTO backup FROM t"', True),
            ('"INSERT INTO t VALUES (1)"', True),
            ('"CREATE TABLE t (x int)"', True),
            ('f"SELECT * FROM {table}"', False),
            ('f"SELECT DISTINCT c FROM s WHERE k = ? {sql}"', False),
            ('f"{sql} FROM t"', True),
            ('f"DELETE FROM {table}"', True),
            ('f"WITH r AS (SELECT 1) UPDATE {table} SET x = 1"', True),
            ("sql", True),
        ],
    )
    def test_only_writes_and_unreadable_statements_are_reported(self, tmp_path, statement, reported):
        _write(tmp_path, "store.py", f"def run(cur, table='t', sql='x'):\n    cur.execute({statement})\n")
        _write(tmp_path, "tests/test_store.py", self._TEST)
        problems = find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})
        assert list(problems) == (["store.py::execute"] if reported else [])

    def test_a_select_beside_a_write_still_reports_the_write(self, tmp_path):
        _write(tmp_path, "store.py", "def run(cur):\n    cur.execute('SELECT 1')\n    cur.execute('UPDATE t SET x = 1')\n")
        _write(tmp_path, "tests/test_store.py", self._TEST)
        assert list(find_unasserted_effects(tmp_path, {"store.py": ["tests/test_store.py"]})) == ["store.py::execute"]


def test_an_unparsable_test_the_import_map_dropped_is_still_reported(tmp_path):
    """build_import_map cannot read a broken test's imports, so the test is in no map entry; it used to vanish."""
    _write(tmp_path, "store.py", "def save(conn):\n    conn.commit()\n")
    _write(tmp_path, "tests/test_store.py", "import store\n\n\ndef test_it(conn):\n    store.save(conn)\n    conn.commit.assert_called_once()\n")
    _write(tmp_path, "tests/test_broken.py", "import store\n\ndef test_x(:\n")
    import_map = build_import_map(tmp_path)
    assert import_map == {"store.py": ["tests/test_store.py"]}
    assert list(find_unasserted_effects(tmp_path, import_map)) == ["tests/test_broken.py::<unparsable>"]
    with pytest.raises(pytest.fail.Exception, match=r"test_broken\.py could not be parsed"):
        assert_effects_are_asserted(tmp_path, import_map)


def test_build_import_map_reads_a_source_module_only_when_a_test_reaches_it(tmp_path: Path, monkeypatch):
    """The own edges of a module (one level of transitivity) are needed only for the modules a test imports: the unreached ones are not read at all."""
    from py_ci_shared import effect_assertion_parity as eap

    pkg = tmp_path / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "a.py").write_text("from pkg import b\n", encoding="utf-8")
    (pkg / "b.py").write_text("X = 1\n", encoding="utf-8")
    (pkg / "c.py").write_text("from pkg import a\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("from pkg import a\n", encoding="utf-8")
    read: "list[str]" = []
    real = eap._import_records
    monkeypatch.setattr(eap, "_import_records", lambda path: read.append(path.name) or real(path))
    got = eap.build_import_map(tmp_path)
    assert got == {"src/pkg/__init__.py": ["tests/test_a.py"], "src/pkg/a.py": ["tests/test_a.py"], "src/pkg/b.py": ["tests/test_a.py"]}
    assert "c.py" not in read and "b.py" not in read


def test_inspection_helpers_and_local_module_names_are_only_computed_where_they_can_matter(tmp_path: Path, monkeypatch):
    """A module is searched for inspection helpers only when its text spells `assert_` or an inspection name, and its imports are resolved against the file system only when an effect call has a bare-name base."""
    from py_ci_shared import effect_assertion_parity as eap

    pkg = tmp_path / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "plain.py").write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
    (pkg / "writer.py").write_text("class W:\n    def save(self):\n        self.conn.commit()\n", encoding="utf-8")
    (pkg / "bare.py").write_text("def g(conn):\n    conn.commit()\n", encoding="utf-8")
    (pkg / "helper.py").write_text("def calls_of(mock):\n    return mock.commit.assert_called_once()\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_w.py").write_text("from pkg import writer, bare, plain\n", encoding="utf-8")
    inspected: list[str] = []
    resolved: list[str] = []
    real_inspected, real_names = eap._inspected_effects, eap._local_module_names
    monkeypatch.setattr(eap, "_inspected_effects", lambda func, effects: inspected.append(func.name) or real_inspected(func, effects))
    monkeypatch.setattr(eap, "_local_module_names", lambda tree, path, root: resolved.append(path.name) or real_names(tree, path, root))
    found = eap.find_unasserted_effects(tmp_path, eap.build_import_map(tmp_path))
    assert sorted(found) == ["src/pkg/bare.py::commit", "src/pkg/writer.py::commit"]
    assert inspected == ["calls_of"]  # only helper.py spells an inspection
    assert resolved == ["bare.py"]  # writer.py's call hangs off `self.conn`, not a bare name


def test_the_import_graph_reads_import_statements_without_the_per_type_node_index(tmp_path: Path, monkeypatch):
    """`_import_records` and `_local_module_names` need imports only: they no longer build the whole per-type index of every module (about half of `build_import_map`'s first call)."""
    from py_ci_shared import effect_assertion_parity as eap

    mod = tmp_path / "m.py"
    mod.write_text("import os\nfrom . import sibling\n\n\ndef f():\n    from pkg import thing as t\n    return os, sibling, t\n", encoding="utf-8")
    expected = eap._import_records(mod)

    def refuse(*args, **kwargs):
        raise AssertionError("per-type node index")

    monkeypatch.setattr(eap, "nodes_of", refuse)
    from py_ci_shared._core import parse_file

    assert sorted(eap._import_records(mod), key=repr) == sorted(expected, key=repr)
    assert eap._local_module_names(parse_file(mod), mod, None) >= {"sibling", "t"}


def test_the_import_map_computes_each_relative_path_once_not_once_per_edge(tmp_path, monkeypatch):
    """A test reaches hundreds of modules and each edge used to cost two ``relative_to`` calls (314,217 of them, 6 s self and 97 s under the profiler, over mlframe's 2,505 modules): a path is made relative once."""
    from pathlib import Path

    from py_ci_shared.effect_assertion_parity import build_import_map

    modules = 20
    for i in range(modules):
        (tmp_path / f"mod{i}.py").write_text("X = 1\n", encoding="utf-8")
    for j in range(modules):
        imports = "".join(f"import mod{i}\n" for i in range(modules))
        (tmp_path / f"test_t{j}.py").write_text(imports + "\n\ndef test_x():\n    assert mod0.X == 1\n", encoding="utf-8")
    calls = []
    real = Path.relative_to
    monkeypatch.setattr(Path, "relative_to", lambda self, *a, **k: calls.append(1) or real(self, *a, **k))
    found = build_import_map(tmp_path)
    assert sorted(found) == sorted(f"mod{i}.py" for i in range(modules)) and all(len(v) == modules for v in found.values())
    assert len(calls) < 2 * modules * modules // 2, f"{len(calls)} relative_to calls for {modules} tests x {modules} modules"


def test_the_bulk_parses_of_the_import_map_and_the_assert_pass_run_with_the_collector_paused(tmp_path, monkeypatch):
    """Both passes parse and keep every module (an acyclic tree), so the collector only re-walks the trees just built: it is off for them and back on after, as in ``scan_python``."""
    import gc

    from py_ci_shared import effect_assertion_parity as module

    (tmp_path / "mod.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "test_mod.py").write_text("import mod\n\n\ndef test_x():\n    assert mod.X == 1\n", encoding="utf-8")
    seen: dict[str, bool] = {}
    for name in ("_import_map", "_unasserted_effects"):
        real = getattr(module, name)
        monkeypatch.setattr(module, name, lambda *a, _real=real, _name=name, **k: seen.setdefault(_name, gc.isenabled()) is None or _real(*a, **k))
    assert gc.isenabled()
    module.build_import_map(tmp_path)
    module.find_unasserted_effects(tmp_path, {"mod.py": ["test_mod.py"]})
    assert seen == {"_import_map": False, "_unasserted_effects": False} and gc.isenabled()
