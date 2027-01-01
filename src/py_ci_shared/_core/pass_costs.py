"""What each check of a shared pass costs when its visits are remembered, for the next run, which cuts the pass into parts for the workers of pytest-xdist.

The first run parses every file, so its parts are cut to parse few files twice. A later one parses nothing: there a gate that compares all facts at its end takes
seconds and most take none, and parts cut like those of the first run kept one worker busy for a minute and the two others for twenty seconds."""

from __future__ import annotations

import hashlib
import logging
import pickle  # nosec B403  # deserialize-ok: this user's own runs wrote it
import sqlite3
from collections.abc import Callable, Mapping
from typing import Optional

from .visit_cache import cache_enabled, common_store

__all__ = ["agreed_parts", "keep_costs"]

logger = logging.getLogger(__name__)

#: Of so many checks the cost has to be known. Below it the last run was another one, and most files are parsed in this one.
_ENOUGH = 0.9


def _row(base: str, *names: str) -> str:
    return "cost " + hashlib.sha256("\0".join((base, *names)).encode("utf-8", "surrogatepass")).hexdigest()


def keep_costs(home: str, seconds: "Mapping[str, float]") -> None:
    """Remember the *seconds* of each check of the pass of the repository *home*."""
    if not seconds or not cache_enabled():
        return
    with common_store() as common:
        if common is None:
            return
        try:
            common.store.write([(_row(common.base, home, name), None, repr(cost).encode()) for name, cost in seconds.items()], [])
        except (OSError, sqlite3.Error) as exc:  # best-effort: the next run cuts its parts as the first one did
            logger.debug("the costs of the checks are not remembered: %s", type(exc).__name__)


def agreed_parts(home: str, run: str, names: "list[str]", cut: "Callable[[Optional[dict[str, float]]], dict[str, int]]") -> "dict[str, int]":
    """What *cut* makes of the costs of the checks *names*, or of None where too few are known.

    Every worker of the run *run* gets the answer that the first of them wrote down: pytest-xdist stops when its workers do not collect the same tests, and another
    session may write new costs between two of them."""
    if not run or not cache_enabled():
        return cut(None)
    with common_store() as common:
        if common is None:
            return cut(None)
        try:
            rows = {name: common.store.read(_row(common.base, home, name)) for name in names}
            costs = {name: float(row[1]) for name, row in rows.items() if row is not None and row[1] is not None}
            parts = cut(costs if len(costs) >= _ENOUGH * len(names) else None)
            agreed = common.store.first_of(_row(common.base, home, run, *names), pickle.dumps(parts))
        except (OSError, sqlite3.Error, ValueError) as exc:
            logger.warning("the costs of the checks cannot be read (%s): the parts of this run are cut without them", exc)
            return cut(None)
    return dict(pickle.loads(agreed))  # nosec B301  # deserialize-ok: a worker of this run wrote it
