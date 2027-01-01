"""A switch or a threshold that stands as it does because of one measurement says when that was, how to repeat it and what would call for it.

Two diseases were held out of a graph by a constant after one comparison; the graph then changed for months, 35 correct facts stayed out of sight, and nothing said that the
comparison was old. A mechanism built, switched off "until it was measured" and never measured is the same thing. So a choice that rests on a measurement is declared with four facts,
and this gate asks for them again when they are old.

Only choices that the project names are judged: a constant does not show that a measurement fixed it. The project gives the names it expects to find (its off switches, its lists of held
things) in *expected*, so that a new switch without an entry is a finding, and an entry for a switch that is gone is one too.

Findings (:func:`find_choice_problems`), one line each:

- ``choice-not-declared``: an expected name without an entry;
- ``choice-gone``: an entry whose name is not expected any more;
- ``choice-date``: no ISO date, or one in the future;
- ``choice-old``: measured longer ago than *max_age_days*;
- ``choice-waits``: off and not measured since longer than *max_waiting_days*;
- ``choice-program``: the command is no ``python -m package.module ...`` whose module is a file below *root*;
- ``choice-condition``: nothing said of when to measure again, or fewer than :data:`MIN_WORDS` letters.

Usage in a consumer's meta test::

    from py_ci_shared.measured_choices import MeasuredChoice, assert_choices_carry_their_measurement

    CHOICES = {
        "APP_NEW_RANKING": MeasuredChoice("off", "2026-11-09", "python -m bench.ranking_ab run --out OUT", "the weights are fitted again", "two cases lost their place"),
        "app/rules.py:HELD": MeasuredChoice("held", "2026-12-01", "python -m bench.held run", "the graph is built again", "", measured=False),
    }

    def test_every_choice_names_its_measurement():
        assert_choices_carry_their_measurement(CHOICES, expected=[*off_switches(), "app/rules.py:HELD"], root=REPO)
"""

from __future__ import annotations

import datetime as _dt
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

from ._core.inputs import utc_now

__all__ = ["MIN_WORDS", "MeasuredChoice", "assert_choices_carry_their_measurement", "find_choice_problems"]

#: A condition or a result shorter than this says nothing.
MIN_WORDS = 15
_MODULE = re.compile(r"\bpython(?:3|\.exe)? -m ([A-Za-z_][\w.]*)")


@dataclass(frozen=True)
class MeasuredChoice:
    """One choice: how it stands, the day of its measurement (or, with ``measured=False``, the day since when it waits for one), the command that measures it, what calls for a new
    measurement, and what the last one found."""

    stands: str
    date: str
    command: str
    again_when: str
    found: str = ""
    measured: bool = True


def _day(said: str) -> Optional[_dt.date]:
    """The date of an ISO text, None for anything else."""
    try:
        return _dt.date.fromisoformat(said)
    except ValueError:  # best-effort: the callers report a day that is no date
        return None


def _problems(choice: MeasuredChoice, root: Path, today: _dt.date, max_age_days: int, max_waiting_days: int) -> list[str]:
    """The findings of one entry, as `[rule] text`."""
    out: list[str] = []
    day = _day(choice.date)
    if day is None or day > today:
        out.append(f"[choice-date] {choice.date!r} is no day up to {today}")
    elif choice.measured and (today - day).days > max_age_days:
        out.append(f"[choice-old] measured {(today - day).days} days ago, at most {max_age_days}: run `{choice.command}` again, or take the choice back")
    elif not choice.measured and (today - day).days > max_waiting_days:
        out.append(f"[choice-waits] waits for its measurement since {(today - day).days} days, at most {max_waiting_days}: run `{choice.command}`, or remove the mechanism")
    module = _MODULE.search(choice.command)
    place = root.joinpath(*module[1].split(".")) if module else None
    if place is None or not (place.with_suffix(".py").is_file() or (place / "__main__.py").is_file()):
        out.append(f"[choice-program] `{choice.command}` names no module of this repository")
    for what, text in (("when to measure again", choice.again_when), *([("what the measurement found", choice.found)] if choice.measured else [])):
        if len(text.strip()) < MIN_WORDS:
            out.append(f"[choice-condition] does not say {what}")
    return out


def find_choice_problems(
    choices: Mapping[str, MeasuredChoice],
    *,
    expected: Collection[str],
    root: Union[str, Path],
    max_age_days: int = 180,
    max_waiting_days: int = 60,
    today: Optional[_dt.date] = None,
) -> list[str]:
    """Every problem of the declared choices, sorted by name."""
    day = today or utc_now().date()
    names = set(expected)
    out = [f"{name}: [choice-not-declared] stands off or fixed and names no measurement" for name in names - set(choices)]
    out += [f"{name}: [choice-gone] no such switch or constant any more: take the entry out" for name in set(choices) - names]
    out += [f"{name}: {line}" for name in names & set(choices) for line in _problems(choices[name], Path(root), day, max_age_days, max_waiting_days)]
    return sorted(out)


def assert_choices_carry_their_measurement(
    choices: Mapping[str, MeasuredChoice],
    *,
    expected: Collection[str],
    root: Union[str, Path],
    max_age_days: int = 180,
    max_waiting_days: int = 60,
    today: Optional[_dt.date] = None,
) -> None:
    """Fail on a choice without its measurement, or with one that is too old. An empty *expected* is an error: a gate over nothing passes for the wrong reason."""
    if not expected:
        raise AssertionError("no choice is expected: the list of switches came out empty")
    found = find_choice_problems(choices, expected=expected, root=root, max_age_days=max_age_days, max_waiting_days=max_waiting_days, today=today)
    if found:
        raise AssertionError(f"{len(found)} problem(s) of choices that rest on a measurement:\n  " + "\n  ".join(found))
