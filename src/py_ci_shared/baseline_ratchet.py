"""Shared ratchet for structural checks with a pre-existing backlog.

A check that a codebase already violates in thirty places cannot be introduced as a hard rule without a
thirty-place cleanup first, so in practice it does not get introduced at all. A baseline is the frozen
list of the violations that exist today: the check fails only on entries absent from it, so the rule
starts working against new code immediately while the backlog is paid down separately - or not at all, if
that never becomes worth it.

This is the mechanism glossum and flutter_app_core each grew their own copy of (``tool/meta/baseline.py``),
which is a third copy per repository and three places for a fix to miss. The RULES live in
``dart_scanners``/``arb_checks``/the repo's own scanners; this is the ratchet they all feed.

What the copies learned, kept here:

* **Every accepted entry carries a note.** JSON has no comments, so the note is the value. A bare list of
  paths tells a later reader nothing about whether an entry is a considered exception or an oversight.
  ``baseline_hygiene`` is the check that the notes stay human.
* **A key that is accepted but no longer found fails the run.** The slot a fixed violation leaves is free for a later
  regression of the same key, so a baseline nobody prunes stops being a ratchet; the failure names the refresh command,
  and the refresh only shrinks (it drops the entry, nothing is lost).
* **Regeneration preserves existing notes.** Otherwise the first regeneration silently replaces every
  human reason with the scanner's own sentence.
* **A scan that finds nothing while the baseline holds entries fails.** Every accepted entry going stale at once
  is far more often a scan that stopped matching (a moved glob, a renamed directory) than a backlog paid off in
  one commit; regenerating the baseline says which. ``min_found`` puts an explicit floor on a scan.
* **Regeneration shrinks only.** It drops entries no longer found; adding one needs ``regenerate(found, grow=True)``
  or ``PY_CI_SHARED_REFRESH_ALLOW_GROW=1``, else it writes the removals and raises ``BaselineGrowthError`` naming the
  additions, so a regeneration cannot quietly accept a new violation.
* **Keys are repo-relative.** An absolute path in a committed baseline matches on exactly one machine and
  silently accepts everything everywhere else.

Usage from a repo's own check script::

    from py_ci_shared.baseline_ratchet import Baseline

    baseline = Baseline("file-size", directory="tool/meta/baselines", refresh_command="python tool/meta/regen_baselines.py")
    exit_code = baseline.enforce(found, label="check: file size", guidance="Split it, or accept it deliberately.")

and from its regeneration script::

    baseline.regenerate(found)
"""

from __future__ import annotations
from ._core.console import write_text

import json
import os
import sys
from collections.abc import Mapping
from typing import Optional

from ._core.baseline import (
    _META_KEYS,
    DEFAULT_NEW_NOTE,
    UNJUSTIFIED_MARKER,
    _reject_duplicate_keys,
    atomic_write_text,
    dump_json,
    is_unjustified,
    write_ratchet,
)
from ._core.errors import BaselineGrowthError
from ._core.outcome import entries_word

__all__ = ["Baseline", "DEFAULT_DIRECTORY", "DEFAULT_REFRESH_COMMAND", "run_rules"]

DEFAULT_DIRECTORY = os.path.join("tool", "meta", "baselines")
DEFAULT_REFRESH_COMMAND = "python tool/meta/regen_baselines.py"


def _note_text(path: str, key: str, value: object) -> str:
    """The note of one entry in either shape; a null note reads as blank. A non-text note is an error, not an accepted entry (42-T4)."""
    if isinstance(value, dict):
        value = value.get("note", "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{path}: entry {key!r} has a {type(value).__name__} note; expected text")
    return value


