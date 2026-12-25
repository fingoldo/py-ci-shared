"""Tests for py_ci_shared.dart_doc_examples; the analyzer is played, so that no Dart is needed."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from py_ci_shared.dart_doc_examples import assert_dart_doc_examples_compile, find_broken_dart_doc_examples

FENCE = "```"


def _line(path: Path, number: int, kind: str, code: str, message: str) -> str:
    return f"ERROR|{kind}|{code}|{path}|{number}|1|3|{message}"


def _analyzer(folder: Path) -> str:
    """Knows two rules: a statement stands in a function only, and `Grid` has no `colour`."""
    out = ["Analyzing..."]
    for path in sorted(folder.glob("*.dart")):
        lines = path.read_text(encoding="utf-8").splitlines()
        in_function = any("() async {" in line for line in lines)
        for number, line in enumerate(lines, start=1):
            if re.match(r"\s*(?:Grid|final grid)", line) and not in_function:
                out.append(_line(path, number, "SYNTACTIC_ERROR", "EXPECTED_TOKEN", "no statement here"))
            if "colour:" in line:
                out.append(_line(path, number, "COMPILE_TIME_ERROR", "UNDEFINED_NAMED_PARAMETER", "no parameter 'colour'"))
            if "MyApp" in line:
                out.append(_line(path, number, "COMPILE_TIME_ERROR", "UNDEFINED_FUNCTION", "no MyApp"))
            if "%%" in line:
                out.append(_line(path, number, "SYNTACTIC_ERROR", "MISSING_IDENTIFIER", "what is this"))
    return "\n".join(out)


def _package(tmp_path: Path, files: dict[str, str]) -> Path:
    config = {"packages": [{"name": "seed", "rootUri": "../", "packageUri": "lib/"}, {"name": "b", "rootUri": "file:///b"}]}
    for rel, text in {".dart_tool/package_config.json": json.dumps(config), "lib/z.dart": "\n", **files}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode())
    return tmp_path


def _found(tmp_path: Path, files: dict[str, str]) -> list[tuple[str, int, str]]:
    return [(f.path, f.line, f.rule) for f in find_broken_dart_doc_examples(_package(tmp_path, files), analyze=_analyzer, use_git=False)]


def test_a_parameter_that_is_not_there(tmp_path):
    doc = f"# Seed\n\n{FENCE}dart\nimport 'package:seed/z.dart';\n\nfinal grid = Grid(\n  colour: 1,\n);\n{FENCE}\n"
    comment = f"/// A grid.\n///\n/// {FENCE}dart\n/// Grid(\n///   colour: 1,\n/// );\n/// {FENCE}\nclass Grid {{}}\n"
    files = {"README.md": doc, "lib/a.dart": comment}
    assert _found(tmp_path, files) == [("lib/a.dart", 5, "example-does-not-fit"), ("README.md", 7, "example-does-not-fit")]
    with pytest.raises(BaseException, match="no parameter 'colour'"):
        assert_dart_doc_examples_compile(tmp_path, analyze=_analyzer, use_git=False)


def test_what_an_example_may_leave_out(tmp_path):
    body = "Grid(MyApp(), child: ..., rows: [...rows]);\nif (a) { ... }\n...\n"
    seen: list[str] = []

    def analyze(folder: Path) -> str:
        seen.extend(path.read_text(encoding="utf-8") for path in folder.glob("example_0_2.dart"))
        packages = json.loads((folder / ".dart_tool/package_config.json").read_text(encoding="utf-8"))["packages"]
        assert packages[0]["rootUri"] == tmp_path.resolve().as_uri()
        assert packages[1]["rootUri"] == "file:///b"
        return _analyzer(folder)

    root = _package(tmp_path, {"README.md": f"{FENCE}dart\n{body}{FENCE}\n"})
    assert find_broken_dart_doc_examples(root, analyze=analyze, use_git=False) == []
    assert "child: valueOfTheReader, rows: [...rows]);\nif (a) {}\n\n" in seen[0]


def test_what_nobody_can_read_and_what_is_not_meant_to_be_read(tmp_path):
    text = f"{FENCE}dart{{}}\n%%\n{FENCE}\n"
    assert _found(tmp_path, {"README.md": text.format("")}) == [("README.md", 2, "example-cannot-be-parsed")]
    assert _found(tmp_path, {"README.md": text.format(" no-compile")}) == []


def test_without_the_packages_nothing_was_compiled(tmp_path):
    (tmp_path / "README.md").write_text(f"{FENCE}dart\nGrid();\n{FENCE}\n", encoding="utf-8")
    (tmp_path / "lib").mkdir()
    with pytest.raises(AssertionError, match="dart pub get"):
        assert_dart_doc_examples_compile(tmp_path, analyze=_analyzer, use_git=False)


def test_reports_and_generated_files_are_left_out(tmp_path):
    example = f"/// {FENCE}dart\n/// Grid(colour: 1);\n/// {FENCE}\nclass Grid {{}}\n"
    files = {
        "audits/2026-01-01/a.md": f"{FENCE}dart\nGrid(colour: 1);\n{FENCE}\n",
        "lib/l10n.dart": f"import 'a.dart';\n\n// ignore_for_file: type=lint\n\n{example}",
        "lib/m.g.dart": example,
        "lib/own.dart": example,
    }
    assert _found(tmp_path, files) == [("lib/own.dart", 2, "example-does-not-fit")]
