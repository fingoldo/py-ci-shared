"""Move the py-ci-shared pins of ONE consumer checkout to a ref. Dry run by default (audit 47-T8).

A consumer pins py-ci-shared in several files: a workflow ``uses:`` line, a reusable workflow's ``py-ci-shared-ref:`` input, the ``ref:`` of an
``actions/checkout`` step, the ``rev:`` of the pre-commit repository, a ``git clone --branch``, a requirements or pyproject URL, and the ``tag``,
``rev`` or ``branch`` of a uv or poetry source. Most carry a trailing ``# vX.Y.Z`` comment. A bump that moves only some of them fails later
(``pins-disagree``), so after the rewrite the reader of ``adoption_matrix`` looks at the result, and every pin it still finds at another ref is
listed and makes the exit code 1. So does a file that names py-ci-shared and is not UTF-8. ``uv.lock`` is only mentioned: uv has to write it.

Usage::

    py-ci-shared tool bump_pin v1.23.11 /path/to/consumer           # dry run: prints the diff
    py-ci-shared tool bump_pin v1.23.11 /path/to/consumer --write   # rewrites the files
    py-ci-shared tool bump_pin <release commit> /path/to/consumer --release v1.23.11   # pins the commit, the comment names the release

It never writes outside the checkout it is given: files are found under that directory, symlinks are not followed, and
only workflow, pre-commit, pyproject and requirements files are candidates.
"""

from __future__ import annotations

import argparse
import difflib
import re
import sys
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path
from typing import Optional

from ._adoption_pins import LOCK_FILES, PRECOMMIT_FILES, PYPROJECT_FILES, REQUIREMENTS_FILES, WORKFLOW_FILES, Pin, classify_ref, find_pins
from ._core.corpus import iter_files_pruned
from ._core.rewrite import FileChangedError, rewrite_file

__all__ = ["main", "rewrite"]


def _say(message: str, *, err: bool = False) -> None:
    (sys.stderr if err else sys.stdout).write(message + "\n")


#: ``fingoldo/py-ci-shared[/path][.git]@REF``, in a ``uses:`` line or a git URL. A ``$`` starts a variable or an expression, which is not a pin.
_PIN = re.compile(r"(fingoldo/py-ci-shared(?:\.git)?(?:/[\w.\-/]*)?@)(?P<ref>[^\s\"'#$]+)")
#: ``py-ci-shared-ref: REF`` on a reusable workflow's input.
_INPUT = re.compile(r"(py-ci-shared-ref:[ \t]*['\"]?)(?P<ref>[^\s\"'#$]+)")
#: ``git clone --branch REF ... fingoldo/py-ci-shared``. git takes a branch or a tag there, never a commit.
_CLONE = re.compile(r"\bgit\s+clone\b.*fingoldo/py-ci-shared\b")
_CLONE_REF = re.compile(r"((?:--branch|-b)[=\s]+['\"]?)[^\s'\"$]+")
#: A YAML key, after the dash when it is the first key of a list item, and the value behind it.
_KEY = re.compile(r"^(?P<lead>[ \t]*(?:-[ \t]+)?)(?P<key>[\w-]+):[ \t]*['\"]?(?P<value>[^\s'\"#$]*)")
_OUR_REPOSITORY = re.compile(r"(?:^|[/:])fingoldo/py-ci-shared(?:\.git)?/?$")
#: The key that says "this mapping is about py-ci-shared", and the key of the same mapping that holds the ref.
_REF_KEY_OF = {"repo": "rev", "repository": "ref"}
#: ``git = "...fingoldo/py-ci-shared"`` of a uv or poetry source, and the key beside it that holds the ref.
_SOURCE_GIT = re.compile(r"""\bgit\s*=\s*["'][^"']*fingoldo/py-ci-shared(?:\.git)?/?["']""")
_SOURCE_REF = re.compile(r"""\b(?P<key>tag|rev|branch)(?P<eq>\s*=\s*)(?P<quote>["'])[^"']*(?P=quote)""")
#: The trailing comment that names the pinned release, or a commit that an earlier bump wrote there.
_VERSION_COMMENT = re.compile(r"#[ \t]*(?:v\d+\.\d+\.\d+|[0-9a-f]{40})(?![\w.\-])")
#: What starts with a dash is an option to every git command the ref is handed to, and no branch or tag can have such a name.
_REF = re.compile(r"(?!-)[A-Za-z0-9._/\-]+")
_RELEASE = re.compile(r"v\d+\.\d+\.\d+")
_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "build", "dist", "__pycache__"})
_PIN_FILES = (*PYPROJECT_FILES, *REQUIREMENTS_FILES, *PRECOMMIT_FILES, *WORKFLOW_FILES, *LOCK_FILES)


