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

import yaml

from ._adoption_pins import LOCK_FILES, PRECOMMIT_FILES, PYPROJECT_FILES, REQUIREMENTS_FILES, WORKFLOW_FILES, Pin, classify_ref, find_pins
from ._core.corpus import iter_files_pruned
from ._core.rewrite import FileChangedError, rewrite_file
from ._shell_blocks import YAML_KEY, same_mapping
from .toml_compat import tomllib
from ._core.vocabulary import VCS_AND_ENVIRONMENT_DIRS
from ._core.documents import toml_of, yaml_of

__all__ = ["main", "rewrite"]


def _say(message: str, *, err: bool = False) -> None:
    (sys.stderr if err else sys.stdout).write(message + "\n")


#: A whole ref inside a line. It ends where no ref can go on, so the ``,`` of a flow mapping or the ``;`` of a shell line stays. A ``$`` starts a variable or an
#: expression, and a ref that holds one is not a pin.
_REF_HERE = r"(?P<ref>[A-Za-z0-9._/\-]*[A-Za-z0-9_/\-])(?![\w/$-]|\.[\w$])"
#: ``fingoldo/py-ci-shared[/path][.git]@REF``, in a ``uses:`` line or a git URL.
_PIN = re.compile(r"(fingoldo/py-ci-shared(?:\.git)?(?:/[\w.\-/]*)?@)" + _REF_HERE)
#: ``py-ci-shared-ref: REF`` on a reusable workflow's input.
_INPUT = re.compile(r"(py-ci-shared-ref:[ \t]*['\"]?)" + _REF_HERE)
#: ``git clone --branch REF ... fingoldo/py-ci-shared``. git takes a branch or a tag there, never a commit.
_CLONE = re.compile(r"\bgit\s+clone\b.*fingoldo/py-ci-shared\b")
_CLONE_REF = re.compile(r"((?:--branch|-b)[=\s]+['\"]?)[^\s'\"$]+")
_OUR_REPOSITORY = re.compile(r"(?:^|[/:])fingoldo/py-ci-shared(?:\.git)?/?$")
#: The key that says "this mapping is about py-ci-shared", and the key of the same mapping that holds the ref.
_REF_KEY_OF = {"repo": "rev", "repository": "ref"}
#: ``git = "...fingoldo/py-ci-shared"`` of a uv or poetry source, and the key beside it that holds the ref.
_SOURCE_GIT = re.compile(r"""\bgit\s*=\s*["'][^"']*fingoldo/py-ci-shared(?:\.git)?/?["']""")
_SOURCE_REF = re.compile(r"""\b(?P<key>tag|rev|branch)(?P<eq>\s*=\s*)(?P<quote>["'])[^"']*(?P=quote)""")
#: The key of the source that a ``git`` or a ``tag`` line belongs to, when the table spells its entries with dots: ``py-ci-shared.git = ...``.
_DOTTED = re.compile(r"""^\s*(?P<source>(?:[\w"'.\- ]+\.)?)\s*(?:git|tag|rev|branch)\s*=""")
#: The same two keys in a YAML mapping in flow style: ``{repo: https://github.com/fingoldo/py-ci-shared, rev: v1.23.9}``.
_FLOW_REPO = re.compile(r"""\b(?P<key>repo|repository):\s*["']?[^\s"',{}]*\bfingoldo/py-ci-shared(?:\.git)?/?["']?(?=\s*[,}])""")
#: The trailing comment that names the pinned release, or a commit that an earlier bump wrote there. ``pre-commit autoupdate --freeze`` puts a word before it.
_VERSION_COMMENT = re.compile(r"#[ \t]*(?P<frozen>frozen:[ \t]*)?(?:v\d+\.\d+\.\d+|[0-9a-f]{40})(?![\w.\-])")
#: What starts with a dash is an option to every git command the ref is handed to, and no branch or tag can have such a name.
_REF = re.compile(r"(?!-)[A-Za-z0-9._/\-]+")
_RELEASE = re.compile(r"v\d+\.\d+\.\d+")
_SKIP_DIRS = VCS_AND_ENVIRONMENT_DIRS | {"build", "dist"}
_PIN_FILES = (*PYPROJECT_FILES, *REQUIREMENTS_FILES, *PRECOMMIT_FILES, *WORKFLOW_FILES, *LOCK_FILES)


