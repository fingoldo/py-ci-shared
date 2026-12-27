"""Compares the two forms of the effect check on one repository."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import pytest

from py_ci_shared import effect_assertion_parity as eap


def _said(call: "Callable[[], object]") -> object:
    try:
        return call()
    except pytest.fail.Exception as exc:
        return str(exc)


def assert_one_walk_judges_the_same(tmp_path: Path) -> None:
    """Both forms on *tmp_path* and on every directory directly in it that holds Python files."""
    for root in [tmp_path, *(p for p in tmp_path.iterdir() if p.is_dir())]:
        if not any(root.rglob("*.py")):
            continue

        def in_two_steps() -> int:
            import_map = eap.build_import_map(root)  # noqa: B023 -- called at once
            eap.assert_effects_are_asserted(root, import_map, min_modules=0)  # noqa: B023 -- called at once
            return len(import_map)

        assert _said(lambda: eap.assert_repo_effects_are_asserted(root, min_modules=0)) == _said(in_two_steps)  # noqa: B023 -- called at once
