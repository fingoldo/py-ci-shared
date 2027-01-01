"""Put a consumer's heavy pre-push hooks behind the host gate lock. Dry run by default.

WHY. Several sessions on one machine run the pre-push hooks of different repositories at the same time, and a hook that starts mypy or a pytest
run reserves commit for its whole address space. A dozen of them used up the Windows commit limit and killed unrelated processes. The lock
(the standalone ``host_gate_lock`` package, installed once per machine) runs one heavy gate at a time on the host; this tool is how a repository joins it without every checkout
hand-editing its ``.pre-commit-config.yaml``.

WHAT. For each hook that runs at the ``pre-push`` stage and whose command is heavy (pytest, mypy, ``py_ci_shared.mypy_gate``, tox, nox,
pyright, ``py-ci-shared run-all``, or a command containing an ``--also`` substring), the ``entry:`` becomes
``python -m host_gate_lock --label <hook id> --min-headroom-gib N -- <the old entry>``. Comments, line endings and every other line are kept
byte for byte. Hooks already behind the lock and non-heavy hooks are left alone. A heavy hook the tool cannot rewrite is reported and left for a hand
edit: a quoted or literal-block entry (its shell meaning would change), and a hook that also runs at a commit stage, where a wait for the lock would hold
git's index lock (no ``stages`` at all means every stage).

A repository whose config never mentions ``py_ci_shared`` is skipped as a whole: it is not one of ours, and a wrapped hook on a machine without
the ``host-gate-lock`` package cannot start, which is a gate that fails closed on every push.

Usage::

    python -m py_ci_shared.wrap_prepush_hooks /path/to/consumer            # dry run: prints the diff
    python -m py_ci_shared.wrap_prepush_hooks /path/to/consumer --write
    python -m py_ci_shared.wrap_prepush_hooks /path/to/consumer --also run_tests_locked.py
"""

from __future__ import annotations

import argparse
import difflib
import re
import shlex
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import yaml

from ._core.rewrite import rewrite_file
from ._core.documents import yaml_of
from .gate_integrity import _program_tokens, _split
from .install_safe_hook import OLD_STAGES, hook_types_in_use

__all__ = ["HEAVY_PROGRAMS", "Wrapped", "assert_pre_push_hooks_under_lock", "find_unwrapped", "main", "wrap_text"]

HEAVY_PROGRAMS = frozenset({"pytest", "mypy", "py_ci_shared.mypy_gate", "tox", "nox", "pyright"})
_LOCK = "python -m host_gate_lock"
_LINE_LIMIT = 140
#: Stages that git runs while it holds ``.git/index.lock``: a hook that waits there blocks every other git command in the clone.
_COMMIT_STAGES = frozenset({"pre-commit", "pre-merge-commit", "prepare-commit-msg", "commit-msg"})
_INDENTED_LINE = re.compile(r"^([ \t]+)\S", re.MULTILINE)


@dataclass
class Wrapped:
    """What happened to the hooks of one config: those now behind the lock, and those that needed a human."""

    done: list[str]
    skipped: list[str]


def _is_heavy(command: str, also: Sequence[str]) -> bool:
    flat = " ".join(command.split())
    if any(token and token in flat for token in also):
        return True
    tokens = _program_tokens(_split(flat))
    if not tokens:
        return False
    return tokens[0] in HEAVY_PROGRAMS or (tokens[0] == "py-ci-shared" and "run-all" in tokens[1:])


def _pair(node: Optional[yaml.Node], name: str) -> Optional[tuple[yaml.Node, yaml.Node]]:
    """The key and value nodes of *name* in a mapping node."""
    if not isinstance(node, yaml.MappingNode):
        return None
    return next(((key, value) for key, value in node.value if key.value == name), None)


def _items(node: Optional[yaml.Node], name: str) -> list[yaml.Node]:
    """The items of the sequence under *name*, whichever way YAML spells it (``[a, b]`` on one line or several, or ``- a`` lines)."""
    pair = _pair(node, name)
    return list(pair[1].value) if pair is not None and isinstance(pair[1], yaml.SequenceNode) else []


def _stages(node: Optional[yaml.Node], name: str) -> list[str]:
    return [OLD_STAGES.get(str(item.value), str(item.value)) for item in _items(node, name)]


def _hooks(root: Optional[yaml.Node]) -> Iterator[yaml.Node]:
    for repo in _items(root, "repos"):
        yield from _items(repo, "hooks")


