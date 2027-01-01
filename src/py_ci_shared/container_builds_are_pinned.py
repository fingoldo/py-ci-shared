"""A Dockerfile names what it takes from outside by its content: digests, checksums, commits and lock files.

The same file then builds the same image next month, which a name somebody can move does not promise:

* ``FROM`` and ``COPY --from`` of an outside image carry ``@sha256:...``. A tag can move, and one app's tag had never existed;
* what ``curl``, ``wget`` or ``ADD`` brings from an address is compared with a checksum in the same instruction
  (``sha256sum -c``, ``shasum -a 256 -c``, ``cksum``, or ``ADD --checksum=``);
* ``git clone`` and ``git fetch`` end at a commit of 40 hex digits;
* packages are installed from their lock file: ``flutter|dart pub get --enforce-lockfile``, ``npm ci``, ``yarn install
  --immutable|--frozen-lockfile``, ``pnpm install --frozen-lockfile``, ``pip install --require-hashes`` or with ``-c``.

``ARG`` and ``ENV`` values with a default are put in. ``scratch`` and earlier stages are no outside images. Packages of the
system (``apk``, ``apt``) are left alone: a pinned one breaks the build on the day the mirror drops it.

A script beside it that waits for a deployment has to look for something that differs from commit to commit; one that reads
only the version of ``pubspec.yaml`` or ``package.json`` is content with the old one. Scripts called ``wait*`` are read for that.

Usage in a consumer's meta test::

    from py_ci_shared.container_builds_are_pinned import assert_container_builds_are_pinned

    def test_container_builds_are_pinned():
        assert_container_builds_are_pinned(REPO_ROOT)
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ScanResult, SourceProblem, iter_files, relative_posix
from ._core.source import text_lines
from ._gate_run import enforce_findings
from ._gate_report import facts_of_texts, text_scan_result

__all__ = ["REFRESH_FLAG", "RULE", "assert_container_builds_are_pinned", "find_unpinned_container_builds"]

RULE = "unpinned-container-build"
GATE = "container_builds_are_pinned"
REFRESH_FLAG = "--refresh-container-builds-are-pinned-baseline"
CONTAINER_FILES = ("Dockerfile", "Dockerfile.*", "*.Dockerfile", "Containerfile")
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
_FROM = re.compile(r"^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE)
_COPY_FROM = re.compile(r"^COPY\b.*?--from=(\S+)", re.IGNORECASE)
_DEFAULT = re.compile(r"^(?:ARG|ENV)\s+([A-Za-z_]\w*)[= ](.+)$", re.IGNORECASE)
_VAR = re.compile(r"\$\{([A-Za-z_]\w*)(?::-([^}]*))?\}|\$([A-Za-z_]\w*)")
_DOWNLOAD = re.compile(r"\b(?:curl|wget)\b[^|;&]*?https?://", re.IGNORECASE)
_CHECKED = re.compile(r"\b(?:sha(?:256|384|512)sum|shasum)\b[^;&]*?\s(?:-\w*c\w*|--check)\b|\bcksum\b|\bgpg\b[^;&]*--verify")
_GIT = re.compile(r"\bgit\b(?:\s+-\S+(?:\s+[^\s-]\S*)?)*\s+(?:clone|fetch)\b")
_COMMIT = re.compile(r"\b[0-9a-f]{40}\b")
_PIP = re.compile(r"\bpip3?\s+install\b([^;&|]*)")
_INSTALLS = (
    (re.compile(r"\b(?:flutter|dart)\s+pub\s+get\b([^;&|]*)"), "--enforce-lockfile", "pub get without --enforce-lockfile"),
    (re.compile(r"\bnpm\s+(?:install|i)\b(?!\s+-g|\s+--global)([^;&|]*)"), None, "npm install, which moves the lock file: npm ci"),
    (re.compile(r"\byarn\s+install\b([^;&|]*)"), "--immutable|--frozen-lockfile", "yarn install without --immutable"),
    (re.compile(r"\bpnpm\s+(?:install|i)\b([^;&|]*)"), "--frozen-lockfile", "pnpm install without --frozen-lockfile"),
)
_PER_COMMIT = re.compile(r"rev-parse|GIT_COMMIT|_SHA\b|\bsha\b|build[_-]?id|main\.dart\.js", re.IGNORECASE)
_VERSION_FILE = re.compile(r"pubspec\.yaml|package\.json|pyproject\.toml")


def _instructions(text: str) -> Iterator[tuple[int, str]]:
    """``(first line, instruction)`` with continued lines joined and comments between them dropped."""
    start = 0
    parts: list[str] = []
    for number, raw in enumerate(text_lines(text), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        start = start if parts else number
        parts.append(line.rstrip("\\").strip())
        if not line.endswith("\\"):
            yield start, " ".join(parts)
            parts = []
    if parts:
        yield start, " ".join(parts)


def _filled(text: str, values: dict[str, str]) -> str:
    return _VAR.sub(lambda m: values.get(m.group(1) or m.group(3), m.group(2) or m.group(0)), text)


def _run_faults(run: str) -> Iterator[str]:
    if _DOWNLOAD.search(run) and not _CHECKED.search(run):
        yield "a download without a checksum in the same instruction"
    if _GIT.search(run) and not _COMMIT.search(run):
        yield "a git repository without the 40 digits of a commit"
    for pattern, wanted, what in _INSTALLS:
        if any(wanted is None or not re.search(wanted, m.group(1)) for m in pattern.finditer(run)):
            yield what
    for m in _PIP.finditer(run):
        options = m.group(1)
        pinned = re.search(r"--require-hashes|(?:^|\s)(?:-c|--constraint)\b", options)
        names = [w for w in options.split() if not w.startswith("-") and w not in (".", "pip", "wheel", "setuptools")]
        if not pinned and any("==" not in n and not _COMMIT.search(n) for n in names):
            yield "pip install without hashes, a constraints file or exact versions"


def _faults(text: str) -> Iterator[tuple[int, str]]:
    values: dict[str, str] = {}
    stages: set[str] = {"scratch"}
    for line, raw in _instructions(text):
        default = _DEFAULT.match(raw)
        if default:
            values[default.group(1)] = _filled(default.group(2).strip().strip("\"'"), values)
            continue
        text_ = _filled(raw, values)
        source = _FROM.match(text_) or _COPY_FROM.match(text_)
        if source:
            image = source.group(1)
            if image.lower() not in stages and not image.isdigit() and not _DIGEST.search(image):
                yield line, f"the image {image} without a digest (@sha256:...)"
            if source.re is _FROM and source.group(2):
                stages.add(source.group(2).lower())
        elif re.match(r"ADD\s", text_, re.IGNORECASE):
            if re.search(r"\shttps?://", text_) and "--checksum=" not in text_:
                yield line, "ADD of an address without --checksum="
        elif re.match(r"RUN\s", text_, re.IGNORECASE):
            for what in _run_faults(text_):
                yield line, what


def _wait_faults(text: str) -> Iterator[tuple[int, str]]:
    code = [line if not line.lstrip().startswith("#") else "" for line in text_lines(text)]
    if any(_PER_COMMIT.search(line) for line in code):
        return
    for number, line in enumerate(code, start=1):
        if _VERSION_FILE.search(line):
            yield number, "waits for a version that two builds in a row can share: compare the commit"
            return


def _scan(root: Path, skip: Sequence[str], use_git: Optional[bool]) -> tuple[list[Finding], ScanResult]:
    def faults_in(patterns: Sequence[str], faults: "Callable[[str], Iterable[tuple[int, str]]]") -> "tuple[list[tuple[str, list[tuple[int, str]]]], list[SourceProblem]]":
        named = ((path, relative_posix(path, root)) for path in iter_files(root, patterns, use_git=use_git))
        files = [path for path, rel in named if not (rel.startswith(tuple(skip)) or rel.endswith(".canary"))]
        return facts_of_texts(files, lambda rel, text: list(faults(text)), root)

    built, unread = faults_in(CONTAINER_FILES, _faults)
    waiting, unread_too = faults_in(("wait*.sh",), _wait_faults)
    scan = text_scan_result(root, (rel for rel, _ in built), unread + unread_too)
    findings = [Finding(rel, line, RULE, what, key=f"{RULE}::{rel}::{what}") for rel, faults in built + waiting for line, what in faults]
    return sorted(findings, key=lambda f: (f.path, f.line, f.message)), scan


def find_unpinned_container_builds(repo_root: Union[str, Path], *, skip: Sequence[str] = (), use_git: Optional[bool] = None) -> list[Finding]:
    """Everything the Dockerfiles under *repo_root* take from outside by a name that can move."""
    return _scan(Path(repo_root), skip, use_git)[0]


def assert_container_builds_are_pinned(
    repo_root: Union[str, Path],
    *,
    skip: Sequence[str] = (),
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on an unpinned input of a container build, and on fewer than *min_files* Dockerfiles."""
    findings, scan = _scan(Path(repo_root), skip, use_git)
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="name what comes from outside by its content",
    )
