"""The memory a scan holds is bounded: a budget on the parse cache, a worker count that fits the host, and the parent's parsed corpus released before a pool starts.
And a small budget costs time only: a file that is in use keeps its tree, so no gate says anything else because of it.

Measured on mlframe (CPython 3.11): a parsed corpus costs about 55 times its source bytes in every process that scans it (37 times for the text and the trees, 45 percent more for what ``node_index`` derives), a test session that had
scanned ``src`` and ``tests`` held 5.5 GB, and four workers of about 1 GB each beside it ran a 16 GB host out of memory. Reading pickled trees back from disk instead of parsing them took 19.8 s against 14.8 s and the same resident size.
"""

from __future__ import annotations

import ast
import weakref
from pathlib import Path

import pytest

from py_ci_shared._core import clear_parse_cache, env_values, memory, parse_file, parse_text, scan, scan_python, source
from py_ci_shared._core.aliases import ImportAliases
from py_ci_shared._core.source import parse_cache_size
from py_ci_shared._core.node_index import nodes_of
from py_ci_shared.code_audit import registry


@pytest.fixture(autouse=True)
def _fresh_cache():
    """Every test starts and ends with an empty parse cache."""
    clear_parse_cache()
    yield
    clear_parse_cache()


def _corpus(root: Path, files: int, lines: int) -> list:
    """``files`` modules of ``lines`` one-line functions each."""
    out = []
    for i in range(files):
        path = root / f"m{i}.py"
        path.write_text("".join(f"def f{j}(x):\n    return x + {j}\n" for j in range(lines)), encoding="utf-8")
        out.append(path)
    return out


def test_the_budget_comes_from_the_variable_or_is_512_mib_and_never_above_half_the_memory(monkeypatch):
    """``PY_CI_SHARED_PARSE_CACHE_MB`` wins (zero or less means no limit); without it 512 MiB, or half of the physical memory if that is less; an unknown memory means no limit."""
    monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", "64")
    assert memory.parse_cache_budget_bytes() == 64 * 2**20
    monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", "0")
    assert memory.parse_cache_budget_bytes() is None
    monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", "")
    monkeypatch.setattr(memory, "total_memory_bytes", lambda: 64 * 2**30)
    assert memory.parse_cache_budget_bytes() == 512 * 2**20
    monkeypatch.setattr(memory, "total_memory_bytes", lambda: 2**29)
    assert memory.parse_cache_budget_bytes() == 2**28
    monkeypatch.setattr(memory, "total_memory_bytes", lambda: None)
    assert memory.parse_cache_budget_bytes() is None


def test_workers_that_fit_divides_the_free_memory_by_the_cost_of_one_parsed_corpus(monkeypatch):
    """``(available - margin) // (source bytes x 55 + the bare worker)``; zero when not even one fits; ``None`` when the host memory is unknown."""
    per_worker = 10 * 2**20 * memory.TREE_BYTES_PER_SOURCE_BYTE + memory.WORKER_BASE_BYTES
    monkeypatch.setattr(memory, "available_memory_bytes", lambda: 512 * 2**20 + 3 * per_worker + 1)
    assert memory.workers_that_fit(10 * 2**20) == 3
    monkeypatch.setattr(memory, "available_memory_bytes", lambda: 512 * 2**20 + per_worker - 1)
    assert memory.workers_that_fit(10 * 2**20) == 0
    monkeypatch.setattr(memory, "available_memory_bytes", lambda: None)
    assert memory.workers_that_fit(10 * 2**20) is None


@pytest.fixture
def no_room(monkeypatch):
    """A budget that not even one module fits."""
    monkeypatch.setattr(memory, "parse_cache_budget_bytes", lambda: 1)
    monkeypatch.setattr(scan, "parse_cache_budget_bytes", lambda: 1)


def _in_the_cache() -> "list[str]":
    """The names of the files in the cache, the one used last at the end."""
    return [Path(key).name for key in source._CACHE]


