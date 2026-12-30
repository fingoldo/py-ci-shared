"""What a gate asks of the disk, for :mod:`test_gates_stay_fast`: its canary with ordinary files beside it, judged twice in a shared pass, and every question of the second run counted."""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from test_gate_teeth import CANARIES, CANARY_DIR, _materialize, _outcome

from py_ci_shared._core import clear_parse_cache
from py_ci_shared._core.lockstep import SharedPass
from py_ci_shared._core.paths import os_functions, replace_function

_MODULE = '''"""Module {n} of the pack."""

import json
import os

from . import filler_{other}


def load_{n}(path, limit=10):
    """The first entries of *path*."""
    with open(path, encoding="utf-8") as handle:
        found = json.load(handle)
    return [one for one in found if one][:limit]


class Store{n}:
    """Holds what was loaded."""

    def __init__(self, path):
        self.path = path

    def read(self):
        """Read it."""
        return load_{n}(self.path) + filler_{other}.load_{other}(os.fspath(self.path))
'''
_TEST = '''"""Tests of module {n}."""

import json


def test_the_first_entries_{n}(tmp_path):
    path = tmp_path / "entries.json"
    path.write_text(json.dumps([1, 0, 2]), encoding="utf-8")
    found = [one for one in json.loads(path.read_text(encoding="utf-8")) if one]
    assert found == [1, 2], "the empty entry is left out"
'''
#: Files that many gates look at twice, at the end of the walk: a module with an effect, a test that patches it and one that calls a helper, and the helper.
#: Beside plain files alone, a gate that parsed the helpers of 600 tests again in every run looked as cheap as the others.
_TELLING = {
    "store_{n}.py": '''"""Writes rows of kind {n}."""

import logging


def save_{n}(session, rows, *, retries=3):
    """Write *rows*."""
    session.execute("INSERT INTO kind_{n} (id) VALUES (%s)", rows)
    session.commit()
    logging.getLogger(__name__).info("wrote %d rows", len(rows))
    return retries


def refresh_{n}(session):
    """Write nothing new."""
    return save_{n}(session, [])
''',
    "tests/helpers_{n}.py": '''"""What the tests of store {n} look at."""


def assert_saved_{n}(session):
    session.commit.assert_called_once_with()
    assert session.execute.call_args_list
''',
    "tests/test_store_{n}.py": '''"""Tests of store {n}."""

from unittest import mock

from {package}store_{n} import refresh_{n}, save_{n}
from {package}tests.helpers_{n} import assert_saved_{n}


def test_rows_are_written_{n}():
    session = mock.MagicMock()
    assert save_{n}(session, [1]) == 3
    assert_saved_{n}(session)


def test_a_refresh_writes_{n}(monkeypatch):
    monkeypatch.setattr("{package}store_{n}.save_{n}", lambda session, rows, *, retries=3: 7)
    assert refresh_{n}(None) == 7
''',
}
#: What an ordinary file of another kind holds. Workflows and settings are left out: a repository has a handful of them, whatever its size.
_OTHERS = {
    ".md": "# Notes {n}\n\nHow the store of module {n} is filled.\n",
    ".txt": "note {n}\n",
    ".sh": '#!/usr/bin/env bash\nset -euo pipefail\necho "step {n}"\n',
    ".sql": "SELECT id, name FROM items WHERE id = {n};\n",
    ".dart": "/// The label of screen {n}.\nString label{n}() => 'screen {n}';\n",
}

_QUESTIONS = ("stat", "lstat", "access", "readlink")
_PATH_QUESTIONS = ("exists", "isfile", "isdir", "islink", "realpath")


def with_ordinary_files(gate: str, folder: Path, count: int) -> Path:
    """The clean canary of *gate* with *count* ordinary files of each kind in each folder that holds such files, *count* copies of what the gate reports, and
    *count* times the files of :data:`_TELLING`; all of it written a minute ago. One without Python files gets a folder of them."""
    corpus = _materialize(gate, "clean", folder)
    for suffix, text in _OTHERS.items():
        for place in sorted({path.parent for path in corpus.rglob(f"*{suffix}")}):
            for n in range(count):
                (place / f"filler_{n}{suffix}").write_bytes(text.format(n=n).encode())
    if not any(corpus.rglob("*.py")):
        (corpus / "filler").mkdir()
        (corpus / "filler" / "__init__.py").touch()
    places = sorted({path.parent for path in corpus.rglob("*.py")})
    _add_what_it_reports(gate, corpus, count)
    _add_telling_files(corpus, places, count)
    for place in places:
        is_tests = any(path.name.startswith("test_") for path in place.glob("*.py")) or place.name == "tests"
        for n in range(count):
            text = (_TEST if is_tests else _MODULE).format(n=n, other=(n + 1) % count)
            (place / (f"test_filler_{n}.py" if is_tests else f"filler_{n}.py")).write_bytes(text.encode())
    old = time.time_ns() - 60_000_000_000
    for path in corpus.rglob("*"):
        if path.is_file():
            os.utime(path, ns=(old, old))
    return corpus


