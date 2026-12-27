"""``run_checks`` parses each file once for every check and gives each check its own verdict."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from py_ci_shared._core import lockstep, perfile, scan
from py_ci_shared._core.perfile import FileCheck, checked_per_file, run_check, run_checks


def _corpus(tmp_path: Path) -> Path:
    for index in range(3):
        (tmp_path / f"m{index}.py").write_text(f"value = {index}\n", encoding="utf-8")
    return tmp_path


def _names_check(root: Path, seen: "list[str]") -> FileCheck:
    def visit(parsed) -> None:
        assert isinstance(parsed.tree, ast.Module)
        seen.append(parsed.rel)

    def finish(result) -> int:
        result.assert_ok()
        return result.parsed_count

    return FileCheck(root, visit, finish, use_git=False)


def test_each_file_is_parsed_once_for_all_checks(tmp_path, monkeypatch):
    root, parsed = _corpus(tmp_path), []
    real = scan.parse_source
    monkeypatch.setattr(scan, "parse_source", lambda path: (parsed.append(Path(path).name), real(path))[1])
    first: "list[str]" = []
    second: "list[str]" = []
    outcomes = run_checks({"a": lambda: _names_check(root, first), "b": lambda: _names_check(root, second)})
    assert [outcomes[name].result() for name in ("a", "b")] == [3, 3]
    assert parsed == ["m0.py", "m1.py", "m2.py"]
    assert first == second == ["m0.py", "m1.py", "m2.py"]


def test_a_failing_check_leaves_the_others_running(tmp_path):
    root = _corpus(tmp_path)
    seen: "list[str]" = []

    def failing() -> FileCheck:
        def visit(parsed) -> None:
            raise ValueError(parsed.rel)

        return FileCheck(root, visit, lambda result: None, use_git=False)

    outcomes = run_checks({"bad": failing, "good": lambda: _names_check(root, seen)})
    with pytest.raises(ValueError, match=r"m0\.py"):
        outcomes["bad"].result()
    assert outcomes["good"].result() == 3


def test_an_unparsable_file_and_the_floor_reach_the_check(tmp_path):
    root = _corpus(tmp_path)
    (root / "broken.py").write_text("def (:\n", encoding="utf-8")
    with pytest.raises(scan.UnparsedFilesError, match=r"broken\.py"):
        run_check(_names_check(root, []))
    check = _names_check(root, [])
    check.min_files = 10
    with pytest.raises(scan.EmptyScanError):
        run_check(check)


def test_finish_cannot_walk_files_it_does_not_hold(tmp_path):
    check = FileCheck(_corpus(tmp_path), lambda parsed: None, list, use_git=False)
    with pytest.raises(TypeError, match="visit"):
        run_check(check)


def test_a_shared_pass_runs_a_marked_gate_through_its_per_file_form(tmp_path, monkeypatch):
    root, seen, walked = _corpus(tmp_path), [], []

    @checked_per_file(_names_check)
    def gate(path, out):
        raise AssertionError("the shared pass must use the per-file form")

    def unmarked() -> str:
        return "ran"

    shared = lockstep.SharedPass()
    marked, plain = shared.add(gate, root, seen), shared.add(unmarked)
    monkeypatch.setattr(perfile, "record_files_read", walked.append)
    assert (marked(), plain()) == (3, "ran")
    assert walked == [3]


def test_checks_of_one_corpus_share_its_file_list(tmp_path, monkeypatch):
    """Many checks of one directory list it once and hold one Path per file; another corpus over the same files reuses those Path objects."""
    from py_ci_shared._core import perfile, scan

    for number in range(5):
        (tmp_path / f"m{number}.py").write_text("x = 1\n", encoding="utf-8")
    listings = []
    real = scan._list_corpus
    monkeypatch.setattr(scan, "_list_corpus", lambda *a, **k: listings.append(a) or real(*a, **k))
    seen = {}

    def check(name, target):
        seen[name] = []
        return perfile.FileCheck(target, lambda parsed: seen[name].append((parsed.rel, id(parsed.path))), lambda scan: scan.parsed_count)

    factories = {f"g{i}": (lambda i=i: check(f"g{i}", tmp_path)) for i in range(20)}
    factories["files"] = lambda: check("files", sorted(tmp_path.glob("*.py")))
    outcomes = perfile.run_checks(factories)
    assert [outcome.result() for outcome in outcomes.values()] == [5] * 21
    assert len(listings) == 2
    assert all(seen[f"g{i}"] == seen["g0"] for i in range(20))
    assert [identity for _, identity in seen["files"]] == [identity for _, identity in seen["g0"]]


def test_a_listed_check_reads_a_generator_of_files(tmp_path):
    """The files may come from a generator: it is read once, for the order and for the walk."""
    from py_ci_shared._core import perfile

    for name in ("b.py", "a.py"):
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
    check = perfile.listed_check((p for p in tmp_path.glob("*.py")), lambda parsed: [parsed.path.name], lambda found, scan: found)
    assert sorted(perfile.run_check(check)) == ["a.py", "b.py"]


def test_what_a_check_collected_is_gone_when_the_next_one_finishes(tmp_path):
    """A shared walk of many checks would otherwise hold the facts of all of them until the last report is built."""
    import weakref

    class Facts(list):
        """A list that can be weakly referenced."""

    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    collected, alive = [], []

    def factory():
        facts = Facts()
        collected.append(weakref.ref(facts))

        def finish(_scan):
            alive.append(sum(ref() is not None for ref in collected))
            return len(facts)

        return FileCheck(tmp_path, lambda parsed: facts.append(parsed.rel), finish)

    outcomes = run_checks({"first": factory, "second": factory, "third": factory})

    assert [outcome.result() for outcome in outcomes.values()] == [1, 1, 1]
    assert alive == [3, 2, 1]


def test_checks_prepared_together_list_a_directory_once_and_share_its_paths(tmp_path, monkeypatch):
    """A hundred checks of one repository would otherwise stat every file a hundred times and hold a hundred copies of its name."""
    from py_ci_shared._core import corpus

    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    listed, kept = [], []
    real = corpus._listed
    monkeypatch.setattr(corpus, "_listed", lambda base, *args, **kwargs: listed.append(base) or real(base, *args, **kwargs))

    def factory():
        files = corpus.iter_files(tmp_path)
        kept.append(files[0])
        files.clear()  # the caller's own list: the next one still gets the file
        return FileCheck(tmp_path, lambda parsed: None, lambda scan: scan.parsed_count)

    outcomes = run_checks({"first": factory, "second": factory})
    assert [outcome.result() for outcome in outcomes.values()] == [1, 1]
    assert listed == [tmp_path]
    assert kept[0] is kept[1]

    (tmp_path / "b.py").write_text("y = 1\n", encoding="utf-8")
    assert len(corpus.iter_files(tmp_path)) == 2  # outside of a pass nothing is remembered


def test_packed_facts_come_back_as_they_were():
    """The first facts given for a name stay, and reading them leaves nothing unpacked behind."""
    from py_ci_shared._core.packed import PackedFacts, pack

    facts = PackedFacts()
    facts.add("m", pack({"names": {"a", "b"}}))
    facts.add("m", pack({"names": set()}))
    assert dict(facts) == {"m": {"names": {"a", "b"}}}
    assert "m" in facts and "n" not in facts and len(facts) == 1
    assert facts["m"] is not facts["m"]