class Baseline:
    """One check's frozen set of accepted violations, stored as ``{key: note}``."""

    def __init__(
        self,
        name: str,
        *,
        directory: str = DEFAULT_DIRECTORY,
        refresh_command: str = DEFAULT_REFRESH_COMMAND,
    ) -> None:
        self.name = name
        self.directory = directory
        self.refresh_command = refresh_command
        self.path = os.path.join(directory, f"{name}.json")
        # The path a message shows: repo-relative posix when a caller sets it (49-T10), else the storage path.
        self.shown = self.path

    # ---- storage ----

    def load(self) -> dict[str, str]:
        """The accepted entries, or an empty mapping when nothing is recorded yet.

        Accepts both shapes the existing repositories wrote: ``{"accepted": {...}}`` and a bare
        ``{key: note}`` object, so a repo can adopt this module without rewriting its files.
        """
        if not os.path.exists(self.path):
            return {}
        with open(self.path, encoding="utf-8-sig") as handle:
            # A key written twice (a bad merge) is an error, not last-wins (42-F14), as in _core.baseline.load_json.
            data = json.loads(handle.read(), object_pairs_hook=_reject_duplicate_keys)
        if not isinstance(data, dict):
            # A list or a scalar is not a baseline: reading it as empty would let an empty scan pass (42-F12).
            raise ValueError(f"{self.path}: a baseline must be a JSON object, got {type(data).__name__}")
        if "accepted" in data:
            accepted = data["accepted"]
            if not isinstance(accepted, dict):
                raise ValueError(f"{self.path}: 'accepted' must be a JSON object, got {type(accepted).__name__}")
            data = accepted
        elif "schema" in data and isinstance(data.get("entries"), dict):
            data = data["entries"]  # the shape that ``_core.Baseline`` writes: a refresh by it must not leave this reader unable to read the file
        # Only the metadata names are dropped; a real key starting with "_" is an entry (42-T2), as in _core.
        # A {"count", "note"} entry (the _core shape) is read by its note, so the marker and blank checks see it (42-T4).
        return {k: _note_text(self.path, k, v) for k, v in data.items() if k not in _META_KEYS}

    def save(self, accepted: Mapping[str, str]) -> None:
        os.makedirs(self.directory, exist_ok=True)
        # Atomic: an interrupted regeneration leaves the previous file, never half of one.
        atomic_write_text(self.path, self._render(accepted))

    def _render(self, accepted: Mapping[str, str]) -> str:
        payload = {
            "_comment": (
                f"Accepted pre-existing violations for {self.name}. Managed by "
                "py_ci_shared.baseline_ratchet; regenerate with "
                f"{self.refresh_command}. Hand-edit only to write a note saying why an entry is kept."
            ),
            # Sorted so a regeneration produces a reviewable diff rather than a reshuffle.
            "accepted": dict(sorted(accepted.items())),
        }
        return dump_json(payload)

    # ---- use ----

    def enforce(self, found: Mapping[str, str], *, label: str, guidance: str, min_found: int = 0, fail_on_empty_scan: bool = True) -> int:
        """Fail on any entry in ``found`` the baseline does not accept, and on any accepted entry no longer found (stale); return a process exit code.

        ``found`` maps a stable key - a repo-relative path, or ``path:line`` - to a short description of
        the violation, which is what a reader sees when the check fails. Also fails when ``found`` has fewer
        than *min_found* entries, and when it is empty while the baseline accepts entries (every entry stale at
        once): both read as a scan that stopped reaching the code. A caller whose scan can legitimately clear everything
        (a mutation run that kills every survivor) passes ``fail_on_empty_scan=False``: it still fails on the stale entries, with the
        prune message instead of the "scan stopped matching" diagnosis, and passes once the baseline is refreshed.
        """
        code, text = self.check(found, label=label, guidance=guidance, min_found=min_found, fail_on_empty_scan=fail_on_empty_scan)
        if code:
            print(text, file=sys.stderr)
        else:
            write_text(text + "\n")
        return code

    def check(self, found: Mapping[str, str], *, label: str, guidance: str, min_found: int = 0, fail_on_empty_scan: bool = True) -> tuple[int, str]:
        """``(exit code, report)``: the whole report on a failure (header, every finding, guidance, the real reason), else the PASS line.

        Prints nothing (49-T3): :meth:`enforce` prints it, and a caller that raises or notes it uses the text as it is.
        """
        accepted = self.load()
        if len(found) < min_found:
            return 1, (f"{label}: the scan found {entries_word(len(found), count=True)}, fewer than its floor of {min_found} - it is not reaching the code.")
        if fail_on_empty_scan and not found and accepted:
            return 1, (
                f"{label}: the scan found nothing, yet {self.shown} accepts {entries_word(len(accepted), count=True)}. Either the scan stopped "
                f"matching, or the whole backlog was paid off - then delete those entries from {self.shown} (or run {self.refresh_command})."
            )
        new = {key: value for key, value in found.items() if key not in accepted}
        stale = [key for key in accepted if key not in found]

        if new:
            lines = [f"{label}: {len(new)} new violation(s):"]
            lines += [f"  {key} - {new[key]}" for key in sorted(new)]
            lines += ["", guidance, "", f"If this one is a considered exception, add it to {self.shown} with a note saying why."]
            return 1, "\n".join(lines)

        unjustified = sorted(key for key, note in accepted.items() if is_unjustified(note) or not note.strip())
        if unjustified:
            # A refresh writes the marker as the note; an entry still carrying it, or with no note, was recorded, not accepted.
            lines = [f"{label}: {len(unjustified)} baseline entry(ies) in {self.shown} still marked {UNJUSTIFIED_MARKER!r} or with no note:"]
            lines += [f"  {key}" for key in unjustified]
            lines.append("Replace each marker with the reason the entry is acceptable.")
            return 1, "\n".join(lines)

        if stale:
            lines = [
                f"{label}: {len(stale)} baseline entry(ies) no longer violate the rule; the baseline only shrinks by hand:",
            ]
            lines += [f"  {key}" for key in sorted(stale)]
            lines.append(f"Delete those entries from {self.shown} (a note is kept on the rest).")
            return 1, "\n".join(lines)

        return 0, f"{label}: no new violations ({len(accepted)} accepted, baselined)"

    def regenerate(self, found: Mapping[str, str], *, grow: Optional[bool] = None) -> None:
        """Freeze the current findings, keeping the note already written for any entry that survives.

        Shrink-only unless *grow* (or ``PY_CI_SHARED_REFRESH_ALLOW_GROW=1``): see ``_core.write_ratchet``."""
        previous = self.load()
        before = dict.fromkeys(previous, 1) if os.path.exists(self.path) else None

        # A new entry gets the unjustified marker, not the scanner's sentence: the sentence would pass enforce as a human note (42-F16).
        def render(kept: dict[str, int]) -> str:
            return self._render({key: previous.get(key) or DEFAULT_NEW_NOTE for key in kept})

        # The removals land before a refused addition is named, so a renamed key's note would be gone: name it in the refusal (42-F13).
        removed = {key: note for key, note in previous.items() if key not in found and note and not is_unjustified(note)}
        try:
            write_ratchet(self.path, dict.fromkeys(found, 1), gate=self.name, previous=before, render=render, grow=grow)
        except BaselineGrowthError as exc:
            if not removed:
                raise
            carry = "; notes of the entries this refresh removed, to carry over to a renamed key: " + "; ".join(
                f"{key}  note: {note}" for key, note in sorted(removed.items())
            )
            raise BaselineGrowthError(str(exc) + carry, exc.grown) from exc


