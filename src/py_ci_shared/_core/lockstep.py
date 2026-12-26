"""Run several gates over one corpus in step, so that each file is parsed once for all of them and its tree can be dropped right after.

Every gate walks its files in its own loop. Here each gate runs in a greenlet and :func:`paced`, which every ``for parsed in scan`` goes through, hands control to the
gate that is furthest behind. The gates therefore ask for the same file one after another, while the parse cache still holds it. There are no threads: one gate runs at a
time and it is switched only between files. Nothing depends on the order for correctness: a gate that walks in another order parses a file again.

``greenlet`` is optional. Without it the gates run one after another, as they would by themselves.
"""

from __future__ import annotations

import heapq
import itertools
import os
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Optional, TypeVar

try:
    import greenlet
except ImportError:  # optional: without it run_in_step runs the gates one by one
    greenlet = None  # type: ignore[assignment]

_T = TypeVar("_T")


@dataclass
class Outcome:
    """What one gate of a shared pass returned, or raised."""

    value: Any = None
    error: Optional[BaseException] = None

    def result(self) -> Any:
        """The return value; what the gate raised is raised here."""
        if self.error is not None:
            raise self.error
        return self.value


def paced(files: Sequence[_T], path_of: "Callable[[_T], Any]" = lambda item: item.path) -> Iterator[_T]:  # type: ignore[attr-defined]
    """Yield *files*; inside :func:`run_in_step`, wait before each one until no other gate is waiting for an earlier path."""
    enter = None if greenlet is None else getattr(greenlet.getcurrent(), "enter_loop", None)
    wait = None if enter is None else enter()
    for item in files:
        if wait is not None:
            wait(os.path.normcase(os.fspath(path_of(item))).split(os.sep))
        yield item


def _run_one(call: Callable[[], Any]) -> Outcome:
    try:
        return Outcome(value=call())
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:  # pytest.fail raises outside Exception; the caller of this gate gets it from Outcome.result
        return Outcome(error=exc)


def run_in_step(calls: Mapping[str, Callable[[], Any]]) -> dict[str, Outcome]:
    """Run every call of *calls* to its end, keeping their file loops in step, and return each one's :class:`Outcome` under its name."""
    if greenlet is None:
        return {name: _run_one(call) for name, call in calls.items()}
    outcomes: dict[str, Outcome] = {}
    # (position waited for, arrival, gate): the earliest position goes first. A position is (number of the gate's file loop, path parts), so a gate that starts its
    # second loop waits for the gates still in their first one instead of running the whole corpus alone.
    queue: "list[tuple[tuple[int, list[str]], int, Any]]" = []
    arrival = itertools.count()
    hub = greenlet.getcurrent()

    def start(name: str, call: Callable[[], Any]) -> None:
        def body() -> None:
            outcomes[name] = _run_one(call)

        gate = greenlet.greenlet(body, parent=hub)

        loops = itertools.count(1)

        def enter_loop() -> "Callable[[list[str]], None]":
            number = next(loops)

            def wait_for(parts: "list[str]") -> None:
                position = (number, parts)
                if queue and queue[0][0] < position:
                    heapq.heappush(queue, (position, next(arrival), gate))
                    hub.switch()

            return wait_for

        gate.enter_loop = enter_loop  # type: ignore[attr-defined]
        heapq.heappush(queue, ((0, []), next(arrival), gate))

    for name, call in calls.items():
        start(name, call)
    while queue:
        heapq.heappop(queue)[2].switch()
    return {name: outcomes[name] for name in calls}
