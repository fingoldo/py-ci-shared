"""What the helper modules of a suite look at for its tests, put together from what each file tells by itself.

A helper of one file may call a helper of another, and a fixture may hand out the mock that one of another ``conftest.py`` made. So the files cannot be judged one
by one, and reading them all again when one has changed takes longer than the rest of the gate. Here each file tells once what it looks at alone and which words
it holds (:func:`told_by`). Only a file that spells the name of something that ANOTHER file gives is looked at again, with those things in view; that answer is
remembered with them.
"""

from __future__ import annotations

import ast
import logging
import re
import zlib
from array import array
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

from ._core import SourceError, parse_file
from ._core.visit_cache import remembered_over
from ._effect_inspections import BEFORE_ANY_CALL, OPENERS, Helper, Helpers

logger = logging.getLogger(__name__)

_ByName = tuple[tuple[str, tuple[str, ...]], ...]


class Known(NamedTuple):
    """The facts of :class:`Helpers` as plain sorted tuples, which can be compared, remembered and be a part of a setting."""

    functions: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...], bool], ...] = ()  # name, file, parameters, effects, whether it lies beside tests
    inspecting: _ByName = ()
    mocks: _ByName = ()
    databases: tuple[str, ...] = ()


_NOTHING = Known()


class Told(NamedTuple):
    """What one helper module says by itself."""

    path: Path
    rel: str
    beside_tests: bool
    words: bytes  # a number of four bytes for each word in it
    alone: Known


def _by_name(sets: "dict[str, set[str]]") -> _ByName:
    return tuple((name, tuple(sorted(effects))) for name, effects in sorted(sets.items()) if effects)


def plain(helpers: Helpers) -> Known:
    functions = sorted(
        (name, file, helper.parameters, tuple(sorted(helper.effects)), helper.beside_tests)
        for name, by_file in helpers.functions.items()
        for file, helper in by_file.items()
    )
    return Known(tuple(functions), _by_name(helpers.inspecting), _by_name(helpers.mocks), tuple(sorted(helpers.databases)))


def add_to(helpers: Helpers, known: Known) -> Helpers:
    """*helpers* with what is *known* taken in; a function that the same file gave before is replaced."""
    for name, file, parameters, effects, beside_tests in known.functions:
        helpers.functions.setdefault(name, {})[file] = Helper(parameters, set(effects), beside_tests)
    for name, found in known.inspecting:
        helpers.inspecting.setdefault(name, set()).update(found)
    for name, found in known.mocks:
        helpers.mocks.setdefault(name, set()).update(found)
    helpers.databases.update(known.databases)
    return helpers


def _mark(word: str) -> int:
    return zlib.crc32(word.encode("utf-8", "surrogatepass"))


def _mark_of_name(name: str) -> int:
    """The number of the first word in *name*: the name of a fixture may be any text, ``"db-conn"``."""
    first = re.search(r"\w+", name)
    return _mark(first.group() if first is not None else "")


def told_by(path: Path, rel: str, tree: ast.Module, words: Iterable[str], effects: Sequence[str], *, beside_tests: bool) -> Told:
    """What the parsed file *path* says when nothing is known of any other."""
    words = frozenset(words)
    alone = _own_facts(tree, rel, effects, beside_tests, _NOTHING) if may_say_something(words, effects) else _NOTHING
    return Told(path, rel, beside_tests, array("I", sorted(map(_mark, words))).tobytes(), alone)


def may_say_something(words: "frozenset[str]", effects: Sequence[str]) -> bool:
    """False for a file that by itself inspects nothing, hands out no mock of an effect and opens no database: each of these takes one of a few words."""
    return not words.isdisjoint((*effects, *BEFORE_ANY_CALL, *OPENERS)) or any(word.startswith("assert_") for word in words)


def _own_facts(tree: ast.Module, rel: str, effects: Sequence[str], beside_tests: bool, others: Known) -> Known:
    """What the file *rel* adds to what is known of the *others*."""
    helpers = add_to(Helpers(), others)
    helpers.look(tree, rel, effects, beside_tests=beside_tests)
    found, given = plain(helpers), dict(others.mocks)
    mocks = {name: set(handed).difference(given.get(name, ())) for name, handed in found.mocks}
    return Known(
        tuple(function for function in found.functions if function[1] == rel),
        found.inspecting,
        _by_name(mocks),
        tuple(name for name in found.databases if name not in others.databases),
    )


class _Given:
    """Which file gave which name."""

    def __init__(self) -> None:
        self._names: "defaultdict[int, set[str]]" = defaultdict(set)  # by the number of the word
        self._facts: "defaultdict[str, dict[str, Known]]" = defaultdict(dict)  # name -> file -> what it says about that name

    def take(self, rel: str, known: Known) -> None:
        about: "defaultdict[str, list[Known]]" = defaultdict(list)
        for function in known.functions:
            about[function[0]].append(Known(functions=(function,)))
        for mock in known.mocks:
            about[mock[0]].append(Known(mocks=(mock,)))
        for name in known.databases:
            about[name].append(Known(databases=(name,)))
        for name, facts in about.items():
            self._names[_mark_of_name(name)].add(name)
            self._facts[name][rel] = _joined(facts)

    def by_others(self, told: Told) -> Known:
        """What the files other than *told* say about the names that it spells."""
        words = array("I")
        words.frombytes(told.words)
        names = [name for mark in self._names.keys() & set(words) for name in self._names[mark]]
        found = _joined(known for name in names for rel, known in self._facts[name].items() if rel != told.rel)
        return found if told.beside_tests else found._replace(databases=())  # which only a file beside the tests is asked for


def _joined(facts: "Iterable[Known]") -> Known:
    helpers = Helpers()
    for known in facts:
        add_to(helpers, known)
    return plain(helpers)


def helpers_of(files: "Sequence[Told]", effects: Sequence[str], root: Path) -> Known:
    """What all *files* look at, each also through the helpers and fixtures of the others."""
    helpers, given, effects = Helpers(), _Given(), tuple(effects)
    looked: "dict[tuple[str, Known], Known]" = {}
    known = -1
    while known != helpers.facts():  # a conftest.py may call a helper of a file that comes after it
        known = helpers.facts()
        for told in files:
            others = given.by_others(told)
            if others != _NOTHING and (told.rel, others) not in looked:
                looked[told.rel, others] = _looked_at_again(told, effects, others, root)
            found = told.alone if others == _NOTHING else looked[told.rel, others]
            add_to(helpers, found)
            given.take(told.rel, found)
    return plain(helpers)


def _looked_at_again(told: Told, effects: "tuple[str, ...]", others: Known, root: Path) -> Known:
    path, rel, beside_tests = told.path, told.rel, told.beside_tests

    def look() -> Known:
        try:
            tree = parse_file(path)
        except SourceError as exc:  # it did parse when the walk was there
            logger.debug("could not parse a helper module again: %s", type(exc).__name__)
            return Known()
        return _own_facts(tree, rel, effects, beside_tests, others)

    return remembered_over([path], look, root)