def test_over_the_budget_the_files_used_last_stay_and_the_others_go(tmp_path, no_room):
    """A gate asks for the tree of the file it works on several times: with nothing kept at all each answer was another tree."""
    paths = _corpus(tmp_path, 10, 20)
    trees = [parse_file(path) for path in paths[:8]]
    assert [parse_file(path) for path in paths[:8]] == trees and parse_cache_size() == source._ALWAYS_KEPT == 8
    parse_file(paths[0])  # used again: the next one to go is m1
    parse_file(paths[8])
    assert _in_the_cache() == ["m2.py", "m3.py", "m4.py", "m5.py", "m6.py", "m7.py", "m0.py", "m8.py"]
    parse_file(paths[9])
    assert _in_the_cache()[0] == "m3.py" and parse_cache_size() == 8
    assert set(source._COST) == set(source._CACHE) and source._COST_TOTAL == sum(source._COST.values())


def test_over_the_budget_half_of_it_is_freed_at_once(tmp_path, monkeypatch):
    """Not one file for each new one: the next files find room."""
    paths = _corpus(tmp_path, 21, 20)
    one = len(paths[0].read_bytes().decode("utf-8")) * memory.TREE_BYTES_PER_SOURCE_BYTE
    monkeypatch.setattr(memory, "parse_cache_budget_bytes", lambda: 20 * one)
    for path in paths[:20]:
        parse_file(path)
    assert parse_cache_size() == 20
    parse_file(paths[20])
    assert parse_cache_size() == 10 and _in_the_cache()[-1] == "m20.py"
    assert source._COST_TOTAL == 10 * one


def test_the_budget_in_megabytes_is_the_one_that_is_kept(tmp_path, monkeypatch):
    """Twelve modules of 56 KB cost about 3 MiB each: with a budget of 1 MiB the last eight stay, with 4096 MiB all of them."""
    paths = _corpus(tmp_path, 12, 1500)
    monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", "1")
    trees = [parse_file(path) for path in paths]
    assert parse_cache_size() == 8
    assert len(nodes_of(trees[0], ast.FunctionDef)) == 1500  # the caller's tree is whole although its entry is gone
    monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", "4096")
    for path in paths:
        parse_file(path)
    assert parse_cache_size() == 12


def test_a_file_never_has_two_trees_in_use(tmp_path, no_room):
    """What was learned from one tree (``id(node)``) means nothing in another: as long as somebody holds the tree of an unchanged file, everybody gets that
    one."""
    first, *others = _corpus(tmp_path, 12, 20)
    tree = parse_file(first)
    for path in others:
        parse_file(path)
    assert "m0.py" not in _in_the_cache()
    assert parse_file(first) is tree
    first.write_text("x = 1\n", encoding="utf-8")
    assert parse_file(first) is not tree  # a changed file has a new tree, whoever holds the old one


def test_a_tree_that_nobody_holds_is_freed_with_its_entry(tmp_path, no_room):
    first, *others = _corpus(tmp_path, 12, 20)
    freed = weakref.ref(parse_file(first))
    nodes_of(parse_file(first), ast.FunctionDef)  # the derived tables go with the tree
    for path in others:
        parse_file(path)
    assert freed() is None


def test_a_text_in_use_keeps_its_tree_too(no_room):
    texts = ["".join(f"value_{i} = {i + n}\n" for i in range(200)) for n in range(12)]
    tree = parse_text(texts[0])
    freed = weakref.ref(parse_text(texts[1]))
    for text in texts[2:]:
        parse_text(text)
    assert parse_text(texts[0]) is tree
    assert freed() is None and texts[1] not in source._TEXT_KEYS


def test_a_file_of_a_scan_keeps_its_tree_while_a_gate_works_on_it(tmp_path, no_room):
    """The gate holds no tree of its own and parses more files than the cache keeps, as one does that follows the imports of a module."""
    paths = _corpus(tmp_path, 12, 20)
    files = scan_python(tmp_path).files
    assert all(isinstance(parsed, scan.LazyParsedFile) for parsed in files)
    first, second = files[0], files[1]
    tree = weakref.ref(first.tree)
    for path in paths[1:]:
        parse_file(path)
    assert first.path.name not in _in_the_cache()
    assert tree() is not None and first.tree is tree()
    assert second.source == second.path.read_bytes().decode("utf-8") and second.tree is second.tree
    for path in paths[2:]:
        parse_file(path)
    assert tree() is None  # the scan holds one tree, not the corpus