def _rewrite_line(line: str, ref: str) -> str:
    """The pins that one line holds by itself."""
    line = _INPUT.sub(lambda m: m.group(1) + ref, _PIN.sub(lambda m: m.group(1) + ref, line))
    if classify_ref(ref) != "sha" and _CLONE.search(line):
        line = _CLONE_REF.sub(lambda m: m.group(1) + ref, line, count=1)
    return line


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


def _source_of(line: str) -> Optional[str]:
    """The dotted key in front of ``git``, ``tag``, ``rev`` or ``branch`` on a line of a table, "" when there is none. None for every other line."""
    found = _DOTTED.match(line)
    return re.sub(r"[\s\"']", "", found["source"]) if found else None


def _braces_around(line: str, at: int) -> "tuple[int, int] | None":
    """Where the braces that enclose position *at* open and close on this line; None when one of the two is not on it."""
    ends = []
    for places, closing, opening in ((range(at - 1, -1, -1), "}", "{"), (range(at, len(line)), "{", "}")):
        depth = 0
        for place in places:
            if line[place] == closing:
                depth += 1
            elif line[place] == opening:
                depth -= 1
            if depth < 0:
                ends.append(place)
                break
    return (ends[0], ends[1]) if len(ends) == 2 else None


def _rewrite_braces(line: str, ref: str) -> str:
    """*line* with the ref moved in every ``{...}`` that names py-ci-shared as its repository: an inline table of TOML, or a flow mapping of YAML."""
    for pattern in (_SOURCE_GIT, _FLOW_REPO):
        for found in reversed(list(pattern.finditer(line))):
            braces = _braces_around(line, found.start())
            if braces is None:
                continue
            inside = line[braces[0] : braces[1]]
            if pattern is _SOURCE_GIT:
                inside = _rewrite_source(inside, ref)
            else:
                inside = re.sub(rf"(\b{_REF_KEY_OF[found['key']]}:\s*[\"']?)" + _REF_HERE, lambda m: m.group(1) + ref, inside, count=1)
            line = line[: braces[0]] + inside + line[braces[1] :]
    return line


def _new_comment(found: "re.Match[str]", ref: str, label: Optional[str]) -> str:
    """The comment that names what *ref* is. A tag is not frozen."""
    return f"# {(found['frozen'] or '') if classify_ref(ref) == 'sha' else ''}{label or ref}"


def rewrite(text: str, ref: str, label: Optional[str] = None) -> str:
    """*text* with every py-ci-shared pin moved to *ref*, and the ``# vX.Y.Z`` comment beside it to *label* (default: *ref*).

    Lines that carry no pin are returned byte for byte.
    """
    old = text.splitlines(keepends=True)
    new = [_rewrite_braces(_rewrite_line(line, ref), ref) for line in old]
    for index, line in enumerate(old):
        found = YAML_KEY.match(line)
        if found is not None and found["key"] in _REF_KEY_OF and _OUR_REPOSITORY.search(found["value"]):
            for at, other in same_mapping(old, index):
                if other["key"] == _REF_KEY_OF[found["key"]] and other["value"]:
                    new[at] = old[at][: other.start("value")] + ref + old[at][other.end("value") :]
        elif "{" not in line and _SOURCE_GIT.search(line):
            source = _source_of(line)
            for at in _same_table(old, index):
                if source is not None and _source_of(old[at]) == source:
                    new[at] = _rewrite_source(old[at], ref)
    changed = (after if after == before else _VERSION_COMMENT.sub(lambda m: _new_comment(m, ref, label), after, count=1) for before, after in zip(old, new))
    return "".join(changed)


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
    seen = {(pin.path, str(pin.ref)) for pin in left}
    entries = [f"{rel} has py-ci-shared at {at} in a spelling this tool does not change" for rel, at in files.unmoved if (rel, at) not in seen]
    for problem in files.untouched + entries:
        _say(f"bump_pin: {problem}: NOT moved, change it by hand", err=True)
    return 1 if files.untouched or entries or any("$" not in str(pin.ref) for pin in left) else 0