def _rewrite_line(line: str, ref: str) -> str:
    """The pins that one line holds by itself."""
    line = _INPUT.sub(lambda m: m.group(1) + ref, _PIN.sub(lambda m: m.group(1) + ref, line))
    if classify_ref(ref) != "sha" and _CLONE.search(line):
        line = _CLONE_REF.sub(lambda m: m.group(1) + ref, line, count=1)
    return line


def _same_mapping(lines: Sequence[str], index: int) -> Iterator[tuple[int, re.Match[str]]]:
    """``(line index, key match)`` of the other keys in the YAML mapping whose key is on line *index*, nearest first in each direction."""
    here = _KEY.match(lines[index])
    if here is None:
        return
    column = len(here.group("lead"))
    for step in (1, -1):
        at = index
        first_of_item = "-" in here.group("lead")
        while not (step < 0 and first_of_item) and 0 <= at + step < len(lines):
            at += step
            text = lines[at].strip()
            if not text or text.startswith("#"):
                continue
            found = _KEY.match(lines[at])
            outside = len(lines[at]) - len(lines[at].lstrip(" \t")) < column
            first_of_item = found is not None and "-" in found.group("lead") and len(found.group("lead")) == column
            if outside and not (step < 0 and first_of_item):
                break
            if found is not None and len(found.group("lead")) == column:
                yield at, found


def _same_table(lines: Sequence[str], index: int) -> Iterator[int]:
    """The other lines of the TOML table that line *index* is in."""
    for step in (1, -1):
        at = index + step
        while 0 <= at < len(lines) and not lines[at].lstrip().startswith("["):
            yield at
            at += step


def _source_ref(ref: str) -> str:
    """The source key that can hold *ref*: ``rev`` takes anything, ``tag`` and ``branch`` only what they are named for."""
    return {"sha": "rev", "branch": "branch"}.get(classify_ref(ref), "tag")


def _rewrite_source(line: str, ref: str) -> str:
    return _SOURCE_REF.sub(lambda m: f"{'rev' if m['key'] == 'rev' else _source_ref(ref)}{m['eq']}{m['quote']}{ref}{m['quote']}", line, count=1)


def rewrite(text: str, ref: str, label: Optional[str] = None) -> str:
    """*text* with every py-ci-shared pin moved to *ref*, and the ``# vX.Y.Z`` comment beside it to *label* (default: *ref*).

    Lines that carry no pin are returned byte for byte.
    """
    old = text.splitlines(keepends=True)
    new = [_rewrite_line(line, ref) for line in old]
    for index, line in enumerate(old):
        found = _KEY.match(line)
        if found is not None and found["key"] in _REF_KEY_OF and _OUR_REPOSITORY.search(found["value"]):
            for at, other in _same_mapping(old, index):
                if other["key"] == _REF_KEY_OF[found["key"]] and other["value"]:
                    new[at] = old[at][: other.start("value")] + ref + old[at][other.end("value") :]
        elif _SOURCE_GIT.search(line):
            for at in (index,) if "{" in line else _same_table(old, index):
                new[at] = _rewrite_source(old[at], ref)
    return "".join(after if after == before else _VERSION_COMMENT.sub(f"# {label or ref}", after, count=1) for before, after in zip(old, new))


def _candidates(root: Path) -> Iterator[Path]:
    """The files under *root* that can hold a pin. Symlinks and anything under a skipped directory are not candidates."""
    for path in sorted(iter_files_pruned(root)):
        rel = path.relative_to(root)
        if path.is_symlink() or not path.is_file() or set(rel.parts[:-1]) & _SKIP_DIRS:
            continue
        if any(fnmatch(rel.as_posix() if "/" in pattern else rel.name, pattern) for pattern in _PIN_FILES):
            yield path


