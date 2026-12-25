"""The Dart examples in documents and doc comments still fit the code they show.

An example is read more often than the signature beside it, and nothing compiles it: a parameter that is renamed or becomes
required leaves every example with the old form, and the reader copies an error.

Every fenced ``dart`` block of the documents and of the ``///`` comments under *lib_dir* is written into a throwaway folder
that has the packages of this one, and ``dart analyze`` reads them together. A block is often a piece: members of a class, or a few
statements. Each is tried as a file, as the body of a class, as the body of a function and as a value, and the reading with
the fewest errors counts.

A name that the example does not define (``MyApp``, ``context``) is no finding, and what the analyzer cannot know because of it is
not reported either. Reported is what is wrong about names that exist: a parameter, a member or a constant that is not there, a
missing argument, a value of the wrong type, and a block that cannot be parsed in any reading. Three dots for what is left out
are fine: as a line, a body or a value. ```` ```dart no-compile ```` leaves a block out.

Audit reports (``audits/``) quote code as it was on their day, and nobody edits a generated file: both are left out.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, NamedTuple, Optional, Union

from ._core import DEFAULT_EXCLUDE, Finding, ParsedFile, ScanResult, iter_files, relative_posix
from ._core.inputs import find_program
from ._core.source import text_lines
from ._core.outcome import add_note
from ._gate_run import enforce_findings
from .comment_repo_paths import _EMPTY_TREE
from .dart_library_reachability import GENERATED
from .dart_scanners import GENERATED_MARKERS

__all__ = ["REFRESH_FLAG", "assert_dart_doc_examples_compile", "find_broken_dart_doc_examples"]

GATE = "dart_doc_examples"
REFRESH_FLAG = "--refresh-dart-doc-examples-baseline"
RULE_WRONG = "example-does-not-fit"
RULE_SYNTAX = "example-cannot-be-parsed"
_FENCE = re.compile(r"^(?P<margin>\s*(?:///\s?)?)```dart(?P<info>[^\n`]*)\n(?P<body>.*?)^\s*(?:///\s?)?```\s*$", re.MULTILINE | re.DOTALL)
_COMMENT = re.compile(r"^\s*///\s?", re.MULTILINE)
_IMPORT = re.compile(r"^[ \t]*import\s[^;]*;[ \t]*$", re.MULTILINE)
_OPEN_BODY = re.compile(r"\{\s*\.\.\.\s*\}")
_ONLY_DOTS = re.compile(r"^\s*(?://\s*)?\.\.\.\s*$", re.MULTILINE)
# Three dots that spread nothing stand for a value the reader has.
_LEFT_OUT = re.compile(r"\.\.\.(?=\s*[,);\]}])")
_READINGS = (
    ("", ""),
    ("abstract class ExampleOfADocument {", "}"),
    ("Future<void> exampleOfADocument() async {", "}"),
    ("final Object? exampleOfADocument =", ";"),
)
_ABOUT_KNOWN_NAMES = frozenset(
    "undefined_named_parameter missing_required_argument undefined_method undefined_getter undefined_setter undefined_operator "
    "undefined_enum_constant new_with_undefined_constructor new_with_undefined_constructor_default undefined_hidden_name undefined_shown_name "
    "argument_type_not_assignable not_enough_positional_arguments not_enough_positional_arguments_name_plural "
    "not_enough_positional_arguments_name_singular not_enough_positional_arguments_plural not_enough_positional_arguments_singular "
    "extra_positional_arguments extra_positional_arguments_could_be_named invalid_assignment wrong_number_of_type_arguments "
    "instantiate_abstract_class invalid_override uri_does_not_exist".split()
)
_TIMEOUT_S = 600
_REPORTS = "audits"
# `flutter gen-l10n` writes no word about itself, only this line.
_GENERATED_HEAD = (*GENERATED_MARKERS, "// ignore_for_file: type=lint")


class _Block(NamedTuple):
    rel: str
    line: int
    code: str


class _Error(NamedTuple):
    file: str
    line: int
    code: str
    kind: str
    message: str


Analyze = Callable[[Path], str]


def _blocks(rel: str, text: str) -> Iterator[_Block]:
    for m in _FENCE.finditer(text):
        if "no-compile" in m.group("info"):
            continue
        body = m.group("body")
        if "///" in m.group("margin"):
            body = _COMMENT.sub("", body)
        yield _Block(rel, text.count("\n", 0, m.start("body")) + 1, _LEFT_OUT.sub("valueOfTheReader", _ONLY_DOTS.sub("", _OPEN_BODY.sub("{}", body))))


def _file_of(block: _Block, imports: Sequence[str], reading: tuple[str, str]) -> tuple[str, int]:
    """The text of the file for one reading, and how many lines stand above the example."""
    own = _IMPORT.findall(block.code)
    # An import inside of a class or a function is none: it moves up, and its line stays empty.
    body = _IMPORT.sub("", block.code)
    head = [*(line for line in imports if line not in own), *(line.strip() for line in own), reading[0]]
    return "\n".join([*head, body, reading[1], ""]), len(head)


def _run_dart(folder: Path) -> str:
    dart = find_program("dart")
    if dart is None:
        raise AssertionError("dart is not on PATH, so no example was compiled")
    done = subprocess.run(  # nosec B603
        [dart, "analyze", "--format=machine", "."], cwd=folder, capture_output=True, encoding="utf-8", errors="replace", timeout=_TIMEOUT_S, check=False
    )
    return done.stdout + done.stderr


def _errors(output: str) -> dict[str, list[_Error]]:
    found: dict[str, list[_Error]] = {}
    for line in text_lines(output):
        parts = line.split("|")
        if len(parts) >= 8 and parts[0] == "ERROR":
            name = re.split(r"[\\/]+", parts[3])[-1]
            found.setdefault(name, []).append(_Error(name, int(parts[4]), parts[2].lower(), parts[1], "|".join(parts[7:])))
    return found


def _write_packages(root: Path, folder: Path) -> None:
    """The package list of *root* with absolute places, so that the throwaway folder resolves the same packages."""
    source = root / ".dart_tool" / "package_config.json"
    if not source.is_file():
        raise AssertionError(f"{source} is missing: run `dart pub get` first, no example was compiled")
    config = json.loads(source.read_text(encoding="utf-8"))
    for package in config.get("packages", []):
        uri = package["rootUri"]
        if ":" not in uri:
            package["rootUri"] = (source.parent / uri).resolve().as_uri()
    (folder / ".dart_tool").mkdir()
    (folder / ".dart_tool" / "package_config.json").write_text(json.dumps(config), encoding="utf-8")
    (folder / "analysis_options.yaml").write_text("analyzer:\n", encoding="utf-8")


def _judge(block: _Block, readings: Sequence[tuple[list[_Error], int]]) -> Iterator[Finding]:
    """What the best reading of *block* says; *readings* has its errors and the number of lines above the example."""

    def weight(errors: Iterable[_Error]) -> tuple[int, int]:
        listed = list(errors)
        return sum(e.kind == "SYNTACTIC_ERROR" for e in listed), sum(e.code in _ABOUT_KNOWN_NAMES for e in listed)

    errors, above = min(readings, key=lambda r: weight(r[0]))
    broken = [e for e in errors if e.kind == "SYNTACTIC_ERROR"]
    for error in broken[:1] or [e for e in errors if e.code in _ABOUT_KNOWN_NAMES]:
        rule = RULE_SYNTAX if broken else RULE_WRONG
        line = block.line + max(error.line - above - 1, 0)
        yield Finding(block.rel, line, rule, f"{error.message} ({error.code})", key=f"{rule}::{error.code}::{error.message}")


def _is_generated(rel: str, text: str) -> bool:
    return rel.endswith(GENERATED) or (rel.endswith(".dart") and any(marker in text[:400] for marker in _GENERATED_HEAD))


def _scan(
    root: Path, lib_dir: str, documents: Sequence[str], imports: Sequence[str], analyze: Analyze, use_git: Optional[bool]
) -> tuple[list[Finding], ScanResult, int]:
    scan = ScanResult(root=root, min_files=0)
    blocks: list[_Block] = []
    paths = [
        *iter_files(root / lib_dir, ("*.dart",), use_git=use_git),
        *iter_files(root, tuple(documents), exclude=DEFAULT_EXCLUDE | {_REPORTS}, use_git=use_git),
    ]
    for path in dict.fromkeys(paths):
        rel = relative_posix(path, root)
        text = scan.text_of(path, rel)
        if text is None or _is_generated(rel, text):
            continue
        scan.files.append(ParsedFile(path, rel, _EMPTY_TREE, ""))
        blocks.extend(_blocks(rel, text.replace("\r\n", "\n")))
    if not blocks:
        return [], scan, 0
    above: dict[str, int] = {}
    with tempfile.TemporaryDirectory(prefix="dart_doc_examples_") as made:
        folder = Path(made)
        _write_packages(root, folder)
        for i, block in enumerate(blocks):
            for j, reading in enumerate(_READINGS):
                text, above[f"example_{i}_{j}.dart"] = _file_of(block, imports, reading)
                (folder / f"example_{i}_{j}.dart").write_text(text, encoding="utf-8")
        errors = _errors(analyze(folder))
    findings: list[Finding] = []
    for i, block in enumerate(blocks):
        names = [f"example_{i}_{j}.dart" for j in range(len(_READINGS))]
        findings.extend(_judge(block, [(errors.get(name, []), above[name]) for name in names]))
    return findings, scan, len(blocks)


def find_broken_dart_doc_examples(
    package_root: Union[str, Path],
    *,
    lib_dir: str = "lib",
    documents: Sequence[str] = ("*.md",),
    imports: Sequence[str] = (),
    analyze: Optional[Analyze] = None,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every example that no longer fits. *imports* are the lines a reader has at the top of the file (``import '…';``)."""
    return _scan(Path(package_root), lib_dir, documents, imports, analyze or _run_dart, use_git)[0]


def assert_dart_doc_examples_compile(
    package_root: Union[str, Path],
    *,
    lib_dir: str = "lib",
    documents: Sequence[str] = ("*.md",),
    imports: Sequence[str] = (),
    analyze: Optional[Analyze] = None,
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on an example that does not fit the code, and when ``dart`` or the packages are not there to compile it."""
    findings, scan, examples = _scan(Path(package_root), lib_dir, documents, imports, analyze or _run_dart, use_git)
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="change the example with the code, or say ```dart no-compile when it is not meant to be Dart",
    )
    add_note(f"{examples} example(s) compiled")
