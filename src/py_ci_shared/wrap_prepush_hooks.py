"""Put a consumer's heavy pre-push hooks behind the host gate lock. Dry run by default.

WHY. Several sessions on one machine run the pre-push hooks of different repositories at the same time, and a hook that starts mypy or a pytest
run reserves commit for its whole address space. A dozen of them used up the Windows commit limit and killed unrelated processes. The lock
(the standalone ``host_gate_lock`` package, installed once per machine) runs one heavy gate at a time on the host; this tool is how a repository joins it without every checkout
hand-editing its ``.pre-commit-config.yaml``.

WHAT. For each hook that runs at the ``pre-push`` stage and whose command is heavy (pytest, mypy, ``py_ci_shared.mypy_gate``, tox, nox,
pyright, ``py-ci-shared run-all``, or a command containing an ``--also`` substring), the ``entry:`` becomes
``python -m host_gate_lock --label <hook id> --min-headroom-gib N -- <the old entry>``. Comments and every other line are kept
byte for byte. Hooks already behind the lock, quoted or literal-block entries (their shell meaning would change) and non-heavy hooks are left alone;
the first two are reported.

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
import sys
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .gate_integrity import _program_tokens, _split

__all__ = ["HEAVY_PROGRAMS", "Wrapped", "assert_pre_push_hooks_under_lock", "find_unwrapped", "main", "wrap_text"]

HEAVY_PROGRAMS = frozenset({"pytest", "mypy", "py_ci_shared.mypy_gate", "tox", "nox", "pyright"})
_LOCK = "python -m host_gate_lock"
_LINE_LIMIT = 140
_HOOK_START = re.compile(r"^(?P<indent>\s*)-\s+id:\s*(?P<id>[^\s#]+)")
_REPO_START = re.compile(r"^\s*-\s+repo:")
_ENTRY = re.compile(r"^(?P<indent>\s*)entry:\s*(?P<value>.*?)\s*$")
_STAGES = re.compile(r"^\s*stages:\s*\[(?P<stages>[^\]]*)\]")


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


def _hook_ranges(lines: list[str]) -> list[tuple[int, int, str]]:
    """``(first line, end line, hook id)`` of every hook block."""
    starts = [(i, m.group("id")) for i, line in enumerate(lines) if (m := _HOOK_START.match(line))]
    repos = [i for i, line in enumerate(lines) if _REPO_START.match(line)]
    ranges = []
    for n, (start, hook_id) in enumerate(starts):
        later = [s for s, _ in starts[n + 1 :]] + [r for r in repos if r > start]
        ranges.append((start, min(later) if later else len(lines), hook_id))
    return ranges


def _stages(lines: list[str], start: int, end: int) -> list[str]:
    for line in lines[start:end]:
        found = _STAGES.match(line)
        if found:
            return [s.strip() for s in found.group("stages").split(",") if s.strip()]
    return []


def _entry_span(lines: list[str], start: int, end: int) -> Optional[tuple[int, int, re.Match[str]]]:
    """The ``entry:`` line of a hook block and the line after its last content line (a block scalar's body follows it)."""
    for i in range(start, end):
        found = _ENTRY.match(lines[i])
        if not found:
            continue
        stop = i + 1
        indent = len(found.group("indent"))
        while stop < end and (not lines[stop].strip() or len(lines[stop]) - len(lines[stop].lstrip()) > indent):
            stop += 1
        while stop > i + 1 and not lines[stop - 1].strip():
            stop -= 1
        return i, stop, found
    return None


def _wrapper(hook_id: str, min_headroom_gib: float) -> str:
    return f"{_LOCK} --label {hook_id} --min-headroom-gib {min_headroom_gib:g} --"


def _wrap_plain(indent: str, wrapper: str, command: str) -> list[str]:
    one_line = f"{indent}entry: {wrapper} {command}"
    if len(one_line) <= _LINE_LIMIT:
        return [one_line]
    body = textwrap.wrap(command, width=_LINE_LIMIT - len(indent) - 2, break_long_words=False, break_on_hyphens=False)
    return [f"{indent}entry: >-", f"{indent}  {wrapper}", *[f"{indent}  {part}" for part in body]]


def _wrap_one(lines: list[str], span: tuple[int, int, re.Match[str]], hook_id: str, gib: float) -> Optional[list[str]]:
    """The replacement lines for one hook's entry, or None when its form cannot be wrapped safely."""
    first, stop, found = span
    indent, value = found.group("indent"), found.group("value")
    wrapper = _wrapper(hook_id, gib)
    if value.startswith(">"):
        body = lines[first + 1 : stop]
        pad = re.match(r"\s*", body[0]).group(0) if body else indent + "  "  # type: ignore[union-attr]
        return [lines[first], f"{pad}{wrapper}", *body]
    if value.startswith(("|", '"', "'", "&", "*", "!")) or not value:
        return None
    return _wrap_plain(indent, wrapper, value)


def _entry_command(lines: list[str], span: tuple[int, int, re.Match[str]]) -> str:
    first, stop, found = span
    value = found.group("value")
    if value.startswith((">", "|")):
        return " ".join(part.strip() for part in lines[first + 1 : stop])
    return value.strip().strip("\"'")


def wrap_text(text: str, min_headroom_gib: float = 30.0, also: Sequence[str] = ()) -> tuple[str, Wrapped]:
    """*text* (a ``.pre-commit-config.yaml``) with its heavy pre-push hooks behind the lock, and what was done."""
    lines = text.split("\n")
    report = Wrapped(done=[], skipped=[])
    for start, end, hook_id in reversed(_hook_ranges(lines)):
        if "pre-push" not in _stages(lines, start, end):
            continue
        span = _entry_span(lines, start, end)
        if span is None:
            continue
        command = _entry_command(lines, span)
        if "host_gate_lock" in command or not _is_heavy(command, also):
            continue
        replacement = _wrap_one(lines, span, hook_id, min_headroom_gib)
        if replacement is None:
            report.skipped.append(f"{hook_id}: entry is quoted or a literal block; wrap it by hand")
            continue
        lines[span[0] : span[1]] = replacement
        report.done.append(hook_id)
    report.done.reverse()
    report.skipped.reverse()
    return "\n".join(lines), report


def find_unwrapped(text: str, also: Sequence[str] = ()) -> list[str]:
    """The ids of the heavy pre-push hooks in *text* that are not behind the host gate lock, including those that need a hand edit."""
    _, report = wrap_text(text, also=also)
    return sorted(report.done + [note.split(":", 1)[0] for note in report.skipped])


def assert_pre_push_hooks_under_lock(config_path: Path, also: Sequence[str] = ()) -> None:
    """Fail when a heavy pre-push hook of the config at *config_path* runs outside the host gate lock.

    For a consumer's meta test. Heavy means what :data:`HEAVY_PROGRAMS` and *also* say; fix a failure with
    ``python -m py_ci_shared.wrap_prepush_hooks <checkout> --write``.
    """
    names = find_unwrapped(config_path.read_bytes().decode("utf-8").replace("\r\n", "\n"), also)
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
    new, report = wrap_text(old.replace("\r\n", "\n"), args.min_headroom_gib, args.also)
    sys.stdout.writelines(difflib.unified_diff(old.replace("\r\n", "\n").splitlines(keepends=True), new.splitlines(keepends=True), "a/" + path.name, "b/" + path.name))
    for note in report.skipped:
        sys.stderr.write(f"wrap_prepush_hooks: {note}\n")
    verb = "rewrote" if args.write else "would rewrite (dry run, nothing written)"
    sys.stdout.write(f"wrap_prepush_hooks: {verb} {len(report.done)} hook(s): {', '.join(report.done) or '-'}\n")
    if args.write and report.done:
        path.write_bytes(new.encode("utf-8"))
    return 0


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
