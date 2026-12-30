"""Shared check: every declared test partition is actually selected by some runner.

``ci_test_dir_reachability`` answers this for pytest directories. The same failure has three other
shapes, all found for real in the 2026-09-02 glossum audit round, and all of them read as coverage:

* **Tag partitions** (``dart_test.yaml`` tags, pytest markers). A tag every runner passes
  ``--exclude-tags`` for and no runner ever passes ``--tags`` for is a suite that never runs
  anywhere. glossum P04-13 / flutter_app_core C03-16: a ``benchmark`` tag excluded by the hook and
  by CI, included by nothing, so the benchmark suite had not executed in months.
* **Named projects** (Playwright ``projects[].name``, tox envs). glossum P04-10: four of the seven
  Playwright projects were never named by any ``--project=`` in any workflow, so the mobile and
  webkit viewports were declared and never exercised.
* **Standalone scripts** next to the suites (``e2e/*.mjs``, ``tool/*.py`` diagnostics) referenced by
  no workflow, hook or document. glossum P04-17: nine such scripts, several written for an incident
  and never run again, with nothing telling the next reader they exist or how to invoke them.

Plus the blunt one: a permanent top-level ``test.skip(``/``describe.skip(`` in a spec file.

Each rule is a set difference over regex hits, with an allowlist that requires a reason. Deliberately
dependency-free and language-agnostic: the "declared here, selected nowhere" shape is identical for
Dart tags, pytest markers, Playwright projects and tox environments.

Usage::

    from py_ci_shared.test_partition_reachability import assert_partitions_reachable

    def test_every_declared_partition_runs_somewhere():
        assert_partitions_reachable(
            runner_texts=[*(REPO / ".github" / "workflows").glob("*.yml"), REPO / ".githooks" / "pre-push"],
            declared_tags=REPO / "dart_test.yaml",
            playwright_config=REPO / "e2e" / "playwright.config.ts",
            script_dirs=[REPO / "e2e"],
            script_index=REPO / "e2e" / "SCRIPTS.md",
        )
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from ._core import DEFAULT_EXCLUDE, SourceError, SourceParseError, iter_files, read_source
from ._core.documents import yaml_of

__all__ = [
    "assert_partitions_reachable",
    "declared_tags",
    "find_permanent_skips",
    "find_unreachable_tags",
    "find_unreferenced_scripts",
    "find_unstarted_browser_suites",
    "find_unselected_projects",
]

# `name:` sits inside an object literal on the same line as the brace in most configs, so this
# is deliberately not anchored to the line start.
_PW_PROJECT_NAME_RE = re.compile(r"\bname:\s*['\"]([^'\"]+)['\"]")
# An unquoted value ends at whitespace, a quote or a shell metacharacter: in `(cd e2e && npx playwright test
# --project=chromium-desktop)` the `)` closes the subshell and is not part of the project name. A quoted value is
# read whole, spaces included.
_FLAG_VALUE = r"(?:=|\s+)(?:\"([^\"]*)\"|'([^']*)'|([^\s'\"();|&<>`]+))"
_INCLUDE_TAG_RE = re.compile(r"(?<![\w-])--tags" + _FLAG_VALUE)
_EXCLUDE_TAG_RE = re.compile(r"(?<![\w-])--exclude-tags" + _FLAG_VALUE)
# `-t` / `-x` are dart test's short spellings; they are read only on a `dart test` / `flutter test` line, since other
# tools use the same letters for unrelated things (`docker build -t`).
_SHORT_INCLUDE_RE = re.compile(r"(?<![\w-])-t" + _FLAG_VALUE)
_SHORT_EXCLUDE_RE = re.compile(r"(?<![\w-])-x" + _FLAG_VALUE)
_DART_TEST_LINE_RE = re.compile(r"\b(?:dart|flutter)\s+test\b")
_PROJECT_SELECT_RE = re.compile(r"(?<![\w-])--project" + _FLAG_VALUE)
_PLAYWRIGHT_TEST_RE = re.compile(r"\bplaywright\s+test\b")
# A disabled test or suite: `test.skip('name', ...)`, `test.describe.skip(...)`, `test.fixme('name', ...)`, `xit(...)`,
# `xdescribe(...)`, `xtest(...)`. `test.skip(cond, 'reason')` inside a test is a platform guard - Chromium-only CDP,
# a browser without service workers - and flagging those buries the real ones, so the first argument must be a title.
_SKIP_RE = re.compile(r"^\s*(?:(?:test|describe|it)(?:\.describe)?(?:\.serial|\.parallel)?\.(?:skip|fixme)|xit|xdescribe|xtest|xcontext)\(\s*['\"`]")
_SCRIPT_SUFFIXES = (".mjs", ".js", ".ts", ".py", ".sh")


def _flag_values(pattern: "re.Pattern[str]", text: str) -> set[str]:
    """Every tag named by *pattern*'s flag, split on anything that is not part of a tag name (``a,b``, ``a || b``)."""
    out: set[str] = set()
    for groups in pattern.findall(text):
        value = next((g for g in groups if g), "")
        out.update(t for t in re.split(r"[^\w-]+", value) if t)
    return out


