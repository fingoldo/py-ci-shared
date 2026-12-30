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

from ._text_ratchet import DEFAULT_BASELINE_DIR, enforce_findings, require_text_floor, text_facts_scan

__all__ = ["GUARD_GLOBS", "find_guards_never_seen_failing", "find_guards_without_fixture", "assert_every_guard_named_by_a_test"]

GUARD_GLOBS = ("check*.py", "check*.sh")
_TEST_ROOTS = ("test", "tests")


def _is_direct_tool_guard(rel: str) -> bool:
    parts = rel.split("/")
    return len(parts) == 2 and parts[0] == "tool"


def find_guards_without_fixture(root: Union[str, Path], *, min_files: int = 1) -> dict[str, str]:
    """``{path: description}`` for each ``tool/check*`` guard that no test file, CI workflow or git hook names.

    Raises ``CorpusError`` when fewer than *min_files* guards are found (see :func:`require_text_floor`)."""
    guard_files, guard_bad = text_facts_scan(root, GUARD_GLOBS, _nothing, under=("tool",))
    guards = [rel for rel, _ in guard_files if _is_direct_tool_guard(rel)]
    require_text_floor("guard_without_fixture", len(guards), min_files=min_files, root=root)
    names = tuple(sorted({rel.rsplit("/", 1)[1] for rel in guards}))
    named: "set[str]" = set()
    bad: "dict[str, str]" = {}
    for patterns, under in ((("*.py", "*.dart"), _TEST_ROOTS), (("*.yml", "*.yaml"), (".github",)), (("*",), (".githooks",))):
        files, unreadable = text_facts_scan(root, patterns, lambda rel, text: _named_in(text, names), under=under)
        named.update(*(facts for _, facts in files))
        bad.update(unreadable)
    found = {k: v for k, v in guard_bad.items() if _is_direct_tool_guard(k.rsplit(": ", 1)[0])}
    found.update(bad)  # an unreadable test file may be the one that names a guard: say so rather than call the guard unnamed
    for guard in guards:
        name = guard.rsplit("/", 1)[1]
        if name not in named:
            found[guard] = f"no test file, CI workflow or git hook names {name}"
    return found


def _nothing(rel: str, text: str) -> None:
    """For files of which only the names count."""


def _named_in(text: str, names: "tuple[str, ...]") -> "tuple[str, ...]":
    """Those of *names* that *text* holds as a word of their own."""
    return tuple(name for name in names if name in text and re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", text))


def _proved_in(text: str, names: "tuple[str, ...]") -> "tuple[str, ...]":
    """Those of *names* in a test that starts something and expects it to pass and to fail."""
    code = re.sub(r"(?m)^\s*(?://|#).*$", "", text)
    return _named_in(code, names) if _STARTS.search(code) and _EXPECTS_PASS.search(code) and _EXPECTS_FAILURE.search(code) else ()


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
    facts = text_facts_scan(root, GUARD_GLOBS, lambda rel, text: _only_calls_shared_gates(text), under=("tool",))[0]
    guards = [(rel, only_shared) for rel, only_shared in facts if _is_direct_tool_guard(rel)]
    require_text_floor("guard_without_fixture", len(guards), min_files=min_files, root=root)
    names = tuple(sorted({rel.rsplit("/", 1)[1] for rel, only_shared in guards if not only_shared}))
    tests = text_facts_scan(root, ("*.py", "*.dart"), lambda rel, text: _proved_in(text, names), under=_TEST_ROOTS)[0]
    proved = {name for _, facts in tests for name in facts}
    unproved = [rel for rel, only_shared in guards if not only_shared and rel.rsplit("/", 1)[1] not in proved]
    return dict.fromkeys(unproved, "no test starts it on a good and on a bad sample")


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
