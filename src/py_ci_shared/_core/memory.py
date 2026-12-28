"""How much memory this host has, and what a parsed corpus costs, for the code that decides how much to keep or how many workers to start.

Measured on mlframe (3586 files, 37.7 MB of source in ``src``; 6377 files, 37 MB in ``tests``; CPython 3.11): the parse cache holds a module's text and its tree, about **37 times** the source
bytes (the trees alone 28 times: every ``ast`` node is an object with a ``__dict__``), and the derived tables of ``node_index`` (descendant lists, the type index, ``parent_map``) add about 45 percent of that, so a corpus costs
roughly :data:`TREE_BYTES_PER_SOURCE_BYTE` (55) times its source in every process that scans it. A pool of workers therefore holds N copies of it, and a process that scanned two corpora holds both.
Reading the same trees back from a pickle on disk instead of parsing them was measured and does not help: loading 3586 trees took 19.8 s against 14.8 s to parse them, and the resident size after loading is the same (1065 MB).
"""

from __future__ import annotations

import functools
import logging
from typing import Optional

from .env_values import env_number
from .lockstep import pass_is_running

logger = logging.getLogger(__name__)

#: Bytes of resident memory one source byte costs once parsed and indexed (see the module docstring: 37 for text + trees, 45 percent more for the derived tables).
TREE_BYTES_PER_SOURCE_BYTE = 55
#: Resident bytes of a bare worker process (interpreter, the audit modules, a few caches) before it parses anything.
WORKER_BASE_BYTES = 400 * 2**20
#: Parse cache budget when ``PY_CI_SHARED_PARSE_CACHE_MB`` is not set. A file that does not fit is parsed again, which costs less than the gigabytes a whole corpus holds.
DEFAULT_PARSE_CACHE_BYTES = 512 * 2**20
#: The budget while a shared pass runs. Every check of the pass has seen a file before the next one is parsed, so only the files that a check looks up beside it are asked for again.
PASS_PARSE_CACHE_BYTES = 4 * 2**20


@functools.lru_cache(maxsize=1)
def _total_memory_bytes_once() -> Optional[int]:
    """The host's physical memory, asked of the OS once per process: ``psutil.virtual_memory()`` costs about 2 ms on Windows and the parse cache asked for it on every file it parsed."""
    try:
        import psutil
    except ImportError:
        return None
    return int(psutil.virtual_memory().total)


def total_memory_bytes() -> Optional[int]:
    """Physical memory of the host, or ``None`` when ``psutil`` is not installed."""
    return _total_memory_bytes_once()


def available_memory_bytes() -> Optional[int]:
    """Memory a new allocation can still get (physical memory that is free or reclaimable), or ``None`` when ``psutil`` is not installed."""
    try:
        import psutil
    except ImportError:
        return None
    return int(psutil.virtual_memory().available)


def parse_cache_budget_bytes() -> Optional[int]:
    """Bytes the parse cache and the tables derived from it may hold before what was used longest ago goes: ``PY_CI_SHARED_PARSE_CACHE_MB`` when set (``0``
    or negative: no limit), and in a shared pass at most :data:`PASS_PARSE_CACHE_BYTES`: its gates read a file one after another, so a number chosen for tests
    that come back to a file later only makes it hold trees nobody asks for again;
    else :data:`PASS_PARSE_CACHE_BYTES` in a shared pass, else :data:`DEFAULT_PARSE_CACHE_BYTES`, or half of the physical memory on a host where that is less, or ``None`` (no limit) when the host memory is unknown. A value that is not a number is reported and
    ignored."""
    mb = env_number("PY_CI_SHARED_PARSE_CACHE_MB", int, unit="a whole number of megabytes", instead="the default budget is used")
    if mb is not None and mb <= 0:
        return None
    if pass_is_running():
        return PASS_PARSE_CACHE_BYTES if mb is None else min(mb * 2**20, PASS_PARSE_CACHE_BYTES)
    if mb is not None:
        return mb * 2**20
    total = total_memory_bytes()
    if total is None:
        return None
    return min(total // 2, DEFAULT_PARSE_CACHE_BYTES)


def workers_that_fit(corpus_bytes: int, margin_bytes: int = 512 * 2**20) -> Optional[int]:
    """How many workers that each parse and index a corpus of ``corpus_bytes`` of source fit in the memory that is available now, or ``None`` when the host memory is unknown.

    The estimate is ``(available - margin) // (corpus_bytes * TREE_BYTES_PER_SOURCE_BYTE + WORKER_BASE_BYTES)``; it is at least 0 (not even one worker fits).
    """
    available = available_memory_bytes()
    if available is None:
        return None
    per_worker = int(corpus_bytes) * TREE_BYTES_PER_SOURCE_BYTE + WORKER_BASE_BYTES
    return max(0, int((available - margin_bytes) // per_worker))
