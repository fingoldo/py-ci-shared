"""A switch and a number from the environment, read one way: a typo gets an answer.

``int(os.environ.get(NAME) or 4)`` ends in a traceback that names no variable. ``.isdigit()`` and ``except ValueError`` drop the value without a word:
``PY_CI_SHARED_AUDIT_MAX_WORKERS=one``, set to keep a small machine alive, limited nothing. ``in ("1", "true", "yes")`` takes ``on`` for off. Here such a
value is reported with the name of its variable, and the run goes on as if it were not set."""

from __future__ import annotations

import functools
import logging
import math
import os
from collections.abc import Callable, Mapping
from typing import Optional, TypeVar

logger = logging.getLogger(__name__)

__all__ = ["env_flag", "env_number"]

_ON = frozenset({"1", "true", "yes", "on"})
_OFF = frozenset({"", "0", "false", "no", "off"})

_Number = TypeVar("_Number", int, float)


@functools.lru_cache(maxsize=256)
def _say_once(problem: str) -> None:
    """Report a value of the process environment once: some settings are read again for every file."""
    logger.warning(problem)


def _say(problem: str, environ: Optional[Mapping[str, str]]) -> None:
    (_say_once if environ is None else logger.warning)(problem)


def env_flag(name: str, environ: Optional[Mapping[str, str]] = None) -> bool:
    """Whether the switch *name* is on: ``1``, ``true``, ``yes`` or ``on``, in any case. Any other word is reported and leaves it off."""
    raw = (os.environ if environ is None else environ).get(name, "")
    word = raw.strip().lower()
    if word not in _ON and word not in _OFF:
        _say(f"{name}={raw!r} is neither on (1, true, yes, on) nor off (0, false, no, off); it counts as off", environ)
    return word in _ON


def env_number(
    name: str,
    kind: Callable[[str], _Number],
    *,
    least: Optional[float] = None,
    unit: str = "a whole number",
    instead: str = "the default is used",
    environ: Optional[Mapping[str, str]] = None,
) -> Optional[_Number]:
    """The number in the variable *name*, read by *kind* (``int`` or ``float``); ``None`` when it is not set or empty, so that the caller takes its default.

    ``None`` also when the text is not *unit* or the number is below *least*. That is reported with the variable, its value and what happens *instead*."""
    raw = (os.environ if environ is None else environ).get(name, "").strip()
    if not raw:
        return None
    try:
        value = kind(raw)
    except ValueError:
        value = None
    if value is not None and (isinstance(value, int) or math.isfinite(value)) and (least is None or value >= least):
        return value
    _say(f"{name}={raw!r} is not {unit}{'' if least is None else f' >= {least:g}'}; {instead}", environ)
    return None
