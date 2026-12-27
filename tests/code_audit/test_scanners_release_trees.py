"""No whole-corpus scanner keeps the trees of the files it has read: with a small parse cache, only a few trees exist at any moment of a run."""

from __future__ import annotations

import ast
import weakref
from pathlib import Path

import pytest

from py_ci_shared._core import source
from py_ci_shared.code_audit import registry

_FILES = 40
_WHOLE_CORPUS = sorted(name for name in registry._BUILTIN_SCANNERS if name not in registry.PER_FILE_SCANNERS and name not in registry.INDEXED_SCANNERS)

# One module with something for each of the scanners that used to keep trees: a dataclass, a custom exception, a class with a base, a helper owning a
# counter, a cached factory, a guard on a constant, a sentinel returned from ``except`` and a docstring naming a caller.
_MODULE = '''"""Module {n}."""
import dataclasses
import functools
from .m{other} import helper_{other}

_ENABLED_{n} = False
_REGISTRY_{n} = {{"Worker{n}": "x"}}
stats_{n} = {{}}


class Broken{n}(Exception):
    pass


@dataclasses.dataclass
class Spec{n}:
    size: int = 0


class Worker{n}(Spec{n}):
    async def call(self, value):
        self.last_value = value

    def summary(self, extra=None):
        return self.last_value, getattr(Spec{n}(), "missing", None)


@functools.lru_cache
def factory_{n}():
    return Worker{n}()


def _inc_stat_{n}(key):
    stats_{n}[key] = stats_{n}.get(key, 0) + 1


def helper_{n}(rows):
    """Called from `user_{n}()` for each row."""
    try:
        total = sum(row * {n} for row in rows if row)
    except TypeError:
        return 0
    return total


def user_{n}(rows):
    _inc_stat_{n}("seen")
    found = helper_{n}(rows)
    if found is None or _ENABLED_{n}:
        raise ValueError(rows)
    return found
'''


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    for n in range(_FILES):
        (package / f"m{n}.py").write_text(_MODULE.format(n=n, other=(n + 1) % _FILES), encoding="utf-8")
    return package


def _count_live_trees(monkeypatch) -> "list[int]":
    """The number of files with a module, function or class node still alive, noted at each parse from now on."""
    real, live, held = source._parse_text, [], []

    def counting(path, text):
        tree = real(path, text)
        held.append(weakref.WeakSet(node for node in ast.walk(tree) if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))))
        live.append(sum(len(nodes) > 0 for nodes in held))
        return tree

    monkeypatch.setattr(source, "_parse_text", counting)
    return live


@pytest.mark.parametrize("name", _WHOLE_CORPUS)
def test_a_whole_corpus_scanner_holds_a_few_trees_at_a_time(corpus, monkeypatch, name):
    monkeypatch.setattr("py_ci_shared._core.memory.parse_cache_budget_bytes", lambda: 1)
    source.clear_parse_cache()
    live = _count_live_trees(monkeypatch)
    _findings, error = registry._run_scanner(name, registry._BUILTIN_SCANNERS[name], corpus, frozenset())
    assert error is None
    if live:  # a scanner that needs no tree parses nothing
        assert max(live) <= source._ALWAYS_KEPT + 4, f"{name} held {max(live)} of {_FILES} trees"


def test_the_whole_corpus_scanners_parse_a_file_once_for_all_of_them(corpus, monkeypatch):
    """They run in step, so the files are parsed once per loop of the scanner with the most loops, not once per scanner."""
    pytest.importorskip("greenlet")
    monkeypatch.setattr("py_ci_shared._core.memory.parse_cache_budget_bytes", lambda: 1)
    names = ["duplicate_function_body", "near_duplicate_function_body", "unread_declared_field", "unraised_exception_class", "override_signature_drift"]
    source.clear_parse_cache()
    live = _count_live_trees(monkeypatch)
    _findings, failed = registry._run_in_process(names, corpus, frozenset(), ())
    assert not failed
    assert len(live) == _FILES + 1  # with __init__.py
