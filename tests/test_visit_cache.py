"""What the visits of a shared walk gave is used again while the file and the check are the same, and only then."""

from __future__ import annotations

import ast
import logging
import os
import sqlite3
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from py_ci_shared import loc_budget, repo_hygiene
from py_ci_shared._core import scan, visit_cache
from py_ci_shared._core.cache_files import user_cache_dir
from py_ci_shared._core.lockstep import SharedPass
from py_ci_shared._core.packed import FactLog, FileFacts, LateDict
from py_ci_shared._core.paths import os_functions
from py_ci_shared._core.perfile import FileCheck, run_check, run_checks
from py_ci_shared._core.source import read_bytes_cached
from py_ci_shared._core.visit_state import Collected, NotSeparable
from py_ci_shared.text_patterns import _holders, known_words
from py_ci_shared._gate_report import text_facts


@pytest.fixture(autouse=True)
def _own_cache(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("PY_CI_SHARED_NO_CACHE", raising=False)


@pytest.fixture
def parsed(monkeypatch) -> "list[str]":
    """The files that are parsed, in order."""
    names: "list[str]" = []
    real = scan.parse_source
    monkeypatch.setattr(scan, "parse_source", lambda path: (names.append(Path(path).name), real(path))[1])
    return names


def _write(path: Path, text: str) -> None:
    """A file that was written a minute ago: the digest of one that may be written again at once is not kept."""
    path.write_text(text, encoding="utf-8")
    old = time.time_ns() - 60_000_000_000 + len(text)
    os.utime(path, ns=(old, old))


def _corpus(tmp_path: Path, files: int = 4) -> Path:
    tmp_path.mkdir(exist_ok=True)
    for index in range(files):
        _write(tmp_path / f"m{index}.py", f"value_{index} = {index}\nshared = 1\n")
    return tmp_path


def _names(parsed) -> "list[str]":
    return [node.id for node in ast.walk(parsed.tree) if isinstance(node, ast.Name)]


def _all_kinds(root: Path) -> FileCheck:
    """A check that collects in every way that can be told apart by file."""
    listed: "list[str]" = []
    names: "set[str]" = set()
    lines: "dict[str, int]" = {}
    by_name: "dict[str, list[str]]" = {}
    grouped: "defaultdict[str, set[str]]" = defaultdict(set)
    sums: "defaultdict[str, int]" = defaultdict(int)
    counts: "Counter[str]" = Counter()
    late: "LateDict[str, Any]" = LateDict()
    log: "FactLog[Any]" = FactLog()
    noted: "FileFacts[Any]" = FileFacts(sorted(root.glob("*.py")))
    total = 0

    def visit(parsed) -> None:
        nonlocal total
        found = _names(parsed)
        listed.extend(f"{parsed.rel}:{name}" for name in found)
        names.update(found)
        lines[parsed.rel] = len(parsed.source.splitlines())
        for name in found:
            by_name.setdefault(name, []).append(parsed.rel)
            grouped[name].add(parsed.rel)
            sums[name] += 1
            counts[name] += 2
            total += 1
        late[parsed.rel] = tuple(found)
        log.append((parsed.rel, found))
        noted.note(parsed.path, [name for name in found if name.endswith("1")])

    def finish(result) -> Any:
        result.assert_ok()
        facts = sorted((path.name, value) for path, value in noted.items())
        plain = [listed, sorted(names), lines, by_name, {k: sorted(v) for k, v in grouped.items()}, dict(sums), dict(counts), dict(late), list(log), facts, total]
        return result.parsed_count, plain

    return FileCheck(root, visit, finish, use_git=False)


def _listing(root: Path) -> FileCheck:
    found: "list[str]" = []
    return FileCheck(root, lambda parsed: found.append(parsed.rel), lambda _: found, use_git=False)


def _run(root: Path, **factories: Any) -> "dict[str, Any]":
    checks = {name: lambda make=make: make(root) for name, make in factories.items()}
    checks.setdefault("beside", lambda: _listing(root))
    return {name: outcome.result() for name, outcome in run_checks(checks).items()}


def _uncached(root: Path, **factories: Any) -> "dict[str, Any]":
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PY_CI_SHARED_NO_CACHE", "1")
        return _run(root, **factories)


def test_a_second_run_parses_nothing_and_says_the_same(tmp_path, parsed):
    root = _corpus(tmp_path)
    expected = _uncached(root, all=_all_kinds)
    parsed.clear()
    first = _run(root, all=_all_kinds)
    assert parsed == ["m0.py", "m1.py", "m2.py", "m3.py"]
    parsed.clear()
    second = _run(root, all=_all_kinds)
    assert parsed == []
    assert first == second == expected
    assert expected["all"][0] == 4


def test_a_refresh_and_a_longer_timeout_find_what_the_last_run_found(tmp_path, parsed, monkeypatch):
    """A refresh of a baseline, or a run with a longer git timeout, saw every file again: five minutes instead of one."""
    root = _corpus(tmp_path)
    first = _run(root, all=_all_kinds)
    parsed.clear()
    monkeypatch.setenv("PY_CI_SHARED_REFRESH", "complexity")
    monkeypatch.setenv("PY_CI_SHARED_GIT_TIMEOUT_S", "600")
    assert _run(root, all=_all_kinds) == first and parsed == []
    monkeypatch.setenv("PY_CI_SHARED_MAX_SCANNED_BYTES", "5000000")  # this one says what a gate reads
    assert _run(root, all=_all_kinds) == first and parsed == ["m0.py", "m1.py", "m2.py", "m3.py"]


def test_changed_added_and_deleted_files_are_seen(tmp_path, parsed):
    root = _corpus(tmp_path)
    _run(root, all=_all_kinds)
    _write(root / "m1.py", "other = 1\nmore = 2\n")
    _write(root / "m9.py", "added = 1\n")
    (root / "m2.py").unlink()
    parsed.clear()
    again = _run(root, all=_all_kinds)
    assert parsed == ["m1.py", "m9.py"]
    assert again == _uncached(root, all=_all_kinds)
    assert "m2.py" not in str(again)


def test_a_check_with_other_settings_or_other_code_starts_anew(tmp_path, parsed):
    root = _corpus(tmp_path)

    def longer_than(limit: int, policed: "frozenset[str]" = frozenset()) -> Any:
        def make(where: Path) -> FileCheck:
            found: "list[str]" = []

            def visit(parsed) -> None:
                found.extend(name for name in _names(parsed) if len(name) > limit or name in policed)

            return FileCheck(where, visit, lambda _: found, use_git=False)

        return make

    assert _run(root, long=longer_than(6))["long"] == ["value_0", "value_1", "value_2", "value_3"]
    parsed.clear()
    assert _run(root, long=longer_than(7))["long"] == []
    assert len(parsed) == 4
    assert _run(root, long=longer_than(7, frozenset({"shared"})))["long"] == ["shared"] * 4
    parsed.clear()
    assert _run(root, long=longer_than(6))["long"] == ["value_0", "value_1", "value_2", "value_3"]
    assert parsed == []


_LIMIT = 6


def test_a_module_level_value_that_a_visit_reads_belongs_to_the_check(tmp_path, monkeypatch):
    root = _corpus(tmp_path)

    def make(where: Path) -> FileCheck:
        found: "list[str]" = []
        return FileCheck(where, lambda parsed: found.extend(n for n in _names(parsed) if len(n) > _LIMIT), lambda _: found, use_git=False)

    assert len(_run(root, long=make)["long"]) == 4
    monkeypatch.setitem(globals(), "_LIMIT", 60)
    assert _run(root, long=make)["long"] == []


def test_a_check_that_looks_at_what_it_collected_is_right_every_time(tmp_path, parsed):
    root = _corpus(tmp_path)

    def first_of_each(where: Path) -> FileCheck:
        seen: "set[str]" = set()
        found: "list[str]" = []

        def visit(parsed) -> None:
            for name in _names(parsed):
                if name not in seen:
                    found.append(f"{parsed.rel}:{name}")
                seen.add(name)

        return FileCheck(where, visit, lambda _: found, use_git=False)

    expected = _uncached(root, first=first_of_each)
    assert expected["first"].count("m0.py:shared") == 1
    assert _run(root, first=first_of_each) == expected
    _write(root / "m0.py", "nothing = 0\n")
    parsed.clear()
    assert _run(root, first=first_of_each) == _uncached(root, first=first_of_each)
    assert parsed[:4] == ["m0.py", "m1.py", "m2.py", "m3.py"]


@dataclass
class _State:
    names: "list[str]" = field(default_factory=list)
    kept: int = 0


@pytest.mark.parametrize("looks", [False, True])
def test_a_check_that_keeps_state_in_an_object_of_its_own_is_right_every_time(tmp_path, looks):
    root = _corpus(tmp_path)

    def make(where: Path) -> FileCheck:
        state, found = _State(), []  # type: ignore[var-annotated]

        def visit(parsed) -> None:
            state.names.extend(_names(parsed))
            found.append(parsed.rel)
            if looks and len(found) > 2:  # after it has changed the object: the visit cannot simply be made again
                state.kept += 1

        return FileCheck(where, visit, lambda _: (state.names, state.kept, found), use_git=False)

    expected = _uncached(root, state=make)
    assert [_run(root, state=make) for _ in range(2)] == [expected, expected]


def test_a_visit_that_asks_for_another_file_is_not_remembered(tmp_path):
    root = _corpus(tmp_path)
    beside = tmp_path / "limits.txt"

    def make(read: Any) -> Any:
        def check(where: Path) -> FileCheck:
            found: "list[Any]" = []
            return FileCheck(where, lambda parsed: found.append((parsed.rel, read())), lambda _: found, use_git=False)

        return check

    asks = {
        "read": make(lambda: beside.read_text(encoding="utf-8") if beside.exists() else None),
        "exists": make(beside.exists),
        "is_file": make(lambda: os.path.isfile(beside)),
        "listed": make(lambda: len(os.listdir(root))),
        "variable": make(lambda: os.getenv("SOME_SETTING")),
        "size": make(lambda: os.path.getsize(beside) if beside.exists() else 0),
    }
    before = _run(root, **asks)
    beside.write_text("9", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("SOME_SETTING", "on")
        after = _run(root, **asks)
        assert after == _uncached(root, **asks)
    assert all(after[name] != before[name] for name in asks)


def test_the_questions_of_the_os_module_are_put_back(tmp_path):
    def now() -> "list[Any]":
        return [getattr(owner, name) for owner, name in os_functions(("stat", "lstat"))] + [os.path.exists, os.path.realpath, os.getenv]

    before = now()
    _run(_corpus(tmp_path), all=_all_kinds)
    assert now() == before
    assert (tmp_path / "corpus").parent.stat() == os.stat(tmp_path)


def test_a_failing_check_fails_every_time_and_leaves_the_others_right(tmp_path):
    root = _corpus(tmp_path)

    def bad(where: Path) -> FileCheck:
        def visit(parsed) -> None:
            if parsed.rel == "m2.py":
                raise ValueError(parsed.rel)

        return FileCheck(where, visit, lambda _: None, use_git=False)

    for _ in range(2):
        outcomes = run_checks({"bad": lambda: bad(root), "all": lambda: _all_kinds(root)})
        with pytest.raises(ValueError, match=r"m2\.py"):
            outcomes["bad"].result()
        assert outcomes["all"].result()[0] == 4


def test_a_file_that_does_not_parse_is_reported_every_time(tmp_path):
    root = _corpus(tmp_path)
    _write(root / "m1.py", "def broken(:\n")

    def make(where: Path) -> FileCheck:
        return FileCheck(where, lambda parsed: None, lambda result: ([p.rel for p in result.unparsed], result.parsed_count), use_git=False)

    assert [_run(root, unparsed=make)["unparsed"] for _ in range(2)] == [(["m1.py"], 3)] * 2


def test_a_damaged_cache_costs_time_and_nothing_else(tmp_path, parsed):
    root = _corpus(tmp_path)
    expected = _run(root, all=_all_kinds)
    path = user_cache_dir("py_ci_shared") / "visits.sqlite"
    db = sqlite3.connect(path)
    db.execute("UPDATE checks SET facts = x'00ff' WHERE facts IS NOT NULL")
    db.commit()
    db.close()
    assert _run(root, all=_all_kinds) == expected
    for leftover in path.parent.glob("visits.sqlite*"):
        leftover.write_bytes(b"no database at all" * 100)
    parsed.clear()
    assert _run(root, all=_all_kinds) == expected
    assert len(parsed) == 4


def test_a_check_with_two_corpora_is_remembered_for_both(tmp_path, parsed):
    root = _corpus(tmp_path)
    more = tmp_path / "more"
    more.mkdir()
    _write(more / "x.py", "far = 1\n")

    def make(where: Path) -> FileCheck:
        here: "list[str]" = []
        there: "list[str]" = []
        beside = FileCheck(more, lambda parsed: there.append(parsed.rel), lambda _: None, use_git=False)
        return FileCheck([where / "m0.py"], lambda parsed: here.append(parsed.rel), lambda _: (here, there), rel_root=where, use_git=False, also=[beside])

    first = _run(root, two=make)
    parsed.clear()
    assert _run(root, two=make) == first
    assert first["two"] == (["m0.py"], ["x.py"])
    assert parsed == []


def test_the_order_of_a_list_is_that_of_the_files_when_one_of_them_changed(tmp_path):
    root = _corpus(tmp_path)
    _run(root)
    _write(root / "m1.py", "other = 1\n")
    assert _run(root)["beside"] == ["m0.py", "m1.py", "m2.py", "m3.py"]


def test_a_check_that_collects_in_an_object_or_a_list_of_logs_is_remembered(tmp_path, parsed):
    root = _corpus(tmp_path)

    class Plain:
        def __init__(self) -> None:
            self.by_name: "dict[str, list[str]]" = {}
            self.limit = 3

        def add(self, rel: str, names: "list[str]") -> None:
            for name in names:
                if len(name) > self.limit:
                    self.by_name.setdefault(name, []).append(rel)

    def make(where: Path) -> FileCheck:
        state, plain, logs = _State(), Plain(), [FactLog(), FactLog()]  # type: ignore[var-annotated]
        more: "list[str]" = []

        def visit(parsed) -> None:
            nonlocal more
            state.names.extend(_names(parsed))
            plain.add(parsed.rel, _names(parsed))
            logs[1].append(parsed.rel)
            more += [parsed.rel]

        return FileCheck(where, visit, lambda _: (state.names, plain.by_name, [list(log) for log in logs], more), use_git=False)

    first = _run(root, state=make)
    assert first == _uncached(root, state=make)
    assert first["state"][3] == ["m0.py", "m1.py", "m2.py", "m3.py"]
    parsed.clear()
    assert _run(root, state=make) == first
    assert parsed == []


def test_what_many_files_gave_is_read_back_block_by_block(monkeypatch):
    monkeypatch.setattr(visit_cache._Given, "_BLOCK_BYTES", 50)
    given = visit_cache._Given()
    items = [bytes([65 + index % 7]) * (index % 13 + 1) for index in range(200)]
    numbers = [given.add(item) for item in items]
    assert [given[number] for number in numbers] == items
    again = visit_cache._Given(*given.blocks())
    assert [again[number] for number in numbers] == items
    assert again[numbers[3]] == items[3]


def test_a_file_that_comes_from_memory_was_asked_for_too(tmp_path):
    root = _corpus(tmp_path)
    beside = tmp_path / "limits.txt"
    _write(beside, "7")

    def check(where: Path) -> FileCheck:
        read_bytes_cached(beside)
        found: "list[Any]" = []
        return FileCheck(where, lambda parsed: found.append(read_bytes_cached(beside)), lambda _: found, use_git=False)

    assert _run(root, reads=check)["reads"] == [b"7"] * 4
    _write(beside, "18")
    assert _run(root, reads=check)["reads"] == [b"18"] * 4


def test_whether_other_files_are_there_is_remembered_with_the_check(tmp_path, parsed):
    root = _corpus(tmp_path)

    def check(where: Path) -> FileCheck:
        found: "list[Any]" = []
        return FileCheck(where, lambda parsed: found.append((parsed.rel, (root / f"{parsed.path.stem}.txt").is_file())), lambda _: found, use_git=False)

    first = _run(root, beside_it=check)
    parsed.clear()
    assert _run(root, beside_it=check) == first
    assert parsed == []
    (root / "m2.txt").write_text("", encoding="utf-8")
    assert _run(root, beside_it=check)["beside_it"] == [("m0.py", False), ("m1.py", False), ("m2.py", True), ("m3.py", False)]


def test_the_gates_that_follow_imports_and_stand_ins_are_remembered(tmp_path, parsed):
    """Each of them kept a question or an empty setting in its visit, which made it parse the whole repository in every run."""
    from py_ci_shared.ci_install_covers_entry_imports import assert_ci_install_covers_entry_imports as covers
    from py_ci_shared.optional_imports_guarded import find_unguarded_optional_imports as unguarded
    from py_ci_shared.stub_signature_parity import find_stub_signature_parity as drift

    for folder in ("src/pkg", "tests", ".github/workflows", ".git"):
        (tmp_path / folder).mkdir(parents=True)
    _write(tmp_path / "pyproject.toml", '[project]\nname = "pkg"\nversion = "1"\ndependencies = ["numpy"]\n[project.optional-dependencies]\nplot = ["bokeh"]\n')
    _write(tmp_path / "src/pkg/__init__.py", "")
    _write(tmp_path / "src/pkg/flags.py", "try:\n    import bokeh\n    HAS = True\nexcept ImportError:\n    HAS = False\n")
    _write(tmp_path / "src/pkg/guarded.py", "from pkg.flags import HAS\nif HAS:\n    import bokeh\n")
    _write(tmp_path / "src/pkg/open.py", "import sys\nif sys.version_info >= (3, 9):\n    import bokeh\n\ndef load(path, mode):\n    return path\n")
    _write(tmp_path / "tests/test_open.py", "def test_a(monkeypatch):\n    monkeypatch.setattr('pkg.open.load', lambda path: path)\n")
    _write(tmp_path / ".github/workflows/ci.yml", "on: push\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n      - run: pip install -e .\n      - run: python -c 'import pkg.open'\n")
    gates = {
        "covers": lambda root: covers.per_file(root),
        "unguarded": lambda root: unguarded.per_file(root),
        "drift": lambda root: drift.per_file(root / "tests"),
    }

    def said() -> "dict[str, str]":
        return {name: repr(outcome.error or outcome.value) for name, outcome in run_checks({name: lambda make=make: make(tmp_path) for name, make in gates.items()}).items()}

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PY_CI_SHARED_NO_CACHE", "1")
        plain = said()
    assert "bokeh" in plain["covers"] and "open.py" in plain["unguarded"] and "guarded.py" not in plain["unguarded"] and "test_open.py" in plain["drift"]
    first = said()
    parsed.clear()
    assert first == said() == plain
    assert parsed == []


@pytest.mark.parametrize("which", ["fallback", "credentials"])
def test_an_audit_rule_that_needs_another_file_is_remembered(tmp_path, monkeypatch, which):
    """One read the module that an import names within its visit, the other kept an empty set in it: both saw every file again in every run."""
    from py_ci_shared.code_audit import duplicate_credential_regex, unreachable_import_fallback

    root = tmp_path / "repo"
    root.mkdir()
    _write(root / "helper.py", "def first(): ...\ndef second(): ...\n")
    _write(root / "user.py", "from helper import first\ntry:\n    from helper import second\nexcept ImportError:\n    second = None\n")
    _write(root / "keys.py", "import re\nKEY = re.compile('api_key=(.*)')\n")
    module = unreachable_import_fallback if which == "fallback" else duplicate_credential_regex
    found: "list[list[str]]" = []
    visited: "list[str]" = []
    real = module._safe_parse
    monkeypatch.setattr(module, "_safe_parse", lambda path: (visited.append(Path(path).name), real(path))[1])

    def gate() -> None:
        rule = module.scan_unreachable_import_fallback if which == "fallback" else module.scan_duplicate_credential_regex
        found.append([one.file for one in rule(root)])

    assert _in_pass(gate) == "" and {"helper.py", "user.py", "keys.py"} <= set(visited)
    visited.clear()
    assert _in_pass(gate) == "" and set(visited) <= {"helper.py"}  # read after the walk, for the name that is imported from it
    assert found == [["user.py" if which == "fallback" else "keys.py"]] * 2
    if which == "fallback":
        _write(root / "helper.py", "def first(): ...\n")
        assert _in_pass(gate) == "" and found[-1] == []


def test_the_word_gate_remembers_a_file_and_still_sees_new_words(tmp_path, parsed):
    from py_ci_shared.text_patterns import find_words_without_borders as borders

    root = tmp_path / "repo"
    root.mkdir()
    _write(root / "a.py", "import re\nP = re.compile('pain|ache|kid')\n")
    words = tmp_path / "words.md"
    _write(words, "painless")

    def lines() -> "list[int]":
        # a second check makes the cache work: one check over a few files alone is not remembered (see visit_cache._remembered)
        outcome = run_checks({"borders": lambda: borders.per_file(root, word_files=(str(words),)), "beside": lambda: _listing(root)})["borders"]
        assert outcome.error is None
        return [one.line for one in outcome.value]

    assert lines() == [] and parsed == ["a.py"]
    parsed.clear()
    _write(words, "painless trachea")
    known_words.cache_clear()
    _holders.cache_clear()
    assert lines() == [2] and parsed == []


def test_the_store_drops_what_was_used_longest_ago_once_it_is_too_big(tmp_path, monkeypatch):
    monkeypatch.setattr(visit_cache, "_MOST_BYTES", 250)
    store = visit_cache._Store(tmp_path / "visits.sqlite")
    try:
        for second, name in enumerate("abc"):
            monkeypatch.setattr(visit_cache.time, "time", lambda second=second: 1_800_000_000 + second)
            store.write([(name, None, b"x" * 100)], [])
        assert [name for name in "abc" if store.read(name) is not None] == ["b", "c"]
        monkeypatch.setattr(visit_cache.time, "time", lambda: 1_800_000_009)
        store.write([("d", None, b"x" * 100), ("refused", "why", None)], ["b"])
        assert [name for name in ("b", "c", "d", "refused") if store.read(name) is not None] == ["b", "d", "refused"]
    finally:
        store.close()


_IDENTITIES = """
import sys
from pathlib import Path
from py_ci_shared._core import visit_identity, visit_state
from py_ci_shared.hardcoded_token_ceilings import assert_no_hardcoded_token_ceilings

class Code:
    def digest_of(self, name):
        return ""

def identity(visit):
    print(visit_identity.Identity(visit_state.Collected(visit), Code()).of(visit))

def visit_with_a_set():
    shared = Path("shared")
    members = frozenset((str(i), *[(j,) for j in range(i % 3)], shared) for i in range(20))
    other = (shared, Path("other"))
    return lambda parsed: (members, other)

identity(visit_with_a_set())
identity(assert_no_hardcoded_token_ceilings.per_file(Path(sys.argv[1])).visit)
"""


def test_a_check_is_the_same_check_in_a_process_that_hashes_texts_differently(tmp_path):
    """A set gave its members in another order in each process: one gate was new on every run and had all 4,179 files of a package parsed again."""
    _write(tmp_path / "m.py", "x = 1\n")
    said = [
        subprocess.run([sys.executable, "-c", _IDENTITIES, str(tmp_path)], env={**os.environ, "PYTHONHASHSEED": seed}, capture_output=True, text=True, check=True).stdout
        for seed in ("1", "2", "3")
    ]
    assert len(said[0].split()) == 2 and said[0] == said[1] == said[2]


def test_the_same_package_folder_spelled_in_another_way_changes_nothing(tmp_path, parsed, monkeypatch):
    """``.../x/../pkg`` for ``.../pkg`` made a run with everything remembered as slow as the first one."""
    root = _corpus(tmp_path)
    monkeypatch.setenv("PY_CI_SHARED_DIR", str(tmp_path / "pkg"))
    first = _run(root, all=_all_kinds)
    parsed.clear()
    monkeypatch.setenv("PY_CI_SHARED_DIR", str(tmp_path / "other" / ".." / "pkg"))
    assert _run(root, all=_all_kinds) == first and parsed == []


def _in_pass(gate: Any) -> str:
    """What *gate* fails with in a shared pass; empty when it passes."""
    checks = SharedPass()
    checks.add(int)
    result = checks.add(gate)
    try:
        result()
    except pytest.fail.Exception as exc:
        return str(exc)
    return ""


@pytest.mark.parametrize("which", ["hygiene", "size"])
def test_a_gate_that_reads_text_reads_only_what_changed(tmp_path, monkeypatch, which):
    """Both read every text file of the repository again in each run: twenty seconds for twelve thousand of them."""
    root = _corpus(tmp_path / "repo", files=3)
    subprocess.run(["git", "init", "-q", str(root)], check=True, env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
    (root.parent / "loc.json").write_text("{}", encoding="utf-8")

    def gate() -> None:
        if which == "hygiene":
            repo_hygiene.assert_repo_hygiene(root, min_files=3)
        else:
            loc_budget.assert_no_new_oversized_file(sorted(root.glob("*.py")), root, root.parent / "loc.json", limit=5, min_files=3)

    opened: "list[str]" = []
    module, name = (repo_hygiene, "read_bytes_cached") if which == "hygiene" else (loc_budget, "read_source")
    real = getattr(module, name)
    monkeypatch.setattr(module, name, lambda path: (opened.append(Path(path).name), real(path))[1])
    assert _in_pass(gate) == "" and sorted(opened) == ["m0.py", "m1.py", "m2.py"]
    opened.clear()
    assert _in_pass(gate) == "" and opened == []  # the number of files read is remembered too, or min_files would fail
    _write(root / "m1.py", "\0" if which == "hygiene" else "x = 1\n" * 9)
    assert "m1.py" in _in_pass(gate) and opened == ["m1.py"]
    opened.clear()
    assert "m1.py" in _in_pass(gate) and opened == []


def test_a_gate_alone_is_remembered_when_it_reads_many_files(tmp_path, monkeypatch, caplog):
    """Two meta-tests that called their gate themselves read twelve thousand files in every run, twelve seconds."""
    root = _corpus(tmp_path / "repo", files=4)
    files = sorted(root.glob("*.py"))
    caplog.clear()

    def size_of(path: Path) -> int:
        logging.getLogger("visited").warning(path.name)
        return len(path.read_bytes())

    monkeypatch.setattr(visit_cache, "MANY_FILES", 5)
    sizes = visit_cache.facts_of_files(files, size_of, root)
    assert visit_cache.facts_of_files(files, size_of, root) == sizes and len(caplog.messages) == 8  # a few files are not worth it
    monkeypatch.setattr(visit_cache, "MANY_FILES", 4)
    caplog.clear()
    assert visit_cache.facts_of_files(files, size_of, root) == sizes and len(caplog.messages) == 4
    assert visit_cache.facts_of_files(files, size_of, root) == sizes and len(caplog.messages) == 4


def test_the_facts_of_text_files_are_remembered_with_those_that_cannot_be_read(tmp_path, caplog):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root / "a.yml", "one\ntwo\n")
    _write(root / "b.yml", "three\n")
    (root / "c.yml").write_bytes(b"caf\xe9\n")
    (root / "d.png").write_bytes(b"\0\1")
    caplog.clear()

    def lines(rel: str, text: str) -> int:
        logging.getLogger("visited").warning(rel)
        return len(text.splitlines())

    def gate() -> None:
        facts, unreadable = text_facts(root, lines, patterns=("*.yml", "*.png"), skip=(), use_git=False)
        assert facts == [("a.yml", 2), ("b.yml", 1)]
        assert [(problem.path, problem.rel, problem.line) for problem in unreadable] == [(root / "c.yml", "c.yml", 1)]

    assert _in_pass(gate) == "" and caplog.messages == ["a.yml", "b.yml"]
    assert _in_pass(gate) == "" and caplog.messages == ["a.yml", "b.yml"]


def test_a_refusal_names_the_empty_setting_that_a_visit_reads(tmp_path):
    """An empty ``allow`` looks like one more container that the visits fill; which one it was took an hour to find."""
    allow: "dict[str, str]" = {}
    found: "list[str]" = []

    def visit(name: str) -> None:
        found.extend(one for one in (name,) if one not in allow)

    with pytest.raises(NotSeparable, match=r"in allow: a setting that is empty has to be a tuple or a frozenset"):
        Collected(visit).record(lambda: visit("a"))


def test_what_a_visit_asks_of_its_own_memo_is_no_other_input(tmp_path, caplog):
    root = _corpus(tmp_path / "repo")
    memo = tmp_path / "memo.txt"
    memo.write_text("7", encoding="utf-8")
    def run(ask: Any) -> None:
        def gate() -> None:
            found: "list[str]" = []

            def visit(parsed: Any) -> None:
                logging.getLogger("visited").warning(parsed.rel)
                found.append(ask())

            run_check(FileCheck(root, visit, lambda scan: None, use_git=False))
            assert found == ["7"] * 4

        assert _in_pass(gate) == ""

    def plainly() -> str:
        return memo.read_text(encoding="utf-8")

    def aside() -> str:
        with visit_cache.own_memo():
            return memo.read_text(encoding="utf-8")

    for ask, reads in ((plainly, 8), (aside, 4)):
        caplog.clear()
        run(ask)
        run(ask)
        assert len(set(caplog.messages)) == 4 and (len(caplog.messages) >= reads if ask is plainly else len(caplog.messages) == reads)


@pytest.mark.parametrize("changed", [[], [0], [2], [4], [1, 3]])
def test_a_check_is_told_about_its_files_in_the_order_of_the_walk_whichever_it_has_to_see(tmp_path, changed: "list[int]") -> None:
    """What is remembered is told in one go; a file that has to be seen comes after all that lie before it."""
    root = _corpus(tmp_path / "corpus", files=5)

    def run() -> "tuple[list[Any], dict[Any, Any], int, list[str]]":
        log: "FactLog[Any]" = FactLog()
        late: "LateDict[Any, Any]" = LateDict()
        seen: "list[str]" = []

        def make() -> FileCheck:
            def visit(parsed) -> None:
                log.append((parsed.path, _names(parsed)))
                late[parsed.rel] = len(parsed.source)

            return FileCheck(root, visit, lambda scan: seen.append(str(scan.parsed_count)), min_files=0)

        def other() -> FileCheck:
            return FileCheck(root, lambda parsed: None, lambda scan: [f.rel for f in scan.files], min_files=0, keep_files=True)

        outcomes = run_checks({"one": make, "other": other})
        assert outcomes["one"].error is None
        return list(log), dict(late), int(seen[0]), outcomes["other"].result()

    run()
    for number in changed:
        _write(root / f"m{number}.py", f"another_{number} = 1\nand_more = 2\n")
    warm = run()
    assert [path.name for path, _ in warm[0]] == [f"m{number}.py" for number in range(5)]
    assert [names[0] for _, names in warm[0]] == [("another_" if number in changed else "value_") + str(number) for number in range(5)]
    assert (list(warm[1]), warm[2], warm[3]) == ([f"m{number}.py" for number in range(5)], 5, [f"m{number}.py" for number in range(5)])


@pytest.mark.parametrize("order", [("all_files", "some_files"), ("some_files", "all_files")])
@pytest.mark.parametrize("together", [True, False])
def test_the_same_check_over_fewer_files_leaves_the_others_remembered(tmp_path, parsed, order, together):
    """Both have the same name in the store. The one that wrote last used to drop what the other knew, so after an edit a run walked the difference again."""
    root = _corpus(tmp_path / "src", files=6)
    files = sorted(root.glob("*.py"))

    def over(some: "list[Path]") -> FileCheck:
        found: "list[str]" = []
        return FileCheck(some, lambda one: found.append(one.path.name), lambda _: list(found))

    of = {"all_files": files, "some_files": files[:3]}

    def run() -> "list[str]":
        parsed.clear()
        if together:
            for name, outcome in run_checks({name: lambda name=name: over(of[name]) for name in order}).items():
                assert outcome.result() == [path.name for path in of[name]]
        else:
            asked = {name: run_checks({name: lambda name=name: over(of[name]), "beside": lambda: _listing(root)})[name].result() for name in order}
            assert asked == {name: [path.name for path in of[name]] for name in order}
        return sorted(set(parsed))

    assert run() == [path.name for path in files]
    assert run() == []
    _write(files[0], "edited = 1\n")
    assert run() == ["m0.py"]
    assert run() == []
    _write(files[0], "edited = 1\nagain = 2\n")
    assert run() == ["m0.py"]
    assert run() == []


_CHECK_WITH_A_MEMO = '''
import functools
from pathlib import Path
from py_ci_shared._core.perfile import FileCheck

WORDS = Path(__file__).with_name("words.txt")

@functools.lru_cache(maxsize=None)
def words():
    return WORDS.read_text(encoding="utf-8").split()

@functools.lru_cache(maxsize=None)
def length(text):
    return len(text)

def from_a_file(root):
    found = []
    return FileCheck(root, lambda parsed: found.extend(word for word in words() if word in parsed.source), lambda _: found, use_git=False)

def from_the_text(root):
    found = []
    return FileCheck(root, lambda parsed: found.append(length(parsed.source)), lambda _: found, use_git=False)
'''


def test_an_answer_that_was_there_before_the_walk_is_not_overlooked(tmp_path, parsed, monkeypatch):
    """A visit that took the words of another file from a memo was remembered when the memo had been filled before, so a change of that file was not seen."""
    root = _corpus(tmp_path / "src")
    (tmp_path / "check_with_a_memo.py").write_text(_CHECK_WITH_A_MEMO, encoding="utf-8")
    (tmp_path / "words.txt").write_text("value_1", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "check_with_a_memo", raising=False)
    import check_with_a_memo as module

    module.words()
    first = _run(root, asks=module.from_a_file, own=module.from_the_text)
    assert first["asks"] == ["value_1"]
    parsed.clear()
    (tmp_path / "words.txt").write_text("value_2", encoding="utf-8")
    module.words.cache_clear()
    module.words()
    assert _run(root, asks=module.from_a_file)["asks"] == ["value_2"]
    parsed.clear()
    assert _run(root, own=module.from_the_text)["own"] == first["own"]
    assert parsed == []  # a memo that only the visits filled says nothing that they could not say


def test_a_text_that_does_not_parse_is_no_question(tmp_path, parsed):
    """For the message about ``a b`` Python looks for the line in a file ``<unknown>``: the check saw every file in every run from then on."""
    root = _corpus(tmp_path)

    def tries(where: Path) -> FileCheck:
        found: "list[str]" = []

        def visit(_parsed) -> None:
            try:
                ast.parse("a b")
            except SyntaxError as exc:
                found.append(str(exc.msg))

        return FileCheck(where, visit, lambda _: found, use_git=False)

    first = _run(root, tries=tries)
    parsed.clear()
    assert _run(root, tries=tries) == first and parsed == []


def test_a_visit_that_failed_once_is_remembered_when_it_works(tmp_path, parsed):
    """The error of one run was written down as the reason why the check cannot be remembered, and stayed there after the file was put right."""
    root = _corpus(tmp_path)

    def divides(where: Path) -> FileCheck:
        found: "list[float]" = []
        return FileCheck(where, lambda one: found.append(1 / len(one.tree.body)), lambda _: found, use_git=False)

    _write(root / "m1.py", "")
    assert isinstance(run_checks({"divides": lambda: divides(root), "beside": lambda: _listing(root)})["divides"].error, ZeroDivisionError)
    _write(root / "m1.py", "one = 1\n")
    first = _run(root, divides=divides)
    parsed.clear()
    assert _run(root, divides=divides) == first and parsed == []


def test_an_effect_that_another_module_decides_is_remembered_and_follows_that_module(tmp_path, monkeypatch):
    """Whether ``execute(sql)`` is a driver's or the repository's own function stands in the file that it is imported from: the visit read that file, so the
    check of a repository with one such import was not remembered at all."""
    from py_ci_shared.effect_assertion_parity import assert_repo_effects_are_asserted

    refused: "list[str]" = []
    save = visit_cache.VisitCache.save
    monkeypatch.setattr(visit_cache.VisitCache, "save", lambda self: (save(self), refused.extend(self.without.values()))[0])
    for folder in ("src/pkg", "tests"):
        (tmp_path / folder).mkdir(parents=True)
    _write(tmp_path / "pyproject.toml", '[project]\nname = "pkg"\nversion = "1"\n')
    _write(tmp_path / "src/pkg/__init__.py", "")
    _write(tmp_path / "src/pkg/_common.py", "def execute(sql):\n    return sql\n")
    _write(tmp_path / "src/pkg/store.py", "from pkg._common import execute\n\ndef save(row):\n    execute('INSERT INTO t VALUES (1)')\n")
    _write(tmp_path / "tests/test_store.py", "from pkg.store import save\n\ndef test_save():\n    assert save(1) is None\n")

    def said() -> str:
        outcome = run_checks({"effects": lambda: assert_repo_effects_are_asserted.per_file(tmp_path)})["effects"]
        return str(outcome.error or outcome.value)

    assert [said(), said()] == ["2", "2"]
    _write(tmp_path / "src/pkg/_common.py", "from psycopg2.extras import execute_values as execute\n")
    assert "store.py calls `execute(...)`" in said()
    assert not refused


def test_the_modules_without_a_doctest_are_read_once_and_not_in_the_next_run(tmp_path, monkeypatch):
    from py_ci_shared import package_doctests

    root = tmp_path / "dtremembered"
    root.mkdir()
    for index in range(3):
        _write(root / f"m{index}.py", f"value = {index}\n")
    _write(root / "__init__.py", 'def one():\n    """\n    >>> one()\n    1\n    """\n    return 1\n')
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(visit_cache, "MANY_FILES", 1)
    looked: "list[str]" = []
    real = package_doctests.read_bytes_cached
    monkeypatch.setattr(package_doctests, "read_bytes_cached", lambda path: (looked.append(Path(path).name), real(path))[1])
    try:
        assert package_doctests.run_package_doctests("dtremembered") == (1, [], [])
        assert sorted(looked) == ["__init__.py", "m0.py", "m1.py", "m2.py"]
        looked.clear()
        assert package_doctests.run_package_doctests("dtremembered") == (1, [], [])
        assert looked == []
    finally:
        sys.modules.pop("dtremembered", None)
