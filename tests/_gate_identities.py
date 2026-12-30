"""Writes ``gate identity`` for every walk that the visit cache remembers for a gate, over canaries below the folder given; run by :mod:`test_gate_identity_is_stable`."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from _gate_costs import in_a_pass, with_ordinary_files
from test_gate_teeth import CANARIES

from py_ci_shared._core import visit_cache


def main(folder: Path) -> None:
    gate = ""
    look_up = visit_cache.VisitCache._look_up

    def noted(self: visit_cache.VisitCache, *args: Any) -> Any:
        found = look_up(self, *args)
        if found is not None:
            sys.stdout.write(f"{gate} {found.identity}\n")
        return found

    visit_cache.VisitCache._look_up = noted  # type: ignore[method-assign]
    for gate in sorted(CANARIES):
        place = folder / gate
        in_a_pass(gate, next(place.iterdir()) if place.exists() else with_ordinary_files(gate, place, 2))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
