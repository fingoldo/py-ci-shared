"""The helpers of a suite, put together file by file, are what reading all the files together gives."""

from __future__ import annotations

import ast
import itertools
import random
from pathlib import Path

import pytest

from py_ci_shared import _effect_helpers
from py_ci_shared import effect_assertion_parity as parity
from py_ci_shared._core.source import words_of
from py_ci_shared._effect_helpers import helpers_of, plain, told_by

_EFFECTS = ("commit", "rollback", "execute")

_FILES = {
    "tests/conftest.py": """
import pytest, sqlite3
from unittest.mock import MagicMock

@pytest.fixture
def committed(conn):
    yield conn.commit
    check_committed(conn)

@pytest.fixture(name="real-db")
def _real():
    return sqlite3.connect(":memory:")
""",
    "tests/helpers.py": """
def check_committed(conn):
    conn.commit.assert_called_once()

def check_mock(mock):
    mock.assert_called()
""",
    "tests/more_helpers.py": """
from tests.helpers import check_committed, check_mock

def check_all(conn):
    check_committed(conn)
    check_mock(conn.rollback)
""",
    "tests/sub/conftest.py": """
import pytest
from tests.more_helpers import check_all

@pytest.fixture
def handed(committed):
    return committed

@pytest.fixture
def watched(conn):
    yield conn
    check_all(conn)

@pytest.fixture
@pytest.mark.usefixtures("real-db")
def seeded():
    return 1
""",
    "tests/sub/deep.py": """
import pytest

@pytest.fixture
def last(handed, seeded):
    yield handed
    handed.assert_called_once()
""",
    "src/testing.py": """
from tests.more_helpers import check_all

def verify(conn):
    check_all(conn)
    assert conn.execute.call_count == 2
""",
    "tests/nothing.py": "VALUE = 1\n",
}


def _write(root: Path, files: "dict[str, str]") -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


def _both(root: Path, rels: "list[str]") -> "tuple[object, object]":
    beside = {rel: rel.startswith("tests/") for rel in rels}
    together = parity._looked_through([(root / rel, rel, beside[rel]) for rel in rels], _EFFECTS, parity._Parser(root))
    told = []
    for rel in rels:
        source = (root / rel).read_text(encoding="utf-8")
        tree = ast.parse(source)
        told.append(told_by(root / rel, rel, tree, words_of(tree, source), _EFFECTS, beside_tests=beside[rel]))
    return plain(together), helpers_of(told, _EFFECTS, root)


def test_every_order_of_the_files_gives_what_reading_them_together_gives(tmp_path: Path) -> None:
    _write(tmp_path, _FILES)
    orders = list(itertools.permutations(_FILES))
    for order in random.Random(3).sample(orders, 40):
        together, by_file = _both(tmp_path, list(order))
        assert by_file == together
    assert dict(together.mocks)["last"] == ("commit",) and "seeded" in together.databases
    assert {name for name, *_ in together.functions} >= {"check_all", "verify", "watched", "last"}


def test_a_file_that_nobody_else_concerns_is_not_read_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, _FILES)
    again: "list[str]" = []
    real = _effect_helpers._looked_at_again
    monkeypatch.setattr(_effect_helpers, "_looked_at_again", lambda told, *rest: again.append(told.rel) or real(told, *rest))
    together, by_file = _both(tmp_path, list(_FILES))
    assert by_file == together
    assert not {"tests/helpers.py", "tests/nothing.py"} & set(again) and "tests/more_helpers.py" in again


@pytest.mark.parametrize("rel", list(_FILES))
def test_a_file_without_the_words_says_nothing_by_itself(rel: str) -> None:
    source = _FILES[rel]
    tree = ast.parse(source)
    facts = _effect_helpers._own_facts(tree, rel, _EFFECTS, True, _effect_helpers.Known())
    assert _effect_helpers.may_say_something(words_of(tree, source), _EFFECTS) or facts == _effect_helpers.Known()


def test_a_file_with_none_of_the_words_is_passed_over() -> None:
    assert not _effect_helpers.may_say_something(frozenset({"VALUE", "pytest", "conn"}), _EFFECTS)
