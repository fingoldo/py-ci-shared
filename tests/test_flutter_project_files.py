"""Tests for py_ci_shared.flutter_project_files."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.flutter_project_files import assert_flutter_project_files, find_flutter_project_file_problems


def _corpus(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode())
    return tmp_path


SPEC = """name: seed_app
description: Counts seeds.
dev_dependencies:
  flutter_test:
    sdk: flutter
  mocktail: ^1.0.0
"""


def _found(tmp_path: Path, files: dict[str, str], **kwargs) -> list[tuple[str, int, str]]:
    found = find_flutter_project_file_problems(_corpus(tmp_path, {"pubspec.yaml": SPEC, **files}), use_git=False, **kwargs)
    return [(f.path, f.line, f.rule) for f in found]


def test_a_development_dependency_that_nothing_uses(tmp_path):
    named = {"README.md": "mocktail\n", "tool/a.sh": "# mocktail\necho not-mocktail\n"}
    assert _found(tmp_path, named) == [("pubspec.yaml", 6, "unused-dev-dependency")]
    with pytest.raises(BaseException, match="mocktail is imported"):
        assert_flutter_project_files(tmp_path, use_git=False)
    assert _found(tmp_path, {}, used_elsewhere={"mocktail": " "}) != []
    assert _found(tmp_path, {}, used_elsewhere={"mocktail": "a tool outside of the repository reads it"}) == []


@pytest.mark.parametrize(
    "used",
    [
        {"test/a_test.dart": "import 'package:mocktail/mocktail.dart';\n"},
        {"analysis_options.yaml": "include: package:mocktail/a.yaml\n"},
        {"analysis_options.yaml": "plugins:\n  mocktail: ^1.0.0\n"},
        {"tool/gen.sh": "dart run mocktail\n"},
        {".githooks/pre-push": "dart run mocktail\n"},
        {".github/workflows/a.yml": "run: dart run mocktail\n"},
        {"mocktail.yaml": "a: 1\n"},
        {"pubspec.yaml": SPEC + "mocktail:\n  a: 1\n"},
    ],
)
def test_every_way_to_use_one(tmp_path, used):
    assert _found(tmp_path, used) == []


def test_a_builder_is_used_by_build_runner(tmp_path):
    lines = "name: a\ndev_dependencies:\n  riverpod_generator: ^1.0.0\n"
    assert _found(tmp_path, {"pubspec.yaml": lines}) == [("pubspec.yaml", 3, "unused-dev-dependency")]
    assert _found(tmp_path, {"pubspec.yaml": lines + "  build_runner: ^2.0.0\n", "tool/g.sh": "dart run build_runner build\n"}) == []


def test_what_the_template_left_in_the_web_folder(tmp_path):
    spec = "name: a\n"
    manifest = (
        '{\n  "background_color": "#0175C2",\n  "theme_color": "#112233",\n  "description": "A new Flutter project.",\n  "orientation": "portrait-primary"\n}\n'
    )
    page = '<meta content="#445566" name="theme-color" media="(prefers-color-scheme: light)">\n<meta name="theme-color" content="#0A4A36">\n'
    files = {"pubspec.yaml": spec, "web/manifest.json": manifest, "web/index.html": page}
    rel = "web/manifest.json"
    assert _found(tmp_path, files) == [
        (rel, 2, "manifest-colour"),
        (rel, 3, "manifest-colour"),
        (rel, 4, "template-description"),
        (rel, 5, "manifest-orientation"),
    ]
    clean = '{"background_color": "#FFFFFF", "theme_color": "#0a4a36", "orientation": "any"}\n'
    assert _found(tmp_path, {**files, rel: clean}) == []
    locked = '{"theme_color": "#445566", "orientation": "landscape"}\n'
    assert _found(tmp_path, {**files, rel: locked}, orientation_lock="the board is wide") == []


def test_a_manifest_that_cannot_be_read_is_a_finding(tmp_path):
    assert ("web/manifest.json", 2, "unparsed-file") in _found(tmp_path, {"pubspec.yaml": "name: a\n", "web/manifest.json": '{\n  "a": ,\n}\n'})


def test_a_folder_without_a_pubspec_proves_nothing(tmp_path):
    with pytest.raises(BaseException, match="flutter_project_files"):
        assert_flutter_project_files(tmp_path, use_git=False)


def test_a_package_that_others_depend_on_names_no_dependency_it_does_not_use(tmp_path):
    spec = "name: a\ndependencies:\n  flutter:\n    sdk: flutter\n  http: ^1.0.0\n  meta: ^1.0.0\n"
    files = {"pubspec.yaml": spec, "lib/a.dart": "import 'package:meta/meta.dart';\n", "test/a_test.dart": "import 'package:http/http.dart';\n"}
    assert _found(tmp_path, files) == []
    assert _found(tmp_path, files, held_versions={}) == [("pubspec.yaml", 5, "unused-dependency")]
    assert _found(tmp_path, files, held_versions={"http": "2.0 breaks the client"}) == []
