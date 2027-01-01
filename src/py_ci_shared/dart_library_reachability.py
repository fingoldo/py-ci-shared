"""Every file under ``lib/`` is reached from ``main.dart``, or from a public library of a package, through import, export and part.

A file that is not is dead code, or a feature somebody forgot to connect.
The Dart compiler leaves such a file out without a word and the analyzer reads it like any other. One app kept nine texts of
its catalogue alive that way: the check for unused texts found a reader, and the reader itself was read by nobody.

``import``, ``export`` and ``part`` are followed from ``lib/main.dart`` and every ``lib/main_*.dart``, with relative and
``package:`` addresses, deferred imports and every branch of a conditional one. A package without a ``main.dart`` starts at
every file directly under ``lib/``: that is what others can import.

:func:`reached_source_text` gives the text of the reached files, for a check such as ``arb_checks.find_dead_keys`` that asks
whether a name is used.

Limits: an unused class or function inside a reached file is not seen. A file kept on purpose is a baseline entry with its
reason.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ScanResult, iter_files, read_text_if_not_binary, relative_posix
from ._dart_source import _strip_comments
from ._gate_run import enforce_findings
from ._core.visit_cache import facts_of_files
from ._gate_report import text_scan_result

__all__ = ["GENERATED", "REFRESH_FLAG", "RULE", "assert_library_files_are_reached", "find_unreached_library_files", "reached_source_text"]

RULE = "unreached-library-file"
GATE = "dart_library_reachability"
REFRESH_FLAG = "--refresh-dart-library-reachability-baseline"
#: Ends of file names that a generator writes.
GENERATED = (".g.dart", ".freezed.dart", ".gr.dart", ".mocks.dart")
_DIRECTIVE = re.compile(r"^[ \t]*(?:import|export|part)\s+(?=['\"])([^;]*);", re.MULTILINE)
_ADDRESS = re.compile(r"['\"]([^'\"]+\.dart)['\"]")
_NAME = re.compile(r"^name:\s*['\"]?(\w+)", re.MULTILINE)
_MAIN = re.compile(r"lib/main(?:_\w+)?\.dart")


def _targets(rel: str, text: str, package: str) -> Iterator[str]:
    for directive in _DIRECTIVE.finditer(_strip_comments(text)):
        for address in _ADDRESS.findall(directive.group(1)):
            own = f"package:{package}/"
            if address.startswith(own):
                yield "lib/" + address[len(own) :]
            elif ":" not in address:
                yield posixpath.normpath(posixpath.join(posixpath.dirname(rel), address))


def _walk(root: Path, entries: Sequence[str], use_git: Optional[bool]) -> tuple[dict[str, Path], set[str]]:
    """Every file under ``lib/`` by its relative name, and the names of those that an entry reaches."""
    named = ((relative_posix(path, root), path) for path in iter_files(root, ("*.dart",), use_git=use_git))
    files = {rel: path for rel, path in named if rel.startswith("lib/")}
    spec = root / "pubspec.yaml"
    name = _NAME.search(spec.read_text(encoding="utf-8-sig")) if spec.is_file() else None
    package = name.group(1) if name else ""
    named_by = facts_of_files(
        list(files.values()), lambda path: tuple(dict.fromkeys(_targets(relative_posix(path, root), read_text_if_not_binary(path) or "", package))), root
    )
    targets = dict(zip(files, named_by))
    starts = list(entries) or [rel for rel in files if _MAIN.fullmatch(rel)] or [rel for rel in files if rel.count("/") == 1]
    if "lib/main.dart" not in files and not entries:
        starts = [rel for rel in files if rel.count("/") == 1]
    reached: set[str] = set()
    while starts:
        rel = starts.pop()
        if rel in reached or rel not in files:
            continue
        reached.add(rel)
        starts.extend(targets[rel])
    return files, reached


def _scan(root: Path, entries: Sequence[str], use_git: Optional[bool]) -> tuple[list[Finding], ScanResult]:
    files, reached = _walk(root, entries, use_git)
    scan = text_scan_result(root, sorted(reached), [])
    message = "is reached from no entry of the app: connect it, or delete it with its texts and tests"
    dead = sorted(rel for rel in files if rel not in reached and not rel.endswith(GENERATED))
    return [Finding(rel, 1, RULE, message, key=f"{RULE}::{rel}") for rel in dead], scan


def find_unreached_library_files(package_root: Union[str, Path], *, entries: Sequence[str] = (), use_git: Optional[bool] = None) -> list[Finding]:
    """Every file under ``lib/`` of the package at *package_root* that no entry reaches. *entries* replaces the entries named above."""
    return _scan(Path(package_root), entries, use_git)[0]


def reached_source_text(package_root: Union[str, Path], *, entries: Sequence[str] = (), use_git: Optional[bool] = None) -> str:
    """The text of every reached file under ``lib/``, in the order of their names."""
    files, reached = _walk(Path(package_root), entries, use_git)
    return "\n".join(read_text_if_not_binary(files[rel]) or "" for rel in sorted(reached))


def assert_library_files_are_reached(
    package_root: Union[str, Path],
    *,
    entries: Sequence[str] = (),
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on an unreached library file, and on fewer than *min_files* reached ones."""
    findings, scan = _scan(Path(package_root), entries, use_git)
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="connect the file or delete it",
    )
