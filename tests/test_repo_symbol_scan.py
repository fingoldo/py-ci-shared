"""``meta_test_utils._repo_symbols`` returns what it always returned, and the per-file on-disk memo behind it notices a changed file.

``_reference_repo_symbols`` is the implementation as it was before the memo (``parse_source`` plus three ``nodes_of`` passes); the fixture
tree holds every shape that decides the answer: nested classes, decorated and async functions, store targets of every kind, identifier and
non-identifier strings, a latin-1 file with a coding cookie, and (in the error tests) a syntax error and undecodable bytes.
"""

from __future__ import annotations

import ast
import json
import os
import sys
import time
from pathlib import Path

import pytest

from py_ci_shared import _repo_symbol_scan as scan
from py_ci_shared import meta_test_utils as mtu
from py_ci_shared._core.node_index import nodes_of
from py_ci_shared._core.source import parse_source

_LONG_AGO = time.time() - 3600  # an mtime old enough for the memo to trust (it distrusts a file younger than 3 s)

GOOD = {
    "pkg/__init__.py": "",
    "pkg/models.py": (
        "from __future__ import annotations\n"
        "import functools\n"
        "ROW = {'row_key': 1, 'not an identifier': 2, '1abc': 3}\n"
        "class Outer:\n"
        "    class Inner:\n"
        "        deep_attr = 'deep_value'\n"
        "        def deep_method(self):\n"
        "            return lambda lam_arg: lam_arg\n"
        "    @staticmethod\n"
        "    @functools.lru_cache(maxsize=None)\n"
        "    def decorated(x):\n"
        "        return x\n"
        "    async def async_method(self):\n"
        "        async with ctx() as async_target:\n"
        "            async for async_item in stream():\n"
        "                pass\n"
        "async def top_async():\n"
        "    total = 0\n"
        "    total += 1\n"
        "    for loop_a, (loop_b, loop_c) in pairs:\n"
        "        pass\n"
        "    with open('f') as handle_name:\n"
        "        pass\n"
        "    if (walrus := 3) > 2:\n"
        "        pass\n"
        "    comp = [c_item for c_item in range(3)]\n"
        "    del comp\n"
        "    try:\n"
        "        pass\n"
        "    except ValueError as caught:\n"
        "        pass\n"
        "    return 'result_label'\n"
        "def _private(): pass\n"
    ),
    "pkg/text.py": "NAME = 'plain_string'\nDOC = '''multi\nline'''\nimplicit = 'ab' 'cd'\n",
    "pkg/latin.py": "# -*- coding: latin-1 -*-\nCAFE = 'caf\xe9'\ndef caf\xe9_func(): pass\n",
    "pkg/bom.py": "﻿def bom_function(): pass\n",
    "tests/test_x.py": "def test_something():\n    assert 'test_label'\n",
    "notes.md": "def not_python(): pass\n",
}


def _write(root: Path, files: "dict[str, str]") -> None:
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel.endswith("latin.py"):
            target.write_bytes(text.encode("latin-1"))
        elif rel.endswith("bom.py"):
            target.write_bytes(text.encode("utf-8"))  # the BOM is the first character
        else:
            target.write_text(text, encoding="utf-8")
        _age(target)


def _age(path: Path, delta: float = 0.0) -> None:
    os.utime(path, (_LONG_AGO + delta, _LONG_AGO + delta))


def _reference_repo_symbols_without(root: Path, skipped: str) -> "frozenset[str]":
    """The names of every file of *root* except the one called *skipped*, taken by the plain per-file parse."""
    names: "set[str]" = set()
    for py in (p for p in mtu._repo_files(root) if p.name.endswith(".py") and p.name != skipped):
        names.update(scan.tree_names(parse_source(py)[1]))
    return frozenset(names)