@dataclass
class _Files:
    """What became of the files that can hold a pin."""

    after: "dict[str, str]" = field(default_factory=dict)  # the text by relative path, as it is or would be after the bump
    changed: int = 0
    locks: "list[str]" = field(default_factory=list)
    untouched: "list[str]" = field(default_factory=list)  # a file and why it was left alone although it names py-ci-shared
    unmoved: "list[tuple[str, str]]" = field(default_factory=list)  # a pre-commit file and the other ref at which it still has our repository


def _parses(rel: str, text: str) -> bool:
    """Whether *text* is still a file of its kind. Of a file that is neither YAML nor TOML nobody can say, so the answer is yes."""
    try:
        if rel.endswith((".yml", ".yaml")):
            yaml.compose(text, Loader=yaml.SafeLoader)
        elif rel.endswith(".toml"):
            toml_of(text)
    except (yaml.YAMLError, tomllib.TOMLDecodeError):  # best-effort: False is the answer
        return False
    return True


def _entries_at_another_ref(text: str, ref: str) -> list[str]:
    """The refs other than *ref* at which a pre-commit file has our repository, in whatever way YAML spells the entry."""
    try:
        data = yaml_of(text)
    except yaml.YAMLError:  # best-effort: pre-commit does not run with such a file either
        return []
    repos = data.get("repos") if isinstance(data, dict) else None
    ours = [repo for repo in repos or [] if isinstance(repo, dict) and _OUR_REPOSITORY.search(str(repo.get("repo")))] if isinstance(repos, list) else []
    return [str(repo.get("rev")) for repo in ours if str(repo.get("rev")) != ref]


def _text_to_move(name: str, rel: str, content: bytes, files: _Files) -> Optional[str]:
    """The text of a file whose pin can be moved; None for a lock file and for what is not UTF-8, which *files* records when it names the package."""
    named = b"py-ci-shared" in content.replace(b"\0", b"")  # UTF-16 keeps the letters, with a zero byte beside each
    if name in LOCK_FILES:
        files.locks += [rel] if named else []
        return None
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        files.untouched += [f"{rel} names py-ci-shared but is not UTF-8"] if named else []
        return None


def _move_pins(root: Path, ref: str, release: Optional[str], write: bool) -> _Files:
    """Print the diff of every file under *root* whose pin moves to *ref*, and rewrite it with *write*."""
    files = _Files()
    for path in _candidates(root):
        rel = path.relative_to(root).as_posix()
        try:
            content = path.read_bytes()
        except OSError as exc:
            files.untouched.append(f"{rel} cannot be read ({exc.strerror or exc})")
            continue
        old = _text_to_move(path.name, rel, content, files)
        if old is None:
            continue
        new = rewrite(old, ref, release)
        if new != old and _parses(rel, old) and not _parses(rel, new):
            files.untouched.append(f"{rel} would not be readable any more")
            continue
        try:
            if write and new != old:
                rewrite_file(path, content, new.encode("utf-8"))
        except FileChangedError:
            files.untouched.append(f"{rel} was changed by another program meanwhile")
            continue
        except OSError as exc:
            files.untouched.append(f"{rel} cannot be written ({exc.strerror or exc})")
            continue
        files.after[rel] = new
        if path.name in PRECOMMIT_FILES:
            files.unmoved += [(rel, at) for at in _entries_at_another_ref(new, ref)]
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