def _why_not_wrapped(stages: list[str]) -> Optional[str]:
    """Why a heavy hook with these stages must not wait for the lock, or None."""
    if stages and not _COMMIT_STAGES.intersection(stages):
        return None
    where = "it names no stages, so it runs at commit too" if not stages else f"it also runs at {', '.join(s for s in stages if s in _COMMIT_STAGES)}"
    return f"{where}, where waiting for the lock would hold git's index lock; give it `stages: [pre-push]`"


def _wrapper(hook_id: str, min_headroom_gib: float) -> str:
    return f"{_LOCK} --label {shlex.quote(hook_id)} --min-headroom-gib {min_headroom_gib:g} --"


def _one_line(command: str) -> str:
    """*command* with its line breaks folded, and every other space as it is: two of them inside quotes are part of an argument."""
    return re.sub(r"[ \t]*\r?\n\s*", " ", command).strip()


def _folded(command: str, width: int) -> list[str]:
    """*command* cut into lines for a folded block. It is cut only at single spaces, since those are what the block puts back."""
    lines: list[str] = []
    for word in re.split(r"(?<![ \t]) (?![ \t])", command):
        if lines and len(lines[-1]) + 1 + len(word) <= width:
            lines[-1] += f" {word}"
        else:
            lines.append(word)
    return lines


def _edit(text: str, key: yaml.Node, entry: yaml.ScalarNode, wrapper: str, flow: bool) -> Optional[tuple[int, int, str]]:
    """``(start, end, new text)`` in *text* that puts *wrapper* before the entry's command, or None when its form cannot be wrapped safely. *flow* says that the
    hook is written in braces, where no block can stand."""
    after_key = text.index(":", key.end_mark.index) + 1
    if text[after_key:].lstrip(" \t")[:1] in ("&", "*", "!") or entry.style in ("'", '"', "|"):
        return None
    line_end = text.find("\n", entry.end_mark.index)
    line_end = len(text) if line_end < 0 else line_end
    if entry.style == ">":
        body = text.index("\n", entry.start_mark.index) + 1
        newline = "\r\n" if text[body - 2] == "\r" else "\n"
        pad = _INDENTED_LINE.search(text, body)
        return (body, body, f"{pad.group(1)}{wrapper}{newline}") if pad else None
    command = _one_line(text[entry.start_mark.index : entry.end_mark.index])  # a plain entry may go on over several lines, and all of them are the command
    tail = text[entry.end_mark.index : line_end]  # a trailing comment, and the CR of a CRLF line
    if flow or key.start_mark.column + len(f"entry: {wrapper} {command}{tail.rstrip()}") <= _LINE_LIMIT:
        return after_key, line_end, f" {wrapper} {command}{tail}"
    carriage = "\r" if tail.endswith("\r") else ""
    pad_text = " " * (key.start_mark.column + 2)
    parts = _folded(command, _LINE_LIMIT - len(pad_text))
    lines = [f" >-{tail.rstrip()}", f"{pad_text}{wrapper}", *[f"{pad_text}{part}" for part in parts]]
    return after_key, line_end, f"{carriage}\n".join(lines) + carriage


def _hook_data(config: Any) -> list[dict[str, Any]]:
    """The hooks of a parsed configuration, in the order of :func:`_hooks`."""
    repos = config.get("repos") if isinstance(config, dict) else None
    lists = [repo.get("hooks") for repo in repos if isinstance(repo, dict)] if isinstance(repos, list) else []
    return [hook for hooks in lists if isinstance(hooks, list) for hook in hooks]


def _only_wraps(text: str, edit: tuple[int, int, str], number: int, wrapper: str) -> bool:
    """Whether *edit* puts *wrapper* before the command of the hook with that *number*, and changes nothing else that YAML reads in *text*."""
    old = yaml_of(text)
    try:
        new = yaml_of(text[: edit[0]] + edit[2] + text[edit[1] :])
    except yaml.YAMLError:  # best-effort: False is the answer
        return False
    before, after = _hook_data(old), _hook_data(new)
    if len(before) != len(after):
        return False
    command, wrapped = before[number].get("entry"), after[number].get("entry")
    after[number]["entry"] = command
    return new == old and _one_line(str(wrapped)) == f"{wrapper} {_one_line(str(command))}"


