"""A handler that runs into the next pass of a ``while True`` loop retries as one with ``continue`` does."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.code_audit.retry_loops import scan_retry_loops

LOOP = """
def go(start, log, check):
    attempt = 0
    while True:
        try:
            return start()
        except Exception:
{handler}
"""


def _checks(tmp_path: Path, handler: str) -> list[str]:
    (tmp_path / "mod.py").write_text(LOOP.format(handler=handler), encoding="utf-8")
    return [finding.check for finding in scan_retry_loops(tmp_path)]


@pytest.mark.parametrize(
    "handler",
    [
        "            log()",
        "            log()\n            continue",
        "            if check():\n                log()\n            else:\n                return None",
    ],
)
def test_a_handler_that_reaches_the_next_pass_is_reported_with_and_without_continue(tmp_path, handler):
    assert _checks(tmp_path, handler) == ["busy_retry_loop"]


@pytest.mark.parametrize(
    "handler",
    [
        "            raise",
        "            return None",
        "            if check():\n                return 1\n            else:\n                return None",
        "            attempt += 1\n            if attempt > 3:\n                raise",
        "            attempt += 1\n            check(attempt)",
    ],
)
def test_a_handler_that_can_end_the_loop_is_not_reported(tmp_path, handler):
    assert _checks(tmp_path, handler) == []