def test_a_file_of_a_scan_is_the_same_key_before_and_after_its_tree_was_dropped(tmp_path, no_room):
    """The dataclass compares and hashes all fields, the tree among them: a table by file lost its entries when a tree was parsed again."""
    _corpus(tmp_path, 12, 20)
    files = scan_python(tmp_path).files
    by_file = {parsed: parsed.rel for parsed in files}
    assert [by_file[parsed] for parsed in files] == sorted(f"m{i}.py" for i in range(12))
    assert files[0] == files[0] and files[0] != files[1]


def test_scoped_names_are_resolved_in_a_corpus_that_does_not_fit(tmp_path, no_room):
    """The aliases hold their tree weakly: over the budget it was gone at once, and five gates ended in a ``ReferenceError``."""
    for i in range(12):
        (tmp_path / f"m{i}.py").write_text("import pickle\n\n\ndef load(raw):\n    return pickle.loads(raw)\n", encoding="utf-8")
    for parsed in scan_python(tmp_path):
        aliases = ImportAliases.from_tree(parsed.tree, scoped=True)
        for path in tmp_path.glob("*.py"):
            if path != parsed.path:
                parse_file(path)
        assert [aliases.qualified_name(call.func) for call in nodes_of(parsed.tree, ast.Call)] == ["pickle.loads"]


def test_a_changed_file_replaces_its_cost_instead_of_adding_to_it(tmp_path, monkeypatch):
    """The estimated size of a path is counted once: rewriting a file does not make the budget fill with stale entries."""
    monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", "4096")
    (path,) = _corpus(tmp_path, 1, 100)
    parse_file(path)
    first = source._COST_TOTAL
    path.write_text(path.read_text(encoding="utf-8") + "\ny = 1\n", encoding="utf-8")
    parse_file(path)
    assert parse_cache_size() == 1
    assert source._COST_TOTAL == pytest.approx(first, rel=0.1)
    clear_parse_cache()
    assert source._COST_TOTAL == 0 and source._COST == {}


def test_node_index_positions_are_unchanged_by_the_compact_array(tmp_path):
    """The walk positions are stored as a 4-byte array; the nodes of several types still come back in ``ast.walk`` order."""
    (path,) = _corpus(tmp_path, 1, 50)
    tree = parse_file(path)
    got = nodes_of(tree, ast.FunctionDef, ast.BinOp)
    expected = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.BinOp))]
    assert got == expected


def test_the_pool_size_follows_the_free_memory_and_the_parents_corpus_is_released_first(tmp_path, monkeypatch):
    """Workers are capped by what fits, below two the caller runs in this process, the environment variable caps further, and the parent's parse cache is empty before any worker starts."""
    paths = _corpus(tmp_path, 3, 20)
    for p in paths:
        parse_file(p)
    assert parse_cache_size() == 3
    monkeypatch.setattr(memory, "workers_that_fit", lambda corpus_bytes, margin_bytes=0: 3)
    monkeypatch.delenv("PY_CI_SHARED_AUDIT_MAX_WORKERS", raising=False)
    assert registry._workers_for_memory(8, tmp_path, frozenset()) == 3
    assert parse_cache_size() == 0, "the parent's parsed corpus is of no use to the workers and must be released first"
    monkeypatch.setattr(memory, "workers_that_fit", lambda corpus_bytes, margin_bytes=0: 1)
    assert registry._workers_for_memory(8, tmp_path, frozenset()) == 1
    monkeypatch.setattr(memory, "workers_that_fit", lambda corpus_bytes, margin_bytes=0: None)
    assert registry._workers_for_memory(8, tmp_path, frozenset()) == 8
    monkeypatch.setenv("PY_CI_SHARED_AUDIT_MAX_WORKERS", "4")
    assert registry._workers_for_memory(8, tmp_path, frozenset()) == 4
    monkeypatch.setenv("PY_CI_SHARED_AUDIT_MAX_WORKERS", "1")
    assert registry._workers_for_memory(8, tmp_path, frozenset()) == 1


