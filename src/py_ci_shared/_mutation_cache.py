"""The result cache of :mod:`py_ci_shared.mutation_teeth`: one JSON file that holds the last finished sweep of each source file.

Split out of ``mutation_teeth`` so each part stays readable; what tests and callers use is re-exported from there.
"""

from __future__ import annotations

import contextlib
import json
import logging
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Optional

from ._core import atomic_write_text
from ._core.file_lock import file_lock
from ._mutation_model import MutationRun, _mutant_from_json, _mutant_json

logger = logging.getLogger(__name__)

#: How long a cache writer waits for another process's write to finish before giving up on storing.
_CACHE_LOCK_TIMEOUT = 60.0


@contextlib.contextmanager
def _cache_lock(cache_file: Path, timeout: float = _CACHE_LOCK_TIMEOUT) -> Iterator[None]:
    """An exclusive lock on a sibling ``.lock`` file, held across the cache's read-modify-write.

    Two sweeps (pytest-xdist workers, two hooks) that stored at once each read the old file and
    the last writer silently discarded the other's entry; both also staged into one fixed ``.tmp``.
    """
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    lock_path = cache_file.with_name(cache_file.name + ".lock")

    def waiting() -> None:
        logger.warning("mutation teeth: another process is writing %s; waiting for it, %g s at most", cache_file, timeout)

    with file_lock(lock_path, timeout, waiting) as held:
        if not held:
            raise TimeoutError(f"could not lock {lock_path} within {timeout}s")
        yield


def _read_cache(cache_file: Path) -> dict[str, Any]:
    """The entries of *cache_file*, none when it is empty or not there. ``ValueError`` when it holds something else.

    A path that names another file by mistake must not cost that file: a JSON list, notes and a document with one comma too many read as an empty cache once,
    and the first result written replaced them."""
    text = cache_file.read_text(encoding="utf-8") if cache_file.is_file() else ""
    data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict) or not all(isinstance(entry, dict) and "fingerprint" in entry for entry in data.values()):
        raise ValueError("no entries of a mutation cache in it")
    return data


def _load_cached_run(cache_file: Path, relative: Path, key: str) -> Optional[MutationRun]:
    try:
        entry = _read_cache(cache_file).get(relative.as_posix())
    except (OSError, ValueError) as exc:
        logger.warning("mutation teeth: %s cannot be read as a mutation cache (%s); the sweep runs, and its result will not be stored there", cache_file, exc)
        return None
    if entry is None or entry["fingerprint"] != key:
        return None
    try:
        return MutationRun(
            survivors=[_mutant_from_json(m) for m in entry["survivors"]],
            coverage_gaps=[_mutant_from_json(m) for m in entry.get("coverage_gaps", [])],
            inconclusive=[_mutant_from_json(m) for m in entry.get("inconclusive", [])],
            killed_by_crash=entry.get("killed_by_crash", 0),
            mutants_run=entry["mutants_run"],
            killed=entry["killed"],
            truncated=entry["truncated"],
            candidates_total=entry["candidates_total"],
            sampled_containers={k: (int(v[0]), int(v[1])) for k, v in entry.get("sampled_containers", {}).items()},
            wider_net_note=entry.get("wider_net_note", ""),
            from_cache=True,
        )
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        logger.debug("cache entry malformed, treated as a miss: %s", type(exc).__name__)
        return None  # an entry written by something else is a miss, never a crash


def _store_cached_run(cache_file: Path, relative: Path, key: str, outcome: MutationRun) -> None:
    entry = {
        "fingerprint": key,
        "mutants_run": outcome.mutants_run,
        "killed": outcome.killed,
        "truncated": outcome.truncated,
        "candidates_total": outcome.candidates_total,
        "sampled_containers": {k: list(v) for k, v in outcome.sampled_containers.items()},
        # Every caveat travels with the result. Dropping these made a replay read BETTER than
        # the run it replayed, which is the one direction a cache must never fail in.
        "killed_by_crash": outcome.killed_by_crash,
        "coverage_gaps": [_mutant_json(m) for m in outcome.coverage_gaps],
        "inconclusive": [_mutant_json(m) for m in outcome.inconclusive],
        "wider_net_note": outcome.wider_net_note,
        "survivors": [_mutant_json(m) for m in outcome.survivors],
    }
    try:
        with _cache_lock(cache_file):
            existing = _read_cache(cache_file)
            existing[relative.as_posix()] = entry
            # Atomic, through a unique temp file: a process killed mid-write left a truncated
            # file, which the read path treats as an empty cache and so discards every other entry.
            atomic_write_text(cache_file, json.dumps(existing, indent=2, sort_keys=True) + "\n")
    except (OSError, ValueError) as exc:
        # Not storing costs one re-run; failing the sweep over it would discard a finished answer. A file that is no cache stays: it can be the user's.
        reason = f"{cache_file} is no mutation cache, delete it or name another file: {exc}" if isinstance(exc, ValueError) else str(exc)
        warnings.warn(f"mutation teeth: result for {relative.as_posix()} not cached ({reason})", stacklevel=3)
