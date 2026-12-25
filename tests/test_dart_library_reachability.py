"""Tests for py_ci_shared.dart_library_reachability."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.dart_library_reachability import assert_library_files_are_reached, find_unreached_library_files, reached_source_text


def _corpus(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode())
    return tmp_path


APP = {
    "pubspec.yaml": "name: seed_app\n",
    "lib/main.dart": "import 'src/a.dart';\nimport 'package:seed_app/src/b.dart' deferred as b;\nimport 'package:other/c.dart';\n// import 'src/dead.dart';\n",
    "lib/main_dev.dart": "import 'src/dev.dart';\n",
    "lib/src/a.dart": "export 'stub.dart'\n    if (dart.library.js_interop) 'web.dart'\n    if (dart.library.io) 'io.dart';\npart 'a_part.dart';\n",
    "lib/src/a_part.dart": "part of 'a.dart';\n",
    "lib/src/b.dart": "class B {}\n",
    "lib/src/dev.dart": "",
    "lib/src/stub.dart": "",
    "lib/src/web.dart": "",
    "lib/src/io.dart": "import '../src/deep/../b.dart';\n",
    "test/a_test.dart": "import 'package:seed_app/src/dead.dart';\n",
}


def test_every_kind_of_directive_is_followed(tmp_path):
    root = _corpus(tmp_path, APP)
    assert find_unreached_library_files(root, use_git=False) == []
    assert_library_files_are_reached(root, use_git=False)


def test_a_file_only_a_comment_a_test_or_another_dead_file_names(tmp_path):
    dead = {"lib/src/dead.dart": "import 'dead_too.dart';\n", "lib/src/dead_too.dart": "l10n.unused;\n", "lib/src/x.g.dart": ""}
    root = _corpus(tmp_path, {**APP, **dead})
    assert [f.path for f in find_unreached_library_files(root, use_git=False)] == ["lib/src/dead.dart", "lib/src/dead_too.dart"]
    assert "l10n.unused" not in reached_source_text(root, use_git=False)
    assert "class B" in reached_source_text(root, use_git=False)
    with pytest.raises(BaseException, match="dead_too"):
        assert_library_files_are_reached(root, use_git=False)


def test_a_package_starts_at_its_public_files(tmp_path):
    files = {"pubspec.yaml": "name: kit\n", "lib/kit.dart": "export 'src/a.dart';\n", "lib/testing.dart": "", "lib/src/a.dart": "", "lib/src/b.dart": ""}
    root = _corpus(tmp_path, files)
    assert [f.path for f in find_unreached_library_files(root, use_git=False)] == ["lib/src/b.dart"]
    assert [f.path for f in find_unreached_library_files(root, entries=["lib/testing.dart"], use_git=False)] == [
        "lib/kit.dart",
        "lib/src/a.dart",
        "lib/src/b.dart",
    ]


def test_a_folder_without_a_library_proves_nothing(tmp_path):
    with pytest.raises(BaseException, match="dart_library_reachability"):
        assert_library_files_are_reached(_corpus(tmp_path, {"pubspec.yaml": "name: a\n"}), use_git=False)
