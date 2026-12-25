"""Tests for py_ci_shared.dart_statement_deletion; the test run is played by a function."""

from __future__ import annotations

from pathlib import Path

import pytest

import py_ci_shared.dart_statement_deletion as deletion
from py_ci_shared.dart_statement_deletion import find_unnoticed_deletions, removable_statements

SOURCE = """class Cart {
  Cart();

  Future<void> pay(int cents) async {
    final total = add(cents);
    if (total < 0) {
      throw StateError('no; {');
    }
    int more = 1;
    String label(int a) => '$a';
    _total = total; // the sum
    await _send(
      total,
      more,
    );
    AppLog.log('paid');
    listeners.forEach((listener) {
      listener.tell();
    });
    return done();
  }
}
"""


def test_what_can_be_taken_away():
    found = [(s.first, s.last) for s in removable_statements(SOURCE)]
    assert found == [(7, 7), (11, 11), (12, 15), (17, 19)]
    assert (16, 16) in [(s.first, s.last) for s in removable_statements(SOURCE, ignored_calls=())]


def _package(tmp_path: Path) -> Path:
    (tmp_path / "a.dart").write_bytes(SOURCE.encode())
    return tmp_path


def test_a_statement_that_no_test_misses(tmp_path):
    root = _package(tmp_path)
    states: list[str] = []

    def passes(tests) -> bool:
        assert list(tests) == ["a_test.dart"]
        states.append((root / "a.dart").read_text(encoding="utf-8"))
        return "_send(" in states[-1] and "throw" in states[-1]

    kept = find_unnoticed_deletions(root, "a.dart", ["a_test.dart"], passes=passes, uncommitted=True)
    assert [s.first for s in kept] == [11, 17]
    assert (root / "a.dart").read_bytes() == SOURCE.encode()
    assert len({state.count("\n") for state in states}) == 1
    assert [s.first for s in find_unnoticed_deletions(root, "a.dart", ["a_test.dart"], passes=passes, uncommitted=True, lines=(15, 17))] == [17]


def test_the_file_is_put_back_when_the_run_is_interrupted(tmp_path):
    root = _package(tmp_path)

    def passes(_tests) -> bool:
        if (root / "a.dart").read_bytes() != SOURCE.encode():
            raise KeyboardInterrupt
        return True

    with pytest.raises(KeyboardInterrupt):
        find_unnoticed_deletions(root, "a.dart", ["a_test.dart"], passes=passes, uncommitted=True)
    assert (root / "a.dart").read_bytes() == SOURCE.encode()


def test_when_nothing_is_tried(tmp_path, monkeypatch):
    root = _package(tmp_path)
    with pytest.raises(AssertionError, match="no test was given"):
        find_unnoticed_deletions(root, "a.dart", [], passes=lambda _: True)
    with pytest.raises(AssertionError, match="before anything is deleted"):
        find_unnoticed_deletions(root, "a.dart", ["t"], passes=lambda _: False, uncommitted=True)
    monkeypatch.setattr(deletion, "git_output", lambda *_a, **_k: " M a.dart")
    with pytest.raises(AssertionError, match="not committed"):
        find_unnoticed_deletions(root, "a.dart", ["t"], passes=lambda _: True)


def test_the_command_line(tmp_path, monkeypatch, capsys):
    root = _package(tmp_path)
    monkeypatch.setattr(deletion, "_flutter_test", lambda _root: lambda _tests: True)
    assert deletion.main(["a.dart", "t.dart", "--root", str(root), "--lines", "12-15", "--uncommitted"]) == 1
    assert capsys.readouterr().out == "a.dart:12: no test misses `await _send( total, more, );`\n"
    assert deletion.main(["a.dart", "t.dart", "--root", str(root), "--lines", "1", "--uncommitted"]) == 0
