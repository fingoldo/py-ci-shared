"""Redacting one argument of a log call says nothing about the others, and a dump of ``kwargs`` holds whatever was passed."""

from __future__ import annotations

from py_ci_shared.code_audit.credential_logging import scan_credential_shaped_log_args

SOURCE = """import logging

logger = logging.getLogger(__name__)


def one_redacted(password, token, redact):
    logger.info("a %s %s", redact(password), token)


def both_redacted(password, token, redact):
    logger.info("a %s %s", redact(password), redact(token))


def dumped(**kwargs):
    logger.info("args %s", ", ".join(f"{k}={v!r}" for k, v in kwargs.items()))


def dumped_redacted(redact, **kwargs):
    logger.info("args %s", ", ".join(f"{k}={redact(k, v)}" for k, v in kwargs.items()))


def built_first(func, **kwargs):
    shown = ", ".join(f"{k}={v!r}" for k, v in kwargs.items())
    whole = f"({shown})"
    logger.info("%s%s", func, whole)


def rebound(password, redact):
    password = redact(password)
    logger.info("a %s", password)


def rebound_other(password, url, redact):
    url = redact(url)
    logger.info("a %s %s", url, password)
"""


def test_each_argument_is_judged_by_itself(tmp_path):
    (tmp_path / "mod.py").write_text(SOURCE, encoding="utf-8")
    assert [finding.line for finding in scan_credential_shaped_log_args(tmp_path)] == [7, 15, 25, 35]