def test_without_room_for_two_workers_the_scanners_run_in_this_process(tmp_path, monkeypatch):
    """No pool is created when fewer than two workers fit; the findings are those of the in-process run."""
    (tmp_path / "bad.py").write_text("def f(x=[]):\n    return x\n", encoding="utf-8")
    monkeypatch.setattr(registry, "_workers_for_memory", lambda *a, **k: 1)

    def no_pool(*args, **kwargs):
        raise AssertionError("a process pool was created although fewer than two workers fit")

    import concurrent.futures

    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", no_pool)
    selected = ["mutable_default", "broad_except_swallow"][:2]
    selected = [name for name in selected if name in registry._SCANNERS] or list(registry._SCANNERS)[:2]
    findings, failed = registry._run_scanners_parallel(selected, tmp_path, frozenset())
    assert failed == {}
    expected, _ = registry.run_all_checked(tmp_path, checks=selected, parallel=False)
    assert sorted((f.check, f.file, f.line) for f in findings) == sorted((f.check, f.file, f.line) for f in expected if f.check != "unparsable")


def test_the_hosts_physical_memory_is_asked_of_the_os_once_per_process(monkeypatch):
    """The parse cache read the budget after every file it parsed and ``psutil.virtual_memory()`` costs about 2 ms on Windows (6.5 s over mlframe's 3600 files, py-spy)."""
    import psutil

    calls = []
    real = psutil.virtual_memory

    def counting():
        calls.append(1)
        return real()

    monkeypatch.setattr(psutil, "virtual_memory", counting)
    memory._total_memory_bytes_once.cache_clear()
    try:
        first = memory.total_memory_bytes()
        assert [memory.total_memory_bytes() for _ in range(5)] == [first] * 5
        assert len(calls) == 1
    finally:
        memory._total_memory_bytes_once.cache_clear()


def test_check_parses_raises_what_parse_file_raises_and_keeps_no_tree(tmp_path):
    """The run's unparsable-file check only needs the verdict: the trees it cached were a corpus-sized allocation nobody read again."""
    good = tmp_path / "good.py"
    good.write_text("x = 1\n", encoding="utf-8")
    bad = tmp_path / "bad.py"
    bad.write_text("def broken(:\n", encoding="utf-8")
    source.check_parses(good)
    assert parse_cache_size() == 0
    with pytest.raises(source.SourceParseError):
        source.check_parses(bad)
    with pytest.raises(source.SourceReadError):
        source.check_parses(tmp_path / "missing.py")
    assert parse_cache_size() == 0


def test_a_malformed_budget_means_the_default_and_is_said_once(monkeypatch, caplog):
    """``PY_CI_SHARED_PARSE_CACHE_MB=2GB`` used to switch the limit off without a word."""
    monkeypatch.setattr(memory, "total_memory_bytes", lambda: 8 * 2**30)
    monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", "2GB")
    env_values._say_once.cache_clear()
    with caplog.at_level("WARNING"):
        assert [memory.parse_cache_budget_bytes() for _ in range(3)] == [512 * 2**20] * 3
    assert [r.getMessage() for r in caplog.records if "PY_CI_SHARED_PARSE_CACHE_MB" in r.getMessage()] == [
        "PY_CI_SHARED_PARSE_CACHE_MB='2GB' is not a whole number of megabytes; the default budget is used"
    ]


def test_a_tree_parsed_from_text_counts_towards_the_budget(tmp_path, monkeypatch):
    text = "".join(f"value_{i} = {i}\n" for i in range(200))
    assert source.parse_text(text) is source.parse_text(text)
    assert source._COST_TOTAL == len(text) * memory.TREE_BYTES_PER_SOURCE_BYTE  # counted once, however often it is asked for
    monkeypatch.setattr(memory, "parse_cache_budget_bytes", lambda: 1)
    for path in _corpus(tmp_path, 8, 20):
        parse_file(path)
    assert source._TEXT_KEYS == {}  # files and texts share one order: the text was used longest ago
    assert source._COST_TOTAL == sum(source._COST.values()) and parse_cache_size() == 8


def test_a_shared_pass_keeps_its_own_smaller_budget_when_the_variable_asks_for_more(monkeypatch: pytest.MonkeyPatch) -> None:
    """The variable of mlframe, 64, was meant for its other tests and made the pass hold 134 trees that nobody asked for again."""
    monkeypatch.setattr(memory, "pass_is_running", lambda: True)
    for asked, budget in (("64", memory.PASS_PARSE_CACHE_BYTES), ("1", 2**20), ("", memory.PASS_PARSE_CACHE_BYTES), ("0", None)):
        monkeypatch.setenv("PY_CI_SHARED_PARSE_CACHE_MB", asked)
        assert memory.parse_cache_budget_bytes() == budget
