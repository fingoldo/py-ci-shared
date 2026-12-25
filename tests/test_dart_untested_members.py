"""Tests for py_ci_shared.dart_untested_members."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.dart_untested_members import assert_dart_members_are_tested, find_untested_dart_members

SOURCE = """import 'dart:async';

/// Adds.
int add(int a, int b) {
  return a + b;
}

String get name =>
    'seed';

int _hidden() => 1;

class Cart<T> extends Base {
  Cart(this.items);

  final List<T> items;

  @override
  Future<void> pay({
    required int cents,
  }) async {
    if (cents > 0) {
      send(cents);
    }
  }

  bool get isEmpty => items.isEmpty;

  // not run in tests: only a phone has it
  void vibrate() {
    buzz();
  }

  void _private() {}
}
"""


def _found(tmp_path: Path, zero: set[int], files: "dict[str, str] | None" = None, listed: str = "lib/a.dart") -> list[tuple[str, int, str]]:
    for rel, text in {"lib/a.dart": SOURCE, **(files or {})}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode())
    (tmp_path / "coverage").mkdir(exist_ok=True)
    lines = [5, 8, 9, 11, 14, 22, 23, 27, 31, 34]
    report = "".join(f"DA:{n},{0 if n in zero else 3}\n" for n in lines)
    (tmp_path / "coverage/lcov.info").write_text(f"SF:{listed}\n{report}end_of_record\n", encoding="utf-8")
    return [(f.path, f.line, f.message) for f in find_untested_dart_members(tmp_path, use_git=False)]


def test_a_member_that_no_test_runs(tmp_path):
    zero = {5, 8, 9, 11, 14, 22, 23, 27, 31, 34}
    assert _found(tmp_path, zero) == [
        ("lib/a.dart", 4, "add is run by no test"),
        ("lib/a.dart", 8, "name is run by no test"),
        ("lib/a.dart", 14, "Cart is run by no test"),
        ("lib/a.dart", 19, "Cart.pay is run by no test"),
        ("lib/a.dart", 27, "Cart.isEmpty is run by no test"),
    ]
    with pytest.raises(BaseException, match=r"Cart\.pay is run by no test"):
        assert_dart_members_are_tested(tmp_path, use_git=False)


def test_one_line_that_ran_is_enough(tmp_path):
    assert _found(tmp_path, {23, 31}, listed="D:\\\\work\\\\lib\\\\a.dart".replace("\\\\", "\\")) == []


def test_a_file_that_no_test_loads(tmp_path):
    files = {"lib/b.dart": "void b() {\n  run();\n}\n", "lib/c.dart": "export 'b.dart';\n", "lib/d.g.dart": "void d() {\n  run();\n}\n"}
    assert _found(tmp_path, set(), files) == [("lib/b.dart", 1, "no test loads this file, which has b")]


def test_without_a_report_nothing_was_checked(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib/a.dart").write_text(SOURCE, encoding="utf-8")
    with pytest.raises(BaseException, match="flutter test --coverage"):
        assert_dart_members_are_tested(tmp_path, use_git=False)