def _add_what_it_reports(gate: str, corpus: Path, count: int) -> None:
    """The Python files of the violation canary, *count* times under other names: what a gate does with a file that it has something to say about."""
    source = CANARY_DIR / gate / "violation"
    for path in sorted(source.rglob("*.py.canary")):
        place, name = corpus / path.parent.relative_to(source), path.name[: -len(".canary")]
        if name in ("__init__.py", "conftest.py", "setup.py") or name.startswith("compiled_"):  # the canary itself reads the last ones for the gate
            continue
        place.mkdir(parents=True, exist_ok=True)
        for n in range(count):
            (place / (name[: -len("_test.py")] + f"_{n}_test.py" if name.endswith("_test.py") else f"{name[:-3]}_{n}.py")).write_bytes(path.read_bytes())


def add_and_change_a_file(corpus: Path) -> None:
    """One new file, and one line more in an old one."""
    old = (sorted(corpus.rglob("filler_0.py")) or sorted(corpus.rglob("test_filler_0.py")))[0]
    (old.parent / "newcomer.py").write_bytes(b"NEW = 1\n")
    old.write_bytes(old.read_bytes() + b"\n\nLAST = 0\n")


def _add_telling_files(corpus: Path, places: "list[Path]", count: int) -> None:
    place = next((folder for folder in places if folder.name != "tests" and not any(folder.glob("test_*.py"))), None)
    if place is None:
        place = corpus / "telling"
        place.mkdir()
    (place / "tests").mkdir(exist_ok=True)
    package = "".join(f"{part}." for part in place.relative_to(corpus).parts if part != "src")
    for n in range(count):
        for name, text in _TELLING.items():
            (place / name.format(n=n)).write_bytes(text.format(n=n, package=package).encode())


class Counted:
    """While :meth:`within` a folder: how often a file below it is opened, how often the disk is asked about a path, how many programs start."""

    def __init__(self) -> None:
        self.asked: "Counter[str]" = Counter()
        self.who: "Counter[str]" = Counter()
        self._below = ""
        self._inside = threading.local()  # files are read ahead by another thread, while this one asks
        sys.addaudithook(self._event)

    def _event(self, event: str, args: "tuple[Any, ...]") -> None:
        if not self._below or getattr(self._inside, "question", False):
            return
        if event == "subprocess.Popen":
            self._count("programs")
        elif event == "open" and isinstance(args[0], (str, os.PathLike)) and self._is_below(args[0]):
            self._count("reads")

    def _is_below(self, path: Any) -> bool:
        return os.path.normcase(os.fspath(path)).startswith(self._below) if isinstance(path, (str, os.PathLike)) else False

    def _count(self, what: str) -> None:
        self.asked[what] += 1
        frame, names = sys._getframe(2), []
        while frame is not None and len(names) < 3:
            name = frame.f_code.co_filename.replace(chr(92), "/")
            if "/py_ci_shared/" in name:
                names.append(f"{name.rpartition('/py_ci_shared/')[2]}:{frame.f_lineno}")
            frame = frame.f_back  # type: ignore[assignment]
        self.who[f"{what}: {' < '.join(names)}"] += 1

    def _noting(self, real: "Callable[..., Any]") -> "Callable[..., Any]":
        def asked(*args: Any, **kwargs: Any) -> Any:
            if not self._below or getattr(self._inside, "question", False):
                return real(*args, **kwargs)
            if args and self._is_below(args[0]):
                self._count("questions")
            self._inside.question = True  # what the function asks in its turn is one question
            try:
                return real(*args, **kwargs)
            finally:
                self._inside.question = False

        return asked

    @contextlib.contextmanager
    def within(self, folder: Path) -> "Iterator[None]":
        self.asked, self.who = Counter(), Counter()
        replaced = [(owner, name, getattr(owner, name)) for owner, name in os_functions(_QUESTIONS)] + [(os.path, name, getattr(os.path, name)) for name in _PATH_QUESTIONS]
        for owner, name, real in replaced:
            replace_function(owner, name, self._noting(real))
        self._below = os.path.normcase(os.fspath(folder))
        try:
            yield
        finally:
            self._below = ""
            for owner, name, real in replaced:
                replace_function(owner, name, real)


def alone(gate: str, corpus: Path) -> Any:
    """The outcome of the canary of *gate* over *corpus* as somebody gets it who calls the gate by itself."""
    clear_parse_cache()
    return _outcome(lambda: CANARIES[gate].run(corpus))


def in_a_pass(gate: str, corpus: Path) -> Any:
    """The outcome of the canary of *gate* over *corpus* as one check of a shared pass."""
    clear_parse_cache()
    checks = SharedPass()
    checks.add(int)
    return _outcome(checks.add(lambda: CANARIES[gate].run(corpus)))