def _logical_lines(text: str) -> list[str]:
    """Lines with shell continuations joined and ``#`` comment lines dropped: a flag on a continuation line belongs
    to the command above it, and a commented-out command runs nothing."""
    joined = re.sub(r"\\[ \t]*\r?\n", " ", text)
    return [line for line in joined.splitlines() if not line.lstrip().startswith("#")]


def _read_one(path: Path, allow_unparsed: bool) -> str:
    """The file's text; an unreadable file is an error, unless *allow_unparsed* skips it."""
    try:
        return read_source(path)
    except SourceError:
        if allow_unparsed:
            return ""
        raise


def _read(paths: Iterable[Path], allow_unparsed: bool = False) -> str:
    out: list[str] = []
    for p in paths:
        if p.is_file():
            out.append(_read_one(p, allow_unparsed))
        elif p.is_dir():
            out.extend(_read_one(child, allow_unparsed) for child in iter_files(p, ("*",)) if child.suffix in {".yml", ".yaml", ".sh", ".md", ""})
        else:
            raise FileNotFoundError(f"runner path does not exist: {p}")
    return "\n".join(out)


def declared_tags(declared_tags_file: Path) -> list[str]:
    """Tag names under the top-level ``tags:`` map of a ``dart_test.yaml``, at any indentation (parsed as YAML)."""
    import yaml

    try:
        data = yaml_of(read_source(declared_tags_file)) or {}
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        raise SourceParseError(declared_tags_file, f"not valid YAML: {exc}", mark.line + 1 if mark is not None else None) from exc
    tags = data.get("tags") if isinstance(data, dict) else None
    if tags is None:
        return []
    if isinstance(tags, dict):
        return [str(t) for t in tags]
    if isinstance(tags, list):
        return [str(t) for t in tags]
    raise ValueError(f"{declared_tags_file}: `tags` is neither a map nor a list")


def find_unreachable_tags(declared_tags_file: Path, runner_text: str) -> list[str]:
    """Return every tag declared in a ``dart_test.yaml``-shaped ``tags:`` map that no runner
    selects, and that at least one runner excludes. A missing file raises ``FileNotFoundError``."""
    if not declared_tags_file.is_file():
        raise FileNotFoundError(f"declared tags file does not exist: {declared_tags_file}")
    declared = declared_tags(declared_tags_file)
    lines = _logical_lines(runner_text)
    text = "\n".join(lines)
    dart_lines = "\n".join(line for line in lines if _DART_TEST_LINE_RE.search(line))
    included = _flag_values(_INCLUDE_TAG_RE, text) | _flag_values(_SHORT_INCLUDE_RE, dart_lines)
    excluded = _flag_values(_EXCLUDE_TAG_RE, text) | _flag_values(_SHORT_EXCLUDE_RE, dart_lines)
    return [t for t in declared if t not in included and t in excluded]


def find_unselected_projects(playwright_config: Path, runner_text: str) -> list[str]:
    """Return every Playwright project name that no runner selects with ``--project``.

    A config whose projects are all selected implicitly (no ``--project`` anywhere) is fine: that
    means every project runs. The failure this catches is a runner that names *some* projects, so
    the unnamed ones silently never run. A ``playwright test`` invocation with no ``--project`` (continuations
    joined, comments ignored) runs them all. A missing config raises ``FileNotFoundError``.
    """
    if not playwright_config.is_file():
        raise FileNotFoundError(f"playwright config does not exist: {playwright_config}")
    names = _PW_PROJECT_NAME_RE.findall(read_source(playwright_config))
    lines = _logical_lines(runner_text)
    selected = _flag_values_exact(_PROJECT_SELECT_RE, "\n".join(lines))
    if not selected or any(_PLAYWRIGHT_TEST_RE.search(line) and not _PROJECT_SELECT_RE.search(line) for line in lines):
        return []
    return [n for n in names if n not in selected]