def _reference_repo_symbols(root: Path) -> "frozenset[str]":
    """The body of ``_repo_symbols`` before the memo, verbatim apart from taking the file list from the walk."""
    names: "set[str]" = set()
    unreadable: "list[str]" = []
    for py in (p for p in mtu._repo_files(root) if p.name.endswith(".py")):
        try:
            tree = parse_source(py)[1]
        except (SyntaxError, ValueError, OSError) as exc:
            unreadable.append(f"{py}: {exc}")
            continue
        names.update(
            n.name
            for n in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        )
        names.update(n.id for n in nodes_of(tree, ast.Name) if isinstance(n.ctx, ast.Store))
        names.update(n.value for n in nodes_of(tree, ast.Constant) if isinstance(n.value, str) and n.value.isidentifier())
    return frozenset(names)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_CI_SHARED_SYMBOL_CACHE_DIR", str(tmp_path / "cache"))
    mtu.clear_repo_scan_caches()
    yield
    mtu.clear_repo_scan_caches()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    _write(root, GOOD)
    if sys.version_info >= (3, 10):
        _write(root, {"pkg/match_stmt.py": "def matcher(total):\n    match total:\n        case [matched_a, *matched_rest]:\n            pass\n"})
    return root


def _count_parses(monkeypatch) -> "list[str]":
    calls: "list[str]" = []
    real = scan.parse_source
    monkeypatch.setattr(scan, "parse_source", lambda p: calls.append(os.fspath(p)) or real(p))
    return calls


def test_the_result_equals_the_pre_memo_implementation_cold_and_warm(repo):
    expected = _reference_repo_symbols(repo)
    assert {
        "deep_method",
        "decorated",
        "async_method",
        "top_async",
        "walrus",
        "handle_name",
        "async_target",
        "loop_c",
        "c_item",
        "row_key",
        "result_label",
    } <= expected
    assert "caught" not in expected and "matched_a" not in expected  # not Name/Store nodes: ``except as`` and match captures are plain strings
    assert "not an identifier" not in expected and "comp" in expected  # ``del comp`` is Del, the assignment above it is Store
    assert mtu._repo_symbols(repo) == expected  # cold: nothing on disk yet
    mtu.clear_repo_scan_caches()
    assert (Path(os.environ["PY_CI_SHARED_SYMBOL_CACHE_DIR"]) / "repo-symbols.json").is_file()
    assert mtu._repo_symbols(repo) == expected  # warm: read from the memo
    assert isinstance(mtu._repo_symbols(repo), frozenset)


def test_a_warm_scan_parses_nothing(repo, monkeypatch):
    mtu._repo_symbols(repo)
    mtu.clear_repo_scan_caches()
    calls = _count_parses(monkeypatch)
    mtu._repo_symbols(repo)
    assert calls == []


@pytest.mark.parametrize(
    "bad, content",
    [("syntax.py", b"def broken(:\n"), ("nul_byte.py", b"x = 1\x00\n"), ("bytes.py", b"x = '\xff\xfe'\n")],
)
def test_an_unreadable_file_is_skipped_and_reported_not_fatal(repo, bad, content, caplog):
    (repo / "pkg" / bad).write_bytes(content)
    healthy = _reference_repo_symbols_without(repo, bad)
    mtu.clear_repo_scan_caches()
    with caplog.at_level("WARNING"):
        names = mtu._repo_symbols(repo)
    assert names == healthy
    assert any(bad in rec.getMessage() for rec in caplog.records)


def test_an_edited_file_is_noticed_even_with_an_old_mtime(repo):
    mtu._repo_symbols(repo)
    target = repo / "pkg" / "text.py"
    target.write_text("NAME = 'plain_string'\ndef brand_new_function(): pass\n", encoding="utf-8")  # size changes
    _age(target, 10)
    mtu.clear_repo_scan_caches()
    assert "brand_new_function" in mtu._repo_symbols(repo)
    assert mtu._repo_symbols(repo) == _reference_repo_symbols(repo)


def test_a_rewrite_of_the_same_size_with_a_new_mtime_is_noticed(repo):
    target = repo / "pkg" / "text.py"
    target.write_text("def aaaa(): pass\n", encoding="utf-8")
    _age(target)
    assert "aaaa" in mtu._repo_symbols(repo)
    target.write_text("def bbbb(): pass\n", encoding="utf-8")  # same length
    _age(target, 5)
    mtu.clear_repo_scan_caches()
    names = mtu._repo_symbols(repo)
    assert "bbbb" in names and "aaaa" not in names


def test_a_file_changing_between_calls_inside_one_process_is_noticed_without_aging(repo):
    """A file written moments ago is never stored, so an immediate rewrite cannot be served from the memo."""
    target = repo / "pkg" / "fresh.py"
    target.write_text("def first_version(): pass\n", encoding="utf-8")
    assert "first_version" in mtu._repo_symbols(repo)
    target.write_text("def other_version(): pass\n", encoding="utf-8")
    mtu.clear_repo_scan_caches()
    names = mtu._repo_symbols(repo)
    assert "other_version" in names and "first_version" not in names