def run_rules(
    scans: Mapping[str, object],
    rules: Mapping[str, tuple[str, str]],
    *,
    directory: str = DEFAULT_DIRECTORY,
    refresh_command: str = DEFAULT_REFRESH_COMMAND,
    min_found: Optional[Mapping[str, int]] = None,
) -> int:
    """Run every named scan against its baseline; return the worst exit code.

    ``scans`` maps a rule name to a zero-argument callable returning ``{key: description}``; ``rules`` maps
    the same names to ``(label, guidance)``. Every rule runs even after one fails or raises, so a push reports
    every problem it has rather than the first. A scan with no rule is reported and fails too: it would
    otherwise never be enforced. ``min_found`` gives per-rule floors (see :meth:`Baseline.enforce`).
    """
    floors = dict(min_found or {})
    worst = 0
    for name in sorted(set(scans) - set(rules)):
        print(f"{name}: scan registered with no rule - it is never enforced; add a (label, guidance) rule for it", file=sys.stderr)
        worst = 1
    for name, (label, guidance) in rules.items():
        scan = scans.get(name)
        if scan is None:
            print(f"{label}: SKIPPED - no scan registered under {name!r}", file=sys.stderr)
            worst = max(worst, 1)
            continue
        try:
            found = scan()  # type: ignore[operator]
        except Exception as exc:  # one broken scan must not hide the others; it still fails the run
            print(f"{label}: the scan raised {type(exc).__name__}: {exc}", file=sys.stderr)
            worst = max(worst, 1)
            continue
        code = Baseline(name, directory=directory, refresh_command=refresh_command).enforce(
            found, label=label, guidance=guidance, min_found=floors.get(name, 0)
        )
        worst = max(worst, code)
    return worst