def _left_behind(texts: dict[str, str], ref: str) -> list[Pin]:
    """The pins that the adoption matrix reads at another ref in *texts* (file text by relative path)."""
    with tempfile.TemporaryDirectory(prefix="bump_pin_") as directory:
        for rel, text in texts.items():
            path = Path(directory, rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode("utf-8"))
        return [pin for pin in find_pins(directory, use_git=False) if pin.ref not in (None, ref)]


def _usage_problem(ref: str, checkout: str, release: Optional[str]) -> Optional[str]:
    """What is wrong with the arguments, or None."""
    if not _REF.fullmatch(ref):
        return f"refusing ref {ref!r}: only letters, digits, '.', '_', '/' and '-' are allowed, and no '-' in front"
    if release is not None and not _RELEASE.fullmatch(release):
        return f"--release takes a release tag like v1.23.11, not {release!r}"
    return None if Path(checkout).is_dir() else f"{checkout} is not a directory"


def _report_left_behind(files: "_Files", ref: str) -> int:
    """Name every pin that is still at another ref, and every file that may hold one; the exit code, 1 when something has to be changed by hand."""
    left = _left_behind(files.after, ref)
    for pin in left:
        what = "takes its ref from a variable, check where that is set" if "$" in str(pin.ref) else "was NOT moved, change it by hand"
        _say(f"bump_pin: {pin.path}:{pin.line} ({pin.target} at {pin.ref}) {what}", err=True)
    for problem in files.untouched:
        _say(f"bump_pin: {problem}: NOT moved, change it by hand", err=True)
    return 1 if files.untouched or any("$" not in str(pin.ref) for pin in left) else 0


@dataclass
class _Files:
    """What became of the files that can hold a pin."""

    after: "dict[str, str]" = field(default_factory=dict)  # the text by relative path, as it is or would be after the bump
    changed: int = 0
    locks: "list[str]" = field(default_factory=list)
    untouched: "list[str]" = field(default_factory=list)  # a file and why it was left alone although it names py-ci-shared


def _move_pins(root: Path, ref: str, release: Optional[str], write: bool) -> _Files:
    """Print the diff of every file under *root* whose pin moves to *ref*, and rewrite it with *write*."""
    files = _Files()
    for path in _candidates(root):
        rel = path.relative_to(root).as_posix()
        content = path.read_bytes()
        named = b"py-ci-shared" in content.replace(b"\0", b"")  # UTF-16 keeps the letters, with a zero byte beside each
        if path.name in LOCK_FILES:
            files.locks += [rel] if named else []
            continue
        try:
            old = content.decode("utf-8")
        except UnicodeDecodeError:
            files.untouched += [f"{rel} names py-ci-shared but is not UTF-8"] if named else []
            continue
        new = rewrite(old, ref, release)
        try:
            if write and new != old:
                rewrite_file(path, content, new.encode("utf-8"))
        except FileChangedError:
            files.untouched.append(f"{rel} was changed by another program meanwhile")
            continue
        files.after[rel] = new
        if new != old:
            files.changed += 1
            sys.stdout.writelines(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True), f"a/{rel}", f"b/{rel}"))
    return files


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``bump_pin REF CHECKOUT [--write] [--release vX.Y.Z]``: 0 when every pin is (or would be) at REF, 1 when one is left behind, 2 for a usage error."""
    parser = argparse.ArgumentParser(prog="bump_pin", description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("ref", help="the tag or commit to pin")
    parser.add_argument("checkout", help="the consumer checkout to change")
    parser.add_argument("--write", action="store_true", help="rewrite the files (default: print the diff only)")
    parser.add_argument("--release", metavar="vX.Y.Z", help="the release that the comment beside a pinned commit names")
    args = parser.parse_args(argv)
    ref, root = args.ref, Path(args.checkout)
    problem = _usage_problem(ref, args.checkout, args.release)
    if problem is not None:
        _say(f"bump_pin: {problem}", err=True)
        return 2

    files = _move_pins(root, ref, args.release, args.write)
    verb = "rewrote" if args.write else "would rewrite (dry run, nothing written)"
    _say(f"bump_pin: {verb} {files.changed} file(s) to {ref}" if files.changed else f"bump_pin: no py-ci-shared pin was moved to {ref}")
    for rel in files.locks:
        _say(f"bump_pin: {rel} pins py-ci-shared too: run `uv lock --upgrade-package py-ci-shared` after the bump")
    return _report_left_behind(files, ref)


if __name__ == "__main__":  # pragma: no cover
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