def _flag_values_exact(pattern: "re.Pattern[str]", text: str) -> set[str]:
    return {next((g for g in groups if g), "") for groups in pattern.findall(text)} - {""}


def _referenced(name: str, reference_text: str) -> bool:
    return re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])", reference_text) is not None


def find_unreferenced_scripts(
    script_dirs: Sequence[Path],
    reference_text: str,
    *,
    skip_dir_names: Sequence[str] = ("tests", "node_modules", "test-results", "playwright-report"),
    skip_name_patterns: Sequence[str] = (".config.", ".test.", ".spec."),
) -> list[str]:
    """Return every standalone script under ``script_dirs`` whose file name appears, as a whole name, in no
    workflow, hook or index document (``prerun.py`` does not reference ``run.py``). *skip_dir_names* are matched
    below each script dir only, never against the directories above it. A missing dir raises ``FileNotFoundError``."""
    out: list[str] = []
    for d in script_dirs:
        if not d.is_dir():
            raise FileNotFoundError(f"script dir does not exist: {d}")
        for path in iter_files(d, ("*",), exclude=DEFAULT_EXCLUDE):
            if path.suffix not in _SCRIPT_SUFFIXES:
                continue
            if any(part in skip_dir_names for part in path.relative_to(d).parts[:-1]):
                continue
            # A config or a test file is not a standalone script somebody has to remember to run.
            if any(marker in path.name for marker in skip_name_patterns):
                continue
            if not _referenced(path.name, reference_text):
                out.append(path.relative_to(d.parent).as_posix())
    return out


def find_permanent_skips(spec_dirs: Sequence[Path], *, allow_unparsed: bool = False) -> list[str]:
    """Return every disabled test or suite in a spec file: ``test.skip('title'``, ``test.describe.skip(``,
    ``test.fixme('title'``, ``xit(``, ``xdescribe(``, ``xtest(``. A missing dir raises ``FileNotFoundError``."""
    out: list[str] = []
    for d in spec_dirs:
        if not d.is_dir():
            raise FileNotFoundError(f"spec dir does not exist: {d}")
        for path in iter_files(d, ("*.spec.*",)):
            text = _read_one(path, allow_unparsed)
            for i, line in enumerate(text.splitlines(), start=1):
                if _SKIP_RE.match(line):
                    out.append(f"{path.name}:{i}: {line.strip()[:80]}")
    return out


def _fail_on_empty_runner_text(runner_texts: Sequence[Path], runner_text: str) -> None:
    """A workflows directory with no workflow in it selects nothing, and every tag/project would then be judged against
    an empty text: the excluded-and-never-included rule cannot fire, so it would read as a pass."""
    import pytest

    if runner_texts and not runner_text.strip():
        pytest.fail(f"the runner path(s) {[str(p) for p in runner_texts]} hold no runner text, so nothing was checked against them")


def _unreachable_tags_or_fail(declared_tags: Path, runner_text: str) -> list[str]:
    import pytest

    try:
        return find_unreachable_tags(declared_tags, runner_text)
    except SourceError as exc:
        pytest.fail(f"cannot read the declared tags: {exc}")
        raise  # unreachable: pytest.fail raises


def _excused(name: str, allowed: dict[str, str], used: set[str]) -> bool:
    if name in allowed:
        used.add(name)
        return True
    return False


def _unreachable_problems(
    runner_text: str,
    reference_text: str,
    *,
    declared_tags: "Path | None",
    playwright_config: "Path | None",
    script_dirs: Sequence[Path],
    spec_dirs: Sequence[Path],
    allowed: dict[str, str],
    used: set[str],
    allow_unparsed: bool = False,
) -> list[str]:
    """Tags, projects, scripts and skipped specs that nothing selects or references, minus the excused ones."""
    problems: list[str] = []
    if declared_tags is not None:
        for tag in _unreachable_tags_or_fail(declared_tags, runner_text):
            if _excused(tag, allowed, used):
                continue
            problems.append(f"test tag {tag!r} is excluded by a runner and selected by none - the suite it " f"labels runs nowhere.")
    if playwright_config is not None:
        for name in find_unselected_projects(playwright_config, runner_text):
            if _excused(name, allowed, used):
                continue
            problems.append(
                f"Playwright project {name!r} is declared but no runner passes --project for it, "
                f"while other projects are named explicitly - this viewport/engine never runs."
            )
    for script in find_unreferenced_scripts(list(script_dirs), reference_text):
        if _excused(Path(script).name, allowed, used):
            continue
        problems.append(
            f"{script} is referenced by no workflow, hook or index document - nobody knows it "
            f"exists or how to invoke it. Add it to the script index, or delete it."
        )
    problems.extend(
        f"{skip} - a permanently skipped spec reads as a passing suite." for skip in find_permanent_skips(list(spec_dirs), allow_unparsed=allow_unparsed)
    )
    return problems


