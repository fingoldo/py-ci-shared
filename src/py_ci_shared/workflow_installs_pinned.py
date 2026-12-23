"""A CI step that clones or pip-installs a first-party repo from git must pin a commit.

A floating ``git clone`` or ``pip install "x @ git+https://..."`` means the same workflow gets different dependency code
on different runs (mlframe X_CICD_DEPENDENCIES-1: sixteen pyutilz pins named two commits across nine workflows).

Rules, per workflow file under the given directory:

* ``git clone <url>`` inside a ``run:`` block needs, somewhere in that same block, a ``checkout`` (``switch``, ``reset``, ``fetch``) of a 40-hex SHA or
  of a ``${VAR}`` or ``${{ ... }}`` reference. A multi-line block is read as one block, and a command counts in every way a shell reads it:
  with options (``git -c http.extraheader=... clone``, ``checkout -q``), in quotes, over several lines.
* ``git+https://...`` (also ``http``, ``ssh`` and ``git``) in a line needs ``@<40-hex>`` or such a reference after the repository path.
  ``git+file://`` names a local folder and is left alone.

A line accepted on purpose carries ``# unpinned-ok: <reason>``. A marker with no reason is a finding.

Usage::

    from py_ci_shared.workflow_installs_pinned import assert_workflow_installs_pinned

    def test_workflows_install_pinned_git_deps():
        assert_workflow_installs_pinned(".github/workflows")
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Union

from ._core import EmptyScanError, Finding
from ._core.markers import marker_hint, marker_reason
from ._core.paths import display_root
from ._shell_blocks import block_body, git_calls, shell_commands, unquoted

__all__ = ["MARKER", "RULE", "assert_workflow_installs_pinned", "find_workflow_installs_pinned"]

RULE = "workflow-installs-pinned"
MARKER = "unpinned-ok"

#: A YAML key with its value, or a list item without a key; any value can be a command: ``run: cmd``, ``install-command: |``.
_KEY = re.compile(r"^\s*(?!\s|#)(?:-\s+)*(?:(?P<name>[\w-]+):(?:\s+(?P<value>.*))?|(?<=-\s)(?P<item>.*))$")
_BLOCK_START = re.compile(r"[|>][-+0-9]*(?:\s+#.*)?")
_REFERENCE = r"[0-9a-f]{40}\b|\$(?:\{\{|\{?[A-Za-z_])"
_PINNED_WORD = re.compile(_REFERENCE)
_GIT_URL = re.compile(r"git\+((?:https?|ssh|git)://)([^\s\"'/]+)(/[^\s\"']*)?")
_PINNED_PATH = re.compile(f"@(?:{_REFERENCE})")
_EXPRESSION = re.compile(r"\$\{\{.*?\}\}")
_GOES_TO_A_COMMIT = frozenset({"checkout", "switch", "reset", "fetch"})


def _scripts(lines: list[str]) -> Iterator[tuple[int, list[str], bool]]:
    """``(0-based first line, script, whether YAML folds its lines into one)`` for the value of every key and list item; a plain value may go on over
    deeper lines."""
    at = 0
    while at < len(lines):
        key = _KEY.match(lines[at])
        value = (key["value"] or key["item"] or "").strip() if key else ""
        if key is None or not value:
            at += 1
            continue
        first, body = block_body(lines, at, key.start("name") if key["name"] else key.start("item"))
        if _BLOCK_START.fullmatch(value):
            yield first, body, value[0] == ">"
        else:
            yield at, [unquoted(value), *body], True
        at = first + len(body)


def _goes_to_a_commit(words: list[str]) -> bool:
    """Whether the command brings a clone to a commit or to a reference that names one."""
    for subcommand, args in git_calls(words):
        named = args[: args.index("--")] if "--" in args else args
        if subcommand in _GOES_TO_A_COMMIT and any(_PINNED_WORD.match(arg) for arg in named):
            return True
        if subcommand == "clone" and any(arg.startswith("--revision=") and _PINNED_WORD.match(arg.partition("=")[2]) for arg in named):
            return True
    return False


def _unpinned_clones(lines: list[str]) -> Iterator[tuple[int, str]]:
    for first, script, folded in _scripts(lines):
        commands = shell_commands(script)
        evidence = commands + shell_commands([" ".join(line.strip() for line in script)]) if folded else commands
        if any(_goes_to_a_commit(words) for _, words in evidence):
            continue
        for at, words in commands:
            if any(subcommand == "clone" for subcommand, _ in git_calls(words)):
                yield first + at, "`git clone` with no `checkout` of a 40-hex SHA or ${VAR} in the same run block"


def _unpinned_urls(lines: list[str]) -> Iterator[tuple[int, str]]:
    for at, line in enumerate(lines):
        if line.lstrip().startswith("#"):
            continue
        for scheme, host, path in _GIT_URL.findall(_EXPRESSION.sub(lambda expression: expression[0].replace(" ", ""), line)):
            if not _PINNED_PATH.search(path):
                shown = f"git+{scheme}{host.rpartition('@')[2]}{path.partition('@')[0]}"  # without a user part, which may hold a token
                yield at, f"`{shown}` installs from git with no pinned commit after the repository path"


def _check_file(path: Path, label: str) -> list[Finding]:
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    problems: dict[int, str] = {}
    for at, problem in (*_unpinned_clones(lines), *_unpinned_urls(lines)):
        problems.setdefault(at, problem)
    out: list[Finding] = []
    for at, problem in problems.items():
        reason = marker_reason(lines, MARKER, at + 1)
        if not reason:
            out.append(Finding(label, at + 1, RULE, f"{problem}; pin a commit{marker_hint(MARKER, reason)}"))
    return out


def find_workflow_installs_pinned(workflows_dir: Union[str, Path], *, min_files: int = 1) -> list[Finding]:
    """Every unpinned first-party git clone or install in the workflow files of *workflows_dir*, sorted by file and line.

    Raises ``EmptyScanError`` when fewer than *min_files* workflow files exist: an empty directory is a wrong path, not a pass."""
    root = Path(workflows_dir)
    files = sorted(p for p in root.glob("*.y*ml") if p.is_file())
    if len(files) < min_files:
        raise EmptyScanError(f"workflow_installs_pinned: found {len(files)} workflow file(s) under {display_root(root)}, need {min_files}")
    out: list[Finding] = []
    for path in files:
        out.extend(_check_file(path, path.name))
    return sorted(out, key=lambda f: (f.path, f.line))


def assert_workflow_installs_pinned(workflows_dir: Union[str, Path], *, min_files: int = 1) -> None:
    """Fail on any unpinned first-party git clone or install in a workflow."""
    found = find_workflow_installs_pinned(workflows_dir, min_files=min_files)
    if found:
        raise AssertionError(f"{len(found)} {RULE} finding(s):\n  " + "\n  ".join(f.render() for f in found))