def wrap_text(text: str, min_headroom_gib: float = 30.0, also: Sequence[str] = ()) -> tuple[str, Wrapped]:
    """*text* (a ``.pre-commit-config.yaml``) with its heavy pre-push hooks behind the lock, and what was done.

    Raises ``yaml.YAMLError`` for a text that is not YAML: such a config has no hooks to judge, which must not read as "nothing to wrap".
    """
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    default = _stages(root, "default_stages")
    push_hook_installed = "pre-push" in hook_types_in_use(yaml_of(text))
    report = Wrapped(done=[], skipped=[])
    edits: list[tuple[int, int, str]] = []
    for number, hook in enumerate(_hooks(root)):
        name, entry = _pair(hook, "id"), _pair(hook, "entry")
        if name is None or entry is None or not isinstance(entry[1], yaml.ScalarNode):
            continue
        hook_id = str(name[1].value)
        stages = _stages(hook, "stages") or default
        if "pre-push" not in stages and (stages or not push_hook_installed):
            continue
        command = entry[1].value
        if "host_gate_lock" in command or not _is_heavy(command, also):
            continue
        why = _why_not_wrapped(stages)
        wrapper = _wrapper(hook_id, min_headroom_gib)
        edit = None if why else _edit(text, *entry, wrapper, bool(getattr(hook, "flow_style", False)))
        if edit is not None and not _only_wraps(text, edit, number, wrapper):
            why, edit = "its entry is written in a way that this tool cannot rewrite; wrap it by hand", None
        if edit is None:
            report.skipped.append(f"{hook_id}: {why or 'its entry is quoted, a literal block or an alias; wrap it by hand'}")
            continue
        edits.append(edit)
        report.done.append(hook_id)
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return text, report


def find_unwrapped(text: str, also: Sequence[str] = ()) -> list[str]:
    """The ids of the heavy pre-push hooks in *text* that are not behind the host gate lock, including those that need a hand edit."""
    _, report = wrap_text(text, also=also)
    return sorted(report.done + [note.split(":", 1)[0] for note in report.skipped])


def assert_pre_push_hooks_under_lock(config_path: Path, also: Sequence[str] = ()) -> None:
    """Fail when a heavy pre-push hook of the config at *config_path* runs outside the host gate lock.

    For a consumer's meta test. Heavy means what :data:`HEAVY_PROGRAMS` and *also* say; fix a failure with
    ``python -m py_ci_shared.wrap_prepush_hooks <checkout> --write``.
    """
    names = find_unwrapped(config_path.read_bytes().decode("utf-8"), also)
    if names:
        raise AssertionError(
            f"heavy pre-push hooks outside the host gate lock in {config_path.name}: {names}. Concurrent pre-push runs exhaust the Windows commit limit; "
            "run `python -m py_ci_shared.wrap_prepush_hooks <checkout> --write`."
        )


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``wrap_prepush_hooks CHECKOUT [--write]``: 0 when it ran, 2 for a usage error or a config it must not touch."""
    parser = argparse.ArgumentParser(prog="py_ci_shared.wrap_prepush_hooks", description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--write", action="store_true", help="rewrite the file (default: print the diff only)")
    parser.add_argument("--min-headroom-gib", type=float, default=30.0, help="commit headroom a hook waits for, capped at half the machine's limit")
    parser.add_argument("--also", action="append", default=[], help="treat a command containing this text as heavy too (repeatable)")
    args = parser.parse_args(argv)
    path = args.checkout / ".pre-commit-config.yaml"
    if not path.is_file():
        sys.stderr.write(f"wrap_prepush_hooks: {path} does not exist\n")
        return 2
    old = path.read_bytes().decode("utf-8")
    if "py_ci_shared" not in old:
        sys.stderr.write(f"wrap_prepush_hooks: {path} never mentions py_ci_shared, so its hooks may not be able to import the lock; skipped\n")
        return 2
    try:
        new, report = wrap_text(old, args.min_headroom_gib, args.also)
    except yaml.YAMLError as exc:
        sys.stderr.write(f"wrap_prepush_hooks: {path} is not valid YAML, nothing was changed: {' '.join(str(exc).split())}\n")
        return 2
    before, after = (side.replace("\r\n", "\n").splitlines(keepends=True) for side in (old, new))
    sys.stdout.writelines(difflib.unified_diff(before, after, "a/" + path.name, "b/" + path.name))
    for note in report.skipped:
        sys.stderr.write(f"wrap_prepush_hooks: {note}\n")
    if args.write and report.done:
        try:
            rewrite_file(path, old.encode("utf-8"), new.encode("utf-8"))
        except OSError as exc:
            sys.stderr.write(f"wrap_prepush_hooks: nothing was written: {exc}\n")
            return 2
    verb = "rewrote" if args.write else "would rewrite (dry run, nothing written)"
    sys.stdout.write(f"wrap_prepush_hooks: {verb} {len(report.done)} hook(s): {', '.join(report.done) or '-'}\n")
    return 0


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