def find_unstarted_browser_suites(repo_root: Path, runner_texts: Sequence[Path], *, declared: "Mapping[str, str] | None" = None) -> list[str]:
    """Every folder with a ``playwright.config.*`` that no runner starts, by ``playwright test`` or by an npm script that contains it.

    *runner_texts* are the hooks, scripts and workflows. *declared* maps a folder to the reason it is started by hand only."""
    text = "\n".join(_logical_lines(_read(runner_texts)))
    problems = []
    for config in iter_files(repo_root, ("playwright.config.*",)):
        folder = config.parent.relative_to(repo_root).as_posix()
        package = config.parent / "package.json"
        scripts = json.loads(read_source(package)).get("scripts", {}) if package.is_file() else {}
        names = [name for name, command in scripts.items() if _PLAYWRIGHT_TEST_RE.search(str(command))]
        started = _PLAYWRIGHT_TEST_RE.search(text) or any(
            re.search(rf"\bnpm\s+(?:run\s+|run-script\s+)?(?:[^\n]*\s)?{re.escape(n)}(?![\w:-])", text) for n in names
        )
        if not started and not (declared or {}).get(folder, "").strip():
            problems.append(f"{folder}: no hook, script or workflow starts its browser suite")
    return problems


def assert_partitions_reachable(
    *,
    runner_texts: Sequence[Path],
    declared_tags: "Path | None" = None,
    playwright_config: "Path | None" = None,
    script_dirs: Sequence[Path] = (),
    script_index: "Path | None" = None,
    spec_dirs: Sequence[Path] = (),
    allowed: "Mapping[str, str] | None" = None,
    allow_unparsed: bool = False,
    min_files: int = 0,
) -> None:
    """Fail when a declared tag, project, script or skipped spec is never selected or referenced.

    ``allow_unparsed=False`` (the default) fails on any runner, index or spec file that cannot be read.
    ``True`` skips such a file, so it is not checked, and says nothing about it.

    ``allowed`` maps a tag / project / script name to the REASON it is deliberately unreachable; an empty reason,
    and an entry that no longer excuses anything, fail too. Every path given must exist: a typo'd path is a
    finding, never a clean pass.
    """
    import pytest

    allowed = dict(allowed or {})
    missing = [
        str(p)
        for p in [*runner_texts, *(x for x in (declared_tags, playwright_config, script_index) if x is not None), *script_dirs, *spec_dirs]
        if not p.exists()
    ]
    if missing:
        pytest.fail("path(s) given to assert_partitions_reachable do not exist, so nothing was checked against them:\n  " + "\n  ".join(missing))
    try:
        runner_text = _read(runner_texts, allow_unparsed)
        if len(runner_texts) < min_files:
            pytest.fail(f"only {len(runner_texts)} runner path(s); expected at least {min_files} -- the check is reading nothing")
        reference_text = runner_text + ("\n" + read_source(script_index) if script_index is not None else "")
    except SourceError as exc:
        pytest.fail(f"cannot read a runner or index file: {exc}")
    _fail_on_empty_runner_text(runner_texts, runner_text)
    used: set[str] = set()
    try:
        problems = _unreachable_problems(
            runner_text,
            reference_text,
            declared_tags=declared_tags,
            playwright_config=playwright_config,
            script_dirs=script_dirs,
            spec_dirs=spec_dirs,
            allowed=allowed,
            used=used,
            allow_unparsed=allow_unparsed,
        )
    except SourceError as exc:
        pytest.fail(f"cannot read a spec file: {exc}")
    problems.extend(
        f"allowed entry {name!r} has no reason; say why it is deliberately unreachable"
        for name, reason in sorted(allowed.items())
        if not str(reason or "").strip()
    )
    problems.extend(f"allowed entry {name!r} no longer excuses anything - remove it" for name in sorted(set(allowed) - used))

    if problems:
        pytest.fail(f"{len(problems)} unreachable test partition(s):\n  " + "\n  ".join(problems))