def test_a_recently_written_file_is_not_stored(repo):
    (repo / "pkg" / "fresh.py").write_text("def fresh_function(): pass\n", encoding="utf-8")
    mtu._repo_symbols(repo)
    stored = json.loads((Path(os.environ["PY_CI_SHARED_SYMBOL_CACHE_DIR"]) / "repo-symbols.json").read_text(encoding="utf-8"))
    assert not any(path.endswith("fresh.py") for path in stored["files"])
    assert any(path.endswith("models.py") for path in stored["files"])


def test_a_deleted_file_leaves_the_result(repo):
    mtu._repo_symbols(repo)
    (repo / "pkg" / "models.py").unlink()
    mtu.clear_repo_scan_caches()
    assert "top_async" not in mtu._repo_symbols(repo)


def test_another_scan_version_is_ignored(repo, monkeypatch):
    mtu._repo_symbols(repo)
    monkeypatch.setattr(scan, "SCAN_VERSION", scan.SCAN_VERSION + 1)
    mtu.clear_repo_scan_caches()
    calls = _count_parses(monkeypatch)
    mtu._repo_symbols(repo)
    assert len(calls) == sum(1 for p in repo.rglob("*.py"))


@pytest.mark.parametrize("damage", ["not json", "[]", '{"version": 1, "files": 5}', ""])
def test_a_damaged_memo_costs_a_parse_not_a_wrong_answer(repo, damage):
    cache = Path(os.environ["PY_CI_SHARED_SYMBOL_CACHE_DIR"])
    cache.mkdir(parents=True)
    (cache / "repo-symbols.json").write_text(damage, encoding="utf-8")
    assert mtu._repo_symbols(repo) == _reference_repo_symbols(repo)


def test_a_poisoned_entry_with_the_wrong_shape_is_not_trusted(repo):
    mtu._repo_symbols(repo)
    store = Path(os.environ["PY_CI_SHARED_SYMBOL_CACHE_DIR"]) / "repo-symbols.json"
    document = json.loads(store.read_text(encoding="utf-8"))
    for path in document["files"]:
        document["files"][path][2] = "not a list"
    store.write_text(json.dumps(document), encoding="utf-8")
    mtu.clear_repo_scan_caches()
    assert mtu._repo_symbols(repo) == _reference_repo_symbols(repo)


def test_an_unwritable_memo_directory_falls_back_to_parsing(repo, monkeypatch, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the directory should be", encoding="utf-8")
    monkeypatch.setenv("PY_CI_SHARED_SYMBOL_CACHE_DIR", str(blocker / "sub"))
    assert mtu._repo_symbols(repo) == _reference_repo_symbols(repo)


def test_two_writers_keep_each_others_entries(repo, tmp_path):
    """The save merges with what is on disk: a worker finishing second does not erase the first one's files."""
    directory = Path(os.environ["PY_CI_SHARED_SYMBOL_CACHE_DIR"])
    scan._save(directory, {"a.py": [1, 2, ["x"]]})
    scan._save(directory, {"b.py": [3, 4, ["y"]]})
    assert set(scan._load(directory)) == {"a.py", "b.py"}
    assert not [p for p in directory.iterdir() if p.name.endswith(".tmp")]


def test_tree_names_matches_the_node_index_formulation_on_every_stdlib_shape():
    source = GOOD["pkg/models.py"]
    tree = ast.parse(source)
    expected = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    expected |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    expected |= {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.isidentifier()}
    assert scan.tree_names(tree) == expected


def test_a_damaged_entry_costs_a_parse_not_a_crash(repo):
    expected = mtu._repo_symbols(repo)
    store = Path(os.environ["PY_CI_SHARED_SYMBOL_CACHE_DIR"]) / "repo-symbols.json"
    document = json.loads(store.read_text(encoding="utf-8"))
    damaged = [path for path in document["files"] if path.endswith(("models.py", "text.py"))]
    document["files"][damaged[0]][2] = [1, None, "planted"]
    document["files"][damaged[1]][2] = [["nested"]]
    store.write_text(json.dumps(document), encoding="utf-8")
    mtu.clear_repo_scan_caches()
    assert mtu._repo_symbols(repo) == expected
