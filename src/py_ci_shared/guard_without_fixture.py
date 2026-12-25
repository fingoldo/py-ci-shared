"""A ``tool/check*`` guard that no test names is a guard nothing has ever run. Opt-in ratchet over a repo's guard scripts.

A guard is a file ``tool/check*.py`` or ``tool/check*.sh`` (directly under ``tool/``). It is covered when some test
file, under ``test/`` or ``tests/`` (``*.py`` or ``*.dart``), a CI workflow (``.github/**/*.yml`` or ``*.yaml``) or a
git hook (``.githooks/*``) names it by its file name: a subprocess call, a path, a string. A guard that no test names
has no fixture that proves it still fails on bad input, so its own breakage goes unseen until the day it is needed.
The match is on the whole file name (``check_x.py`` is not matched by ``check_x.py.bak`` or ``my_check_x.py``); a name
written only in a comment still counts.

A name is a weak proof: :func:`find_guards_never_seen_failing` asks that a test file starts the guard, outside of its comments,
and expects a zero and a non-zero exit there. A guard that only calls gates of ``py_ci_shared`` is left out, they have their own
good and bad samples. It is a separate function for a repository that wants the stricter answer.

Keys are the guard's repo-relative path. Enable it explicitly (NOT in the default set)::

    [tool.py_ci_shared]
    enable = ["guard_without_fixture"]

Record the existing unnamed guards in ``tool/meta/baselines/guard_without_fixture.json`` as ``{"accepted": {path: note}}``,
each note saying why the guard has no test yet. Only a NEW unnamed guard fails. A ``*_dir`` keyword is resolved
against the repo root.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Union

from ._text_ratchet import DEFAULT_BASELINE_DIR, enforce_findings, require_text_floor, text_scan

__all__ = ["GUARD_GLOBS", "find_guards_never_seen_failing", "find_guards_without_fixture", "assert_every_guard_named_by_a_test"]

GUARD_GLOBS = ("check*.py", "check*.sh")
_TEST_ROOTS = ("test", "tests")


def _is_direct_tool_guard(rel: str) -> bool:
    parts = rel.split("/")
    return len(parts) == 2 and parts[0] == "tool"


def find_guards_without_fixture(root: Union[str, Path], *, min_files: int = 1) -> dict[str, str]:
    """``{path: description}`` for each ``tool/check*`` guard that no test file, CI workflow or git hook names.

    Raises ``CorpusError`` when fewer than *min_files* guards are found (see :func:`require_text_floor`)."""
    guard_files, guard_bad = text_scan(root, GUARD_GLOBS, under=("tool",))
    guards = [f for f in guard_files if _is_direct_tool_guard(f.rel)]
    require_text_floor("guard_without_fixture", len(guards), min_files=min_files, root=root)
    tests, bad = text_scan(root, ("*.py", "*.dart"), under=_TEST_ROOTS)
    for patterns, under in ((("*.yml", "*.yaml"), (".github",)), (("*",), (".githooks",))):
        more, more_bad = text_scan(root, patterns, under=under)
        tests += more
        bad.update(more_bad)
    found = {k: v for k, v in guard_bad.items() if _is_direct_tool_guard(k.rsplit(": ", 1)[0])}
    found.update(bad)  # an unreadable test file may be the one that names a guard: say so rather than call the guard unnamed
    for guard in guards:
        name = guard.rel.rsplit("/", 1)[1]
        named = re.compile(rf"(?<![\w.-]){re.escape(name)}(?![\w-])")
        if not any(named.search(test.text) for test in tests):
            found[guard.rel] = f"no test file, CI workflow or git hook names {name}"
    return found


_STARTS = re.compile(r"\bProcess\.(?:run|runSync|start)\b|\bsubprocess\.\w+|\brun(?:Script|Bash|Sh|Python|Guard|Tool)\w*\(")
_EXPECTS_PASS = re.compile(r"(?:exitCode|returncode|\brc)\b\s*(?:,|==|\)?\s*,)\s*(?:reason:|equals\()?\s*0\b")
_EXPECTS_FAILURE = re.compile(
    r"(?:exitCode|returncode|\brc)\b\s*(?:!=\s*0\b|==\s*[1-9]|,\s*(?:isNot\((?:0|equals\(0\)|isZero)\)|isNonZero|greaterThan\(|equals\(\s*[1-9]|[1-9]))"
)


def _only_calls_shared_gates(text: str) -> bool:
    defined = set(re.findall(r"^def (\w+)", text, re.MULTILINE)) - {"main"}
    return "py_ci_shared" in text and not defined


def find_guards_never_seen_failing(root: Union[str, Path], *, min_files: int = 1) -> dict[str, str]:
    """``{path: description}`` for each ``tool/check*`` guard that no test file both starts and expects to pass and to fail."""
    guards = [f for f in text_scan(root, GUARD_GLOBS, under=("tool",))[0] if _is_direct_tool_guard(f.rel)]
    require_text_floor("guard_without_fixture", len(guards), min_files=min_files, root=root)
    tests = [re.sub(r"(?m)^\s*(?://|#).*$", "", t.text) for t in text_scan(root, ("*.py", "*.dart"), under=_TEST_ROOTS)[0]]
    proving = [t for t in tests if _STARTS.search(t) and _EXPECTS_PASS.search(t) and _EXPECTS_FAILURE.search(t)]
    found = {}
    for guard in guards:
        name = re.compile(rf"(?<![\w.-]){re.escape(guard.rel.rsplit('/', 1)[1])}(?![\w-])")
        if not _only_calls_shared_gates(guard.text) and not any(name.search(t) for t in proving):
            found[guard.rel] = "no test starts it on a good and on a bad sample"
    return found


def assert_every_guard_named_by_a_test(repo_root: Union[str, Path], *, baseline_dir: Optional[str] = None, min_files: int = 1) -> None:
    """Fail on a ``tool/check*`` guard that no test names and the baseline does not accept (``tool/meta/baselines/guard_without_fixture.json``)."""
    enforce_findings(
        "guard_without_fixture",
        find_guards_without_fixture(repo_root, min_files=min_files),
        repo_root=repo_root,
        baseline_dir=baseline_dir or DEFAULT_BASELINE_DIR,
        label="guard_without_fixture",
        guidance="A tool/check* guard that no test names is never run against bad input. Add a test that invokes it, or accept it with a note.",
    )
