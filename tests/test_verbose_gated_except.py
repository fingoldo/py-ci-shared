"""``verbose_gated_except``: silent and verbose-only broad handlers are flagged, logging and re-raising ones are not."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from py_ci_shared.verbose_gated_except import assert_no_verbose_gated_except, find_verbose_gated_except


def _lines(tmp_path: Path, handler_body: str, header: str = "except Exception:") -> list:
    (tmp_path / "m.py").write_text(f"try:\n    f()\n{header}\n{handler_body}", encoding="utf-8")
    return [f.line for f in find_verbose_gated_except(tmp_path)]


@pytest.mark.parametrize(
    "body",
    [
        "    pass\n",
        "    if verbose:\n        logger.warning('x')\n",
        "    if self.verbose > 1:\n        log_throttle(logger, 'k', 10, 'x')\n",
        "    value = None\n",
    ],
)
def test_hidden_handler_is_flagged(tmp_path: Path, body: str) -> None:
    assert _lines(tmp_path, body) == [3]


@pytest.mark.parametrize(
    "body",
    [
        "    logger.debug('x')\n",
        "    raise\n",
        "    if verbose:\n        logger.warning('x')\n    else:\n        logger.debug('x')\n",
        "    with lock:\n        _module_logger.info('x')\n",
        "    logging.getLogger(__name__).debug('x')\n",
        "    log_throttle(logger, 'k', 10, 'x')\n",
    ],
)
def test_logging_or_raising_handler_passes(tmp_path: Path, body: str) -> None:
    assert _lines(tmp_path, body) == []


def test_narrower_and_bare_handlers_are_other_rules(tmp_path: Path) -> None:
    assert _lines(tmp_path, "    pass\n", "except ValueError:") == []
    assert _lines(tmp_path, "    pass\n", "except:") == []


def test_assert_fails_and_excluded_parts_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "legacy").mkdir()
    (tmp_path / "legacy" / "old.py").write_text("try:\n    f()\nexcept Exception:\n    pass\n", encoding="utf-8")
    assert_no_verbose_gated_except(tmp_path, exclude_parts=("legacy",))
    with pytest.raises(AssertionError, match=r"legacy/old\.py:3"):
        assert_no_verbose_gated_except(tmp_path)


@pytest.mark.skipif(sys.version_info < (3, 11), reason="except* is 3.11 syntax")
def test_a_handler_of_an_exception_group_is_judged_too(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text("try:\n    f()\nexcept* Exception:\n    pass\n", encoding="utf-8")
    assert [f.line for f in find_verbose_gated_except(tmp_path)] == [3]
